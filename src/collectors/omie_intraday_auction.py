import argparse
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests


BASE_URL = "https://www.omie.es/en/file-download"

FILE_PREFIX = "marginalpibc"

RAW_DIR = (
    Path("data")
    / "raw"
    / "omie"
    / "intraday_auction"
)


# First delivery/session day using the new
# three-auction European IDA structure.
IDA_START_DATE = "20240614"


# ==================================================
# DATE HELPERS
# ==================================================

def parse_date(
    date_string: str,
) -> datetime:

    return datetime.strptime(
        date_string,
        "%Y%m%d",
    )


def generate_dates(
    start_date: str,
    end_date: str,
):

    current = parse_date(
        start_date
    )

    final = parse_date(
        end_date
    )

    while current <= final:

        yield current.strftime(
            "%Y%m%d"
        )

        current += timedelta(
            days=1
        )


# ==================================================
# EXPECTED SESSIONS
# ==================================================

def sessions_for_date(
    date: str,
) -> list[int]:

    if date < IDA_START_DATE:

        # Historical Iberian regional
        # intraday auction model.
        return [
            1,
            2,
            3,
            4,
            5,
            6,
        ]

    # Pan-European IDA model.
    return [
        1,
        2,
        3,
    ]


# ==================================================
# VALIDATE RESPONSE
# ==================================================

def valid_omie_file(
    response: requests.Response,
) -> bool:

    if response.status_code != 200:

        return False

    if not response.content:

        return False

    beginning = (
        response.content[:50]
        .decode(
            "latin-1",
            errors="ignore",
        )
        .strip()
    )

    return beginning.startswith(
        "MARGINALPIBC;"
    )


# ==================================================
# REQUEST ONE REVISION
# ==================================================

def request_revision(
    http: requests.Session,
    date: str,
    session_number: int,
    revision: int,
):

    filename = (
        f"{FILE_PREFIX}_"
        f"{date}"
        f"{session_number:02d}"
        f".{revision}"
    )

    for attempt in range(
        1,
        4,
    ):

        try:

            response = http.get(
                BASE_URL,
                params={
                    "filename":
                        filename,
                    "parents":
                        FILE_PREFIX,
                },
                timeout=30,
            )

            if valid_omie_file(
                response
            ):

                return (
                    filename,
                    response.content,
                )

            return None

        except requests.RequestException:

            if attempt == 3:
                raise

            time.sleep(
                attempt
            )

    return None


# ==================================================
# FIND LATEST REVISION
# ==================================================

def find_latest_revision(
    http: requests.Session,
    date: str,
    session_number: int,
):

    found = {}

    # Most OMIE files use revision 1.
    # Check 1–3 first because corrected
    # source files occasionally use .2/.3.
    for revision in [
        1,
        2,
        3,
    ]:

        result = request_revision(
            http=http,
            date=date,
            session_number=
                session_number,
            revision=revision,
        )

        if result is not None:

            found[
                revision
            ] = result

    # If .1 does not exist, we must continue
    # searching because some OMIE files exist
    # only under a later revision.
    #
    # If .2 or .3 exists, also check later
    # revisions so that we keep the newest
    # published version.
    continue_search = (
        1 not in found
        or 2 in found
        or 3 in found
    )

    if continue_search:

        for revision in range(
            4,
            10,
        ):

            result = request_revision(
                http=http,
                date=date,
                session_number=
                    session_number,
                revision=revision,
            )

            if result is not None:

                found[
                    revision
                ] = result

    if not found:

        return None

    latest_revision = max(
        found
    )

    filename, content = (
        found[
            latest_revision
        ]
    )

    return (
        latest_revision,
        filename,
        content,
    )


# ==================================================
# DOWNLOAD ONE AUCTION SESSION
# ==================================================

def download_session(
    http: requests.Session,
    date: str,
    session_number: int,
    force: bool = False,
):

    RAW_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    # If we already have this session locally,
    # don't download it again unless --force
    # was explicitly requested.

    existing = list(
        RAW_DIR.glob(
            f"{FILE_PREFIX}_"
            f"{date}"
            f"{session_number:02d}.*"
        )
    )

    if existing and not force:

        revisions = []

        for path in existing:

            try:
                revision = int(
                    path.suffix[1:]
                )

            except ValueError:
                continue

            revisions.append(
                (
                    revision,
                    path,
                )
            )

        if revisions:

            revisions.sort(
                key=lambda item:
                    item[0]
            )

            return {
                "status": "existing",
                "revision":
                    revisions[-1][0],
                "path":
                    revisions[-1][1],
            }

    result = find_latest_revision(
        http=http,
        date=date,
        session_number=
            session_number,
    )

    if result is None:

        return {
            "status": "missing",
        }

    (
        revision,
        filename,
        content,
    ) = result

    output_path = (
        RAW_DIR
        / filename
    )

    output_path.write_bytes(
        content
    )

    return {
        "status": "downloaded",
        "revision": revision,
        "path": output_path,
    }


# ==================================================
# DOWNLOAD DATE RANGE
# ==================================================

def download_range(
    start_date: str,
    end_date: str,
    force: bool = False,
):

    dates = list(
        generate_dates(
            start_date,
            end_date,
        )
    )

    print("=" * 70)
    print(
        "OMIE INTRADAY AUCTION DOWNLOAD"
    )
    print("=" * 70)

    print(
        f"Date range: "
        f"{start_date} to {end_date}"
    )

    print(
        f"Calendar days: "
        f"{len(dates)}"
    )

    downloaded = 0
    existing = 0

    missing_sessions = []

    non_standard_revisions = []

    with requests.Session() as http:

        http.headers.update(
            {
                "User-Agent":
                    "iberian-energy-data-hub/"
                    "1.0"
            }
        )

        for index, date in enumerate(
            dates,
            start=1,
        ):

            sessions = (
                sessions_for_date(
                    date
                )
            )

            daily_found = 0

            for session_number in sessions:

                result = download_session(
                    http=http,
                    date=date,
                    session_number=
                        session_number,
                    force=force,
                )

                status = result[
                    "status"
                ]

                if status == "downloaded":

                    downloaded += 1
                    daily_found += 1

                elif status == "existing":

                    existing += 1
                    daily_found += 1

                else:

                    missing_sessions.append(
                        (
                            date,
                            session_number,
                        )
                    )

                    continue

                revision = result.get(
                    "revision"
                )

                if (
                    revision is not None
                    and revision != 1
                ):

                    non_standard_revisions.append(
                        (
                            date,
                            session_number,
                            revision,
                        )
                    )

            if (
                index == 1
                or index % 50 == 0
                or index == len(dates)
            ):

                print(
                    f"[{index}/"
                    f"{len(dates)}] "
                    f"{date}: "
                    f"{daily_found}/"
                    f"{len(sessions)} "
                    f"sessions available"
                )

    print()
    print("=" * 70)
    print(
        "INTRADAY DOWNLOAD SUMMARY"
    )
    print("=" * 70)

    print(
        f"New files downloaded: "
        f"{downloaded}"
    )

    print(
        f"Already existing: "
        f"{existing}"
    )

    print(
        f"Expected sessions not found: "
        f"{len(missing_sessions)}"
    )

    print(
        f"Files using revision > 1: "
        f"{len(non_standard_revisions)}"
    )

    if missing_sessions:

        print()
        print(
            "First missing sessions:"
        )

        for (
            date,
            session_number,
        ) in missing_sessions[:20]:

            print(
                f"  {date} "
                f"session "
                f"{session_number}"
            )

    if non_standard_revisions:

        print()
        print(
            "Non-standard revisions:"
        )

        for (
            date,
            session_number,
            revision,
        ) in non_standard_revisions:

            print(
                f"  {date} "
                f"session "
                f"{session_number}: "
                f"revision "
                f"{revision}"
            )

    print("=" * 70)


# ==================================================
# CLI
# ==================================================

def main():

    parser = argparse.ArgumentParser(
        description=(
            "Download OMIE intraday-auction "
            "price files."
        )
    )

    parser.add_argument(
        "start_date",
        help=(
            "Start date YYYYMMDD."
        ),
    )

    parser.add_argument(
        "end_date",
        nargs="?",
        help=(
            "End date YYYYMMDD. "
            "Defaults to start date."
        ),
    )

    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Redownload existing files."
        ),
    )

    args = parser.parse_args()

    end_date = (
        args.end_date
        if args.end_date
        else args.start_date
    )

    # Validate before doing requests.

    parse_date(
        args.start_date
    )

    parse_date(
        end_date
    )

    if (
        end_date
        < args.start_date
    ):

        raise ValueError(
            "end_date must not be before "
            "start_date."
        )

    download_range(
        start_date=
            args.start_date,
        end_date=
            end_date,
        force=args.force,
    )


if __name__ == "__main__":
    main()