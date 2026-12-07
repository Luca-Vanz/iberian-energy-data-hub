import argparse
import io
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import requests


BASE_URL = "https://www.omie.es/en/file-download"

FILE_PREFIX = "precios_pibcic"

RAW_DIR = (
    Path("data")
    / "raw"
    / "omie"
    / "intraday_continuous"
)


ARCHIVE_YEARS = [
    2018,
    2019,
    2020,
    2021,
    2022,
]


# ==================================================
# HELPERS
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
# RESPONSE VALIDATION
# ==================================================

def is_valid_daily_file(
    response: requests.Response,
) -> bool:

    if response.status_code != 200:

        return False

    if not response.content:

        return False

    beginning = (
        response.content[:200]
        .decode(
            "latin-1",
            errors="ignore",
        )
    )

    # Current files have an OMIE report-style
    # header rather than the simple MARGINAL...
    # header used by day-ahead files.

    return (
        "OMIE" in beginning
        or "Año" in beginning
        or "Ano" in beginning
    )


# ==================================================
# ANNUAL ARCHIVES
# ==================================================

def download_archive(
    year: int,
    force: bool = False,
) -> dict:

    RAW_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    archive_name = (
        f"{FILE_PREFIX}_{year}.zip"
    )

    print()
    print(
        f"Downloading archive: "
        f"{archive_name}"
    )

    response = requests.get(
        BASE_URL,
        params={
            "filename":
                archive_name,
            "parents":
                FILE_PREFIX,
        },
        timeout=60,
    )

    response.raise_for_status()

    try:

        archive = zipfile.ZipFile(
            io.BytesIO(
                response.content
            )
        )

    except zipfile.BadZipFile as exc:

        raise ValueError(
            f"OMIE did not return "
            f"a valid ZIP for "
            f"{archive_name}."
        ) from exc

    extracted = 0
    existing = 0
    ignored = 0

    for member in archive.namelist():

        info = archive.getinfo(
            member
        )

        if info.is_dir():

            continue

        filename = Path(
            member
        ).name

        if not filename:

            continue

        if not filename.startswith(
            f"{FILE_PREFIX}_"
        ):

            ignored += 1
            continue

        output_path = (
            RAW_DIR
            / filename
        )

        if (
            output_path.exists()
            and not force
        ):

            existing += 1
            continue

        content = archive.read(
            member
        )

        if not content:

            continue

        output_path.write_bytes(
            content
        )

        extracted += 1

    return {
        "year": year,
        "extracted": extracted,
        "existing": existing,
        "ignored": ignored,
    }


def download_archives(
    force: bool = False,
) -> None:

    print("=" * 70)
    print(
        "OMIE CONTINUOUS INTRADAY "
        "HISTORICAL ARCHIVES"
    )
    print("=" * 70)

    successful = []
    failed = []

    total_extracted = 0
    total_existing = 0

    for year in ARCHIVE_YEARS:

        try:

            result = download_archive(
                year=year,
                force=force,
            )

            successful.append(
                year
            )

            total_extracted += (
                result[
                    "extracted"
                ]
            )

            total_existing += (
                result[
                    "existing"
                ]
            )

            print(
                f"  {year}: "
                f"{result['extracted']} "
                f"extracted, "
                f"{result['existing']} "
                f"already existing"
            )

        except Exception as exc:

            failed.append(
                (
                    year,
                    type(exc).__name__,
                    str(exc),
                )
            )

            print(
                f"ERROR {year}: "
                f"{exc}"
            )

    print()
    print("=" * 70)
    print(
        "CONTINUOUS ARCHIVE SUMMARY"
    )
    print("=" * 70)

    print(
        f"Successful archive years: "
        f"{len(successful)}"
    )

    print(
        f"Failed archive years: "
        f"{len(failed)}"
    )

    print(
        f"New files extracted: "
        f"{total_extracted}"
    )

    print(
        f"Already existing files: "
        f"{total_existing}"
    )

    if failed:

        print()

        for (
            year,
            error_type,
            message,
        ) in failed:

            print(
                f"  {year}: "
                f"{error_type}: "
                f"{message}"
            )

    print("=" * 70)


# ==================================================
# DAILY FILE DOWNLOAD
# ==================================================

def request_revision(
    http: requests.Session,
    date: str,
    revision: int,
):

    filename = (
        f"{FILE_PREFIX}_"
        f"{date}."
        f"{revision}"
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

            if is_valid_daily_file(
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


def find_latest_revision(
    http: requests.Session,
    date: str,
):

    found = {}

    for revision in [
        1,
        2,
        3,
    ]:

        result = request_revision(
            http=http,
            date=date,
            revision=revision,
        )

        if result is not None:

            found[
                revision
            ] = result

    if (
        1 not in found
        or 2 in found
        or 3 in found
    ):

        for revision in range(
            4,
            10,
        ):

            result = request_revision(
                http=http,
                date=date,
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


def download_daily_file(
    http: requests.Session,
    date: str,
    force: bool = False,
):

    RAW_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    existing_files = list(
        RAW_DIR.glob(
            f"{FILE_PREFIX}_"
            f"{date}.*"
        )
    )

    if (
        existing_files
        and not force
    ):

        revisions = []

        for path in existing_files:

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
                "status":
                    "existing",

                "revision":
                    revisions[-1][0],

                "path":
                    revisions[-1][1],
            }

    result = find_latest_revision(
        http=http,
        date=date,
    )

    if result is None:

        return {
            "status":
                "missing",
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
        "status":
            "downloaded",

        "revision":
            revision,

        "path":
            output_path,
    }


def download_daily_range(
    start_date: str,
    end_date: str,
    force: bool = False,
) -> None:

    dates = list(
        generate_dates(
            start_date,
            end_date,
        )
    )

    print()
    print("=" * 70)
    print(
        "OMIE CONTINUOUS INTRADAY "
        "DAILY DOWNLOAD"
    )
    print("=" * 70)

    print(
        f"Date range: "
        f"{start_date} to "
        f"{end_date}"
    )

    print(
        f"Calendar days: "
        f"{len(dates)}"
    )

    downloaded = 0
    existing = 0

    missing = []
    later_revisions = []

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

            result = (
                download_daily_file(
                    http=http,
                    date=date,
                    force=force,
                )
            )

            status = result[
                "status"
            ]

            if status == "downloaded":

                downloaded += 1

            elif status == "existing":

                existing += 1

            else:

                missing.append(
                    date
                )

            revision = result.get(
                "revision"
            )

            if (
                revision is not None
                and revision > 1
            ):

                later_revisions.append(
                    (
                        date,
                        revision,
                    )
                )

            if (
                index == 1
                or index % 100 == 0
                or index == len(dates)
            ):

                print(
                    f"[{index}/"
                    f"{len(dates)}] "
                    f"{date}"
                )

    print()
    print("=" * 70)
    print(
        "CONTINUOUS DAILY DOWNLOAD SUMMARY"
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
        f"Dates not found: "
        f"{len(missing)}"
    )

    print(
        f"Files using revision > 1: "
        f"{len(later_revisions)}"
    )

    if missing:

        print()
        print(
            "First dates not found:"
        )

        for date in missing[:20]:

            print(
                f"  {date}"
            )

    if later_revisions:

        print()
        print(
            "Non-standard revisions:"
        )

        for (
            date,
            revision,
        ) in later_revisions:

            print(
                f"  {date}: "
                f"revision "
                f"{revision}"
            )

    print("=" * 70)


# ==================================================
# FULL BACKFILL
# ==================================================

def full_backfill(
    end_date: str,
    force: bool = False,
) -> None:

    download_archives(
        force=force
    )

    # 2018-2022 come from annual ZIPs.
    # Daily downloads begin here.

    download_daily_range(
        start_date="20230101",
        end_date=end_date,
        force=force,
    )


# ==================================================
# CLI
# ==================================================

def main():

    parser = argparse.ArgumentParser(
        description=(
            "Download OMIE continuous "
            "intraday price history."
        )
    )

    parser.add_argument(
        "end_date",
        nargs="?",
        default="20260819",
        help=(
            "Final daily-file date "
            "in YYYYMMDD format."
        ),
    )

    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Redownload / overwrite "
            "existing files."
        ),
    )

    args = parser.parse_args()

    parse_date(
        args.end_date
    )

    full_backfill(
        end_date=args.end_date,
        force=args.force,
    )


if __name__ == "__main__":

    main()