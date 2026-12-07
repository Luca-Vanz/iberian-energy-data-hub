import re
from pathlib import Path

import pandas as pd

from src.config import IS_PUBLIC
from src.database.connection import (
    get_database_connection,
)
from src.database.build_market_price_data import (
    create_market_price_table,
)


RAW_DIR = (
    Path("data")
    / "raw"
    / "omie"
    / "intraday_auction"
)


# Quarter-hourly intraday products are used
# for delivery from 19 March 2025 onward.
INTRADAY_15_MIN_DELIVERY_START = "20250319"


FILE_PATTERN = re.compile(
    r"^marginalpibc_"
    r"(\d{8})"
    r"(\d{2})"
    r"\.(\d+)$"
)


# ==================================================
# FILE DISCOVERY
# ==================================================

def discover_latest_files() -> list[tuple]:

    if not RAW_DIR.exists():

        raise FileNotFoundError(
            f"Raw intraday directory "
            f"does not exist: {RAW_DIR}"
        )

    latest_files = {}

    for path in RAW_DIR.iterdir():

        if not path.is_file():

            continue

        match = FILE_PATTERN.match(
            path.name
        )

        if match is None:

            continue

        auction_date = (
            match.group(1)
        )

        session = int(
            match.group(2)
        )

        revision = int(
            match.group(3)
        )

        key = (
            auction_date,
            session,
        )

        current = latest_files.get(
            key
        )

        if (
            current is None
            or revision > current[0]
        ):

            latest_files[
                key
            ] = (
                revision,
                path,
            )

    selected = []

    for (
        auction_date,
        session,
    ), (
        revision,
        path,
    ) in latest_files.items():

        selected.append(
            (
                auction_date,
                session,
                revision,
                path,
            )
        )

    selected.sort(
        key=lambda item: (
            item[0],
            item[1],
        )
    )

    return selected


# ==================================================
# RESOLUTION
# ==================================================

def get_native_resolution(
    delivery_date: str,
) -> int:

    if (
        delivery_date
        >= INTRADAY_15_MIN_DELIVERY_START
    ):

        return 15

    return 60


# ==================================================
# DELIVERY TIMESTAMP
# ==================================================

def build_timestamp(
    delivery_date: str,
    period: int,
):

    resolution = (
        get_native_resolution(
            delivery_date
        )
    )

    frequency = (
        "15min"
        if resolution == 15
        else "60min"
    )

    date = pd.to_datetime(
        delivery_date,
        format="%Y%m%d",
    )

    next_date = (
        date
        + pd.Timedelta(days=1)
    )

    timestamps = pd.date_range(
        start=date,
        end=next_date,
        freq=frequency,
        inclusive="left",
        tz="Europe/Madrid",
    )

    if (
        period < 1
        or period > len(timestamps)
    ):

        raise ValueError(
            f"Invalid period {period} "
            f"for delivery date "
            f"{delivery_date}. "
            f"Expected 1 to "
            f"{len(timestamps)} "
            f"at {resolution}-minute "
            f"resolution."
        )

    timestamp_market = (
        timestamps[
            period - 1
        ]
    )

    timestamp_utc = (
        timestamp_market
        .tz_convert("UTC")
    )

    return (
        timestamp_utc,
        timestamp_market,
        resolution,
    )


# ==================================================
# OPTIONAL PRICE PARSING
# ==================================================

def parse_optional_price(
    value: str,
    path: Path,
    line_number: int,
    field_name: str,
):

    value = value.strip()

    if value == "":

        return None

    # Defensive support for historical files
    # that may use decimal commas.
    value = value.replace(
        ",",
        ".",
    )

    try:

        return float(
            value
        )

    except ValueError as exc:

        raise ValueError(
            f"Invalid {field_name} value "
            f"in {path.name}, "
            f"line {line_number}: "
            f"{value!r}"
        ) from exc


# ==================================================
# READ ONE OMIE INTRADAY FILE
# ==================================================

def read_intraday_file(
    path: Path,
    session: int,
) -> tuple[
    list[tuple],
    dict,
]:

    # --------------------------------------------------
    # IDENTIFY AUCTION INSTANCE
    # --------------------------------------------------

    file_match = FILE_PATTERN.match(
        path.name
    )

    if file_match is None:

        raise ValueError(
            f"Unexpected intraday filename: "
            f"{path.name}"
        )

    auction_date = (
        file_match.group(1)
    )

    file_session = int(
        file_match.group(2)
    )

    if file_session != session:

        raise ValueError(
            f"Session mismatch in "
            f"{path.name}: "
            f"filename says "
            f"{file_session}, "
            f"loader says "
            f"{session}."
        )

    # IMPORTANT:
    #
    # The auction date + session identifies
    # a unique auction instance.
    #
    # We intentionally do NOT include the
    # revision (.1/.2/.3) because a revision
    # is a correction of the same auction,
    # not a separate market event.

    source_id = (
        f"marginalpibc_"
        f"{auction_date}"
        f"{session:02d}"
    )

    # --------------------------------------------------
    # READ SOURCE TEXT
    # --------------------------------------------------

    text = path.read_text(
        encoding="latin-1",
        errors="replace",
    )

    lines = text.splitlines()

    if not lines:

        raise ValueError(
            f"Completely empty source file: "
            f"{path.name}"
        )

    first_line = (
        lines[0]
        .strip()
    )

    if not first_line.startswith(
        "MARGINALPIBC"
    ):

        raise ValueError(
            f"Unexpected file header "
            f"in {path.name}: "
            f"{first_line}"
        )

    source_records = []

    # Header = line 1.
    # Data begin from line 2.

    for line_number, raw_line in enumerate(
        lines[1:],
        start=2,
    ):

        line = raw_line.strip()

        if not line:

            continue

        if line.startswith("*"):

            continue

        fields = line.split(";")

        if len(fields) < 4:

            raise ValueError(
                f"Malformed structural row "
                f"in {path.name}, "
                f"line {line_number}: "
                f"{raw_line!r}"
            )

        # --------------------------------------------------
        # STRUCTURAL FIELDS
        # --------------------------------------------------

        try:

            year = int(
                fields[0].strip()
            )

            month = int(
                fields[1].strip()
            )

            day = int(
                fields[2].strip()
            )

            period = int(
                fields[3].strip()
            )

        except ValueError as exc:

            raise ValueError(
                f"Invalid date/period fields "
                f"in {path.name}, "
                f"line {line_number}: "
                f"{raw_line!r}"
            ) from exc

        # --------------------------------------------------
        # PRICE FIELDS
        # --------------------------------------------------

        price_pt_text = (
            fields[4]
            if len(fields) > 4
            else ""
        )

        price_es_text = (
            fields[5]
            if len(fields) > 5
            else ""
        )

        price_pt = (
            parse_optional_price(
                value=price_pt_text,
                path=path,
                line_number=line_number,
                field_name="PT price",
            )
        )

        price_es = (
            parse_optional_price(
                value=price_es_text,
                path=path,
                line_number=line_number,
                field_name="ES price",
            )
        )

        delivery_date = (
            f"{year:04d}"
            f"{month:02d}"
            f"{day:02d}"
        )

        try:

            pd.to_datetime(
                delivery_date,
                format="%Y%m%d",
            )

        except Exception as exc:

            raise ValueError(
                f"Invalid delivery date "
                f"in {path.name}, "
                f"line {line_number}: "
                f"{year}-{month}-{day}"
            ) from exc

        source_records.append(
            {
                "delivery_date":
                    delivery_date,

                "period":
                    period,

                "price_pt":
                    price_pt,

                "price_es":
                    price_es,
            }
        )

    # ==================================================
    # SOURCE FILE WITH NO DELIVERY ROWS
    # ==================================================

    if not source_records:

        stats = {

            "source_periods":
                0,

            "rows_created":
                0,

            "missing_es":
                0,

            "missing_pt":
                0,

            "periods_without_any_price":
                0,

            "all_prices_missing":
                False,

            "empty_source_file":
                True,
        }

        return (
            [],
            stats,
        )

    # ==================================================
    # DUPLICATE DELIVERY PERIOD CHECK
    # ==================================================

    seen_periods = set()

    for record in source_records:

        key = (
            record[
                "delivery_date"
            ],
            record[
                "period"
            ],
        )

        if key in seen_periods:

            raise ValueError(
                f"Duplicate delivery "
                f"date/period in "
                f"{path.name}: "
                f"{key}"
            )

        seen_periods.add(
            key
        )

    # ==================================================
    # BUILD DATABASE ROWS
    # ==================================================

    database_rows = []

    missing_es = 0
    missing_pt = 0

    periods_without_any_price = 0

    for record in source_records:

        delivery_date = (
            record[
                "delivery_date"
            ]
        )

        period = int(
            record[
                "period"
            ]
        )

        (
            timestamp_utc,
            timestamp_market,
            resolution,
        ) = build_timestamp(
            delivery_date,
            period,
        )

        price_es = (
            record[
                "price_es"
            ]
        )

        price_pt = (
            record[
                "price_pt"
            ]
        )

        if (
            price_es is None
            and price_pt is None
        ):

            periods_without_any_price += 1

        # ==================================================
        # SPAIN
        # ==================================================

        if price_es is None:

            missing_es += 1

        else:

            database_rows.append(
                (
                    str(
                        timestamp_utc
                    ),

                    str(
                        timestamp_market
                    ),

                    delivery_date,

                    period,

                    "ES",

                    "intraday_auction",

                    "energy",

                    "none",

                    session,

                    float(
                        price_es
                    ),

                    "EUR/MWh",

                    resolution,

                    "OMIE",

                    source_id,
                )
            )

        # ==================================================
        # PORTUGAL
        # ==================================================

        if price_pt is None:

            missing_pt += 1

        else:

            database_rows.append(
                (
                    str(
                        timestamp_utc
                    ),

                    str(
                        timestamp_market
                    ),

                    delivery_date,

                    period,

                    "PT",

                    "intraday_auction",

                    "energy",

                    "none",

                    session,

                    float(
                        price_pt
                    ),

                    "EUR/MWh",

                    resolution,

                    "OMIE",

                    source_id,
                )
            )

    stats = {

        "source_periods":
            len(source_records),

        "rows_created":
            len(database_rows),

        "missing_es":
            missing_es,

        "missing_pt":
            missing_pt,

        "periods_without_any_price":
            periods_without_any_price,

        "all_prices_missing":
            (
                len(database_rows) == 0
                and len(source_records) > 0
            ),

        "empty_source_file":
            False,
    }

    return (
        database_rows,
        stats,
    )


# ==================================================
# INSERT INTO DATABASE
# ==================================================

def insert_rows(
    connection,
    rows: list[tuple],
) -> None:

    if not rows:

        return

    connection.executemany(
        """
        INSERT INTO market_price_data (

            timestamp_utc,
            timestamp_market,
            market_date,
            period,

            country,

            market,
            market_stage,
            direction,

            session,

            price_value,
            price_unit,

            native_resolution_minutes,

            source,
            source_id
        )

        VALUES (
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?
        )

        ON CONFLICT (
            timestamp_utc,
            country,
            market,
            market_stage,
            direction,
            session,
            source_id
        )

        DO UPDATE SET

            timestamp_market =
                excluded.timestamp_market,

            market_date =
                excluded.market_date,

            period =
                excluded.period,

            price_value =
                excluded.price_value,

            price_unit =
                excluded.price_unit,

            native_resolution_minutes =
                excluded.native_resolution_minutes,

            source =
                excluded.source;
        """,
        rows,
    )


# ==================================================
# REPORT
# ==================================================

def report(
    connection,
    files_processed: int,
    source_periods: int,
    missing_es: int,
    missing_pt: int,
    periods_without_any_price: int,
    all_missing_files: list[str],
    empty_source_files: list[str],
) -> None:

    total_rows = connection.execute(
        """
        SELECT COUNT(*)

        FROM market_price_data

        WHERE market =
            'intraday_auction';
        """
    ).fetchone()[0]

    first_date, last_date = (
        connection.execute(
            """
            SELECT
                MIN(market_date),
                MAX(market_date)

            FROM market_price_data

            WHERE market =
                'intraday_auction';
            """
        ).fetchone()
    )

    country_counts = (
        connection.execute(
            """
            SELECT
                country,
                COUNT(*)

            FROM market_price_data

            WHERE market =
                'intraday_auction'

            GROUP BY country

            ORDER BY country;
            """
        ).fetchall()
    )

    session_counts = (
        connection.execute(
            """
            SELECT
                session,
                COUNT(*)

            FROM market_price_data

            WHERE market =
                'intraday_auction'

            GROUP BY session

            ORDER BY session;
            """
        ).fetchall()
    )

    resolution_counts = (
        connection.execute(
            """
            SELECT
                native_resolution_minutes,
                COUNT(*)

            FROM market_price_data

            WHERE market =
                'intraday_auction'

            GROUP BY
                native_resolution_minutes

            ORDER BY
                native_resolution_minutes;
            """
        ).fetchall()
    )

    unique_auction_instances = (
        connection.execute(
            """
            SELECT COUNT(
                DISTINCT source_id
            )

            FROM market_price_data

            WHERE market =
                'intraday_auction';
            """
        ).fetchone()[0]
    )

    # ==================================================
    # CONSISTENCY
    # ==================================================

    expected_database_rows = (
        source_periods * 2
        - missing_es
        - missing_pt
    )

    row_count_matches = (
        total_rows
        == expected_database_rows
    )

    print()
    print("=" * 70)

    print(
        "OMIE INTRADAY AUCTION LOAD SUMMARY"
    )

    print("=" * 70)

    print(
        f"Files processed: "
        f"{files_processed}"
    )

    print(
        f"Source delivery periods: "
        f"{source_periods}"
    )

    print(
        f"Expected database price rows: "
        f"{expected_database_rows}"
    )

    print(
        f"Actual database price rows: "
        f"{total_rows}"
    )

    print(
        f"Unique auction instances "
        f"with published prices: "
        f"{unique_auction_instances}"
    )

    print()

    print(
        f"Missing ES prices in source: "
        f"{missing_es}"
    )

    print(
        f"Missing PT prices in source: "
        f"{missing_pt}"
    )

    print(
        f"Periods with neither ES nor PT "
        f"price: "
        f"{periods_without_any_price}"
    )

    print(
        f"Files with periods but no "
        f"published ES/PT prices: "
        f"{len(all_missing_files)}"
    )

    print(
        f"Files with no delivery rows: "
        f"{len(empty_source_files)}"
    )

    print()

    print(
        f"First delivery date with price: "
        f"{first_date}"
    )

    print(
        f"Last delivery date with price: "
        f"{last_date}"
    )

    print()

    print(
        "Rows by country:"
    )

    for country, count in country_counts:

        print(
            f"  {country}: "
            f"{count}"
        )

    print()

    print(
        "Rows by auction session:"
    )

    for session, count in session_counts:

        print(
            f"  Session {session}: "
            f"{count}"
        )

    print()

    print(
        "Rows by native resolution:"
    )

    for (
        resolution,
        count,
    ) in resolution_counts:

        print(
            f"  {resolution} min: "
            f"{count}"
        )

    if all_missing_files:

        print()

        print(
            "Examples: periods present "
            "but prices absent:"
        )

        for filename in (
            all_missing_files[:10]
        ):

            print(
                f"  {filename}"
            )

    if empty_source_files:

        print()

        print(
            "Examples: no delivery rows:"
        )

        for filename in (
            empty_source_files[:10]
        ):

            print(
                f"  {filename}"
            )

    print()
    print("=" * 70)

    if row_count_matches:

        print(
            "INTRADAY LOAD CONSISTENCY PASSED"
        )

    else:

        print(
            "INTRADAY LOAD CONSISTENCY FAILED"
        )

    print("=" * 70)


# ==================================================
# MAIN
# ==================================================

def main() -> None:

    if IS_PUBLIC:

        raise RuntimeError(
            "Do not load historical "
            "market data while "
            "IBERIAN_APP_MODE=public."
        )

    selected_files = (
        discover_latest_files()
    )

    if not selected_files:

        raise FileNotFoundError(
            "No marginalpibc files found."
        )

    print("=" * 70)

    print(
        "LOADING OMIE INTRADAY AUCTIONS"
    )

    print("=" * 70)

    print(
        f"Latest-revision files found: "
        f"{len(selected_files)}"
    )

    files_processed = 0

    total_source_periods = 0
    total_missing_es = 0
    total_missing_pt = 0

    total_periods_without_any_price = 0

    all_missing_files = []
    empty_source_files = []

    with get_database_connection() as connection:

        create_market_price_table(
            connection
        )

        # ==================================================
        # REBUILD INTRADAY AUCTIONS
        #
        # The old loader used source_id="marginalpibc"
        # for every auction, which caused primary-key
        # collisions between different auction instances.
        #
        # Delete ONLY intraday-auction rows and rebuild
        # them using auction-specific source IDs.
        #
        # Day-ahead and all other markets are untouched.
        # ==================================================

        connection.execute(
            """
            DELETE FROM market_price_data

            WHERE market =
                'intraday_auction';
            """
        )

        for index, (
            auction_date,
            session,
            revision,
            path,
        ) in enumerate(
            selected_files,
            start=1,
        ):

            (
                rows,
                stats,
            ) = read_intraday_file(
                path=path,
                session=session,
            )

            insert_rows(
                connection,
                rows,
            )

            files_processed += 1

            total_source_periods += (
                stats[
                    "source_periods"
                ]
            )

            total_missing_es += (
                stats[
                    "missing_es"
                ]
            )

            total_missing_pt += (
                stats[
                    "missing_pt"
                ]
            )

            total_periods_without_any_price += (
                stats[
                    "periods_without_any_price"
                ]
            )

            if stats[
                "all_prices_missing"
            ]:

                all_missing_files.append(
                    path.name
                )

            if stats[
                "empty_source_file"
            ]:

                empty_source_files.append(
                    path.name
                )

            if (
                index == 1
                or index % 500 == 0
                or index
                == len(selected_files)
            ):

                print(
                    f"[{index}/"
                    f"{len(selected_files)}] "
                    f"{auction_date} "
                    f"session {session} "
                    f"revision {revision}"
                )

        connection.commit()

        report(
            connection=connection,

            files_processed=
                files_processed,

            source_periods=
                total_source_periods,

            missing_es=
                total_missing_es,

            missing_pt=
                total_missing_pt,

            periods_without_any_price=
                total_periods_without_any_price,

            all_missing_files=
                all_missing_files,

            empty_source_files=
                empty_source_files,
        )


if __name__ == "__main__":

    main()