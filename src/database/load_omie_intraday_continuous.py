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
    / "intraday_continuous"
)


# Intraday 15-minute products were introduced
# on 18 March 2025 for delivery from
# 19 March 2025.
INTRADAY_15_MIN_DELIVERY_START = "20250319"


FILE_PATTERN = re.compile(
    r"^precios_pibcic_"
    r"(\d{8})"
    r"\.(\d+)$"
)


# ==================================================
# FILE DISCOVERY
# ==================================================

def discover_latest_files() -> list[tuple]:

    if not RAW_DIR.exists():

        raise FileNotFoundError(
            f"Continuous intraday raw "
            f"directory does not exist: "
            f"{RAW_DIR}"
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

        delivery_date = (
            match.group(1)
        )

        revision = int(
            match.group(2)
        )

        current = latest_files.get(
            delivery_date
        )

        if (
            current is None
            or revision > current[0]
        ):

            latest_files[
                delivery_date
            ] = (
                revision,
                path,
            )

    selected = []

    for (
        delivery_date,
        (
            revision,
            path,
        ),
    ) in latest_files.items():

        selected.append(
            (
                delivery_date,
                revision,
                path,
            )
        )

    selected.sort(
        key=lambda item:
            item[0]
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
# TIMESTAMPS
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
            f"for {delivery_date}. "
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
# OPTIONAL NUMERIC VALUE
# ==================================================

def parse_optional_number(
    value: str,
    path: Path,
    line_number: int,
    field_name: str,
):

    value = value.strip()

    if value == "":
        return None

    original_value = value

    # ==================================================
    # OMIE HISTORICAL NUMBER FORMATS
    #
    # Examples:
    #
    # 68,99       -> 68.99
    # 1.000,00    -> 1000.00
    # -1.000,00   -> -1000.00
    # 68.99       -> 68.99
    # 1000.00     -> 1000.00
    # ==================================================

    if "," in value:

        if "." in value:

            # European thousands separator +
            # decimal comma:
            #
            # 1.000,00 -> 1000.00

            value = value.replace(
                ".",
                "",
            )

            value = value.replace(
                ",",
                ".",
            )

        else:

            # Decimal comma only:
            #
            # 68,99 -> 68.99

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
            f"Invalid {field_name} "
            f"in {path.name}, "
            f"line {line_number}: "
            f"{original_value!r}"
        ) from exc


# ==================================================
# READ ONE OMIE FILE
# ==================================================

def read_continuous_file(
    path: Path,
) -> tuple[
    list[tuple],
    list[tuple],
    dict,
]:

    match = FILE_PATTERN.match(
        path.name
    )

    if match is None:

        raise ValueError(
            f"Unexpected filename: "
            f"{path.name}"
        )

    file_delivery_date = (
        match.group(1)
    )

    source_id = (
        f"precios_pibcic_"
        f"{file_delivery_date}"
    )

    text = path.read_text(
        encoding="latin-1",
        errors="replace",
    )

    lines = text.splitlines()

    if not lines:

        raise ValueError(
            f"Empty OMIE file: "
            f"{path.name}"
        )

    source_records = []

    for line_number, raw_line in enumerate(
        lines,
        start=1,
    ):

        line = raw_line.strip()

        if not line:

            continue

        fields = line.split(";")

        # Data rows begin with:
        #
        # year ; month ; day ; period
        #
        # Header/report lines are ignored.

        if len(fields) < 4:

            continue

        first_four = [
            field.strip()
            for field in fields[:4]
        ]

        try:

            year = int(
                first_four[0]
            )

            month = int(
                first_four[1]
            )

            day = int(
                first_four[2]
            )

            period = int(
                first_four[3]
            )

        except ValueError:

            # Normal report/header/footer row.
            continue

        # Official PRECIOS_PIBCIC layouts. OMIE removed the unused
        # MO columns from files published from 2026-09-23 onward.
        #
        # 0  year
        # 1  month
        # 2  day
        # 3  period
        # 4  max ES
        # 5  max PT
        # 6  max MO
        # 7  min ES
        # 8  min PT
        # 9  min MO
        # 10 weighted average ES
        # 11 weighted average PT
        # 12 weighted average MO

        if len(fields) >= 12:

            min_es_index = 7
            min_pt_index = 8
            weighted_es_index = 10
            weighted_pt_index = 11

        elif len(fields) >= 10:

            # 0-3 date/period, 4-5 max ES/PT, 6-7 min ES/PT,
            # 8-9 weighted-average ES/PT.
            min_es_index = 6
            min_pt_index = 7
            weighted_es_index = 8
            weighted_pt_index = 9

        else:

            raise ValueError(
                f"Unexpected continuous "
                f"price row in "
                f"{path.name}, "
                f"line {line_number}: "
                f"{raw_line!r}"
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
                f"{delivery_date}"
            ) from exc

        max_es = parse_optional_number(
            fields[4],
            path,
            line_number,
            "maximum ES price",
        )

        max_pt = parse_optional_number(
            fields[5],
            path,
            line_number,
            "maximum PT price",
        )

        min_es = parse_optional_number(
            fields[min_es_index],
            path,
            line_number,
            "minimum ES price",
        )

        min_pt = parse_optional_number(
            fields[min_pt_index],
            path,
            line_number,
            "minimum PT price",
        )

        weighted_es = (
            parse_optional_number(
                fields[weighted_es_index],
                path,
                line_number,
                "weighted-average ES price",
            )
        )

        weighted_pt = (
            parse_optional_number(
                fields[weighted_pt_index],
                path,
                line_number,
                "weighted-average PT price",
            )
        )

        source_records.append(
            {
                "delivery_date":
                    delivery_date,

                "period":
                    period,

                "max_es":
                    max_es,

                "max_pt":
                    max_pt,

                "min_es":
                    min_es,

                "min_pt":
                    min_pt,

                "weighted_es":
                    weighted_es,

                "weighted_pt":
                    weighted_pt,
            }
        )

    if not source_records:

        return (
            [],
            [],
            {
                "source_periods": 0,
                "stats_rows": 0,
                "unified_rows": 0,
                "missing_weighted_es": 0,
                "missing_weighted_pt": 0,
                "empty_source_file": True,
            },
        )

    # ==================================================
    # DUPLICATE PERIOD CHECK
    # ==================================================

    seen = set()

    for record in source_records:

        key = (
            record[
                "delivery_date"
            ],
            record[
                "period"
            ],
        )

        if key in seen:

            raise ValueError(
                f"Duplicate delivery "
                f"date/period in "
                f"{path.name}: "
                f"{key}"
            )

        seen.add(
            key
        )

    # ==================================================
    # BUILD DATABASE ROWS
    # ==================================================

    stats_rows = []

    unified_rows = []

    missing_weighted_es = 0
    missing_weighted_pt = 0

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

        timestamp_utc = str(
            timestamp_utc
        )

        timestamp_market = str(
            timestamp_market
        )

        # ==================================================
        # FULL STATISTICS TABLE
        # ==================================================

        stats_rows.append(
            (
                timestamp_utc,
                timestamp_market,
                delivery_date,
                period,
                "ES",
                record["max_es"],
                record["min_es"],
                record["weighted_es"],
                resolution,
                "OMIE",
                source_id,
            )
        )

        stats_rows.append(
            (
                timestamp_utc,
                timestamp_market,
                delivery_date,
                period,
                "PT",
                record["max_pt"],
                record["min_pt"],
                record["weighted_pt"],
                resolution,
                "OMIE",
                source_id,
            )
        )

        # ==================================================
        # UNIFIED PRICE TABLE
        #
        # Weighted-average traded price is the
        # representative continuous intraday price
        # used by the main dashboard.
        # ==================================================

        if record[
            "weighted_es"
        ] is None:

            missing_weighted_es += 1

        else:

            unified_rows.append(
                (
                    timestamp_utc,
                    timestamp_market,
                    delivery_date,
                    period,
                    "ES",
                    "intraday_continuous",
                    "energy",
                    "none",
                    0,
                    float(
                        record[
                            "weighted_es"
                        ]
                    ),
                    "EUR/MWh",
                    resolution,
                    "OMIE",
                    source_id,
                )
            )

        if record[
            "weighted_pt"
        ] is None:

            missing_weighted_pt += 1

        else:

            unified_rows.append(
                (
                    timestamp_utc,
                    timestamp_market,
                    delivery_date,
                    period,
                    "PT",
                    "intraday_continuous",
                    "energy",
                    "none",
                    0,
                    float(
                        record[
                            "weighted_pt"
                        ]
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

        "stats_rows":
            len(stats_rows),

        "unified_rows":
            len(unified_rows),

        "missing_weighted_es":
            missing_weighted_es,

        "missing_weighted_pt":
            missing_weighted_pt,

        "empty_source_file":
            False,
    }

    return (
        stats_rows,
        unified_rows,
        stats,
    )


# ==================================================
# CREATE CONTINUOUS STATISTICS TABLE
# ==================================================

def create_continuous_stats_table(
    connection,
) -> None:

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS
            intraday_continuous_price_stats
        (

            timestamp_utc TEXT NOT NULL,

            timestamp_market TEXT NOT NULL,

            market_date TEXT NOT NULL,

            period INTEGER NOT NULL,

            country TEXT NOT NULL,

            max_price_eur_mwh REAL,

            min_price_eur_mwh REAL,

            weighted_avg_price_eur_mwh REAL,

            native_resolution_minutes
                INTEGER NOT NULL,

            source TEXT NOT NULL,

            source_id TEXT NOT NULL,

            PRIMARY KEY (
                timestamp_utc,
                country,
                source_id
            )
        );
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS
            idx_continuous_stats_query

        ON intraday_continuous_price_stats (
            country,
            market_date
        );
        """
    )


# ==================================================
# INSERT FULL STATISTICS
# ==================================================

def insert_stats_rows(
    connection,
    rows: list[tuple],
) -> None:

    if not rows:

        return

    connection.executemany(
        """
        INSERT INTO
            intraday_continuous_price_stats
        (

            timestamp_utc,
            timestamp_market,
            market_date,
            period,

            country,

            max_price_eur_mwh,
            min_price_eur_mwh,
            weighted_avg_price_eur_mwh,

            native_resolution_minutes,

            source,
            source_id
        )

        VALUES (
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?
        )

        ON CONFLICT (
            timestamp_utc,
            country,
            source_id
        )

        DO UPDATE SET

            timestamp_market =
                excluded.timestamp_market,

            market_date =
                excluded.market_date,

            period =
                excluded.period,

            max_price_eur_mwh =
                excluded.max_price_eur_mwh,

            min_price_eur_mwh =
                excluded.min_price_eur_mwh,

            weighted_avg_price_eur_mwh =
                excluded.weighted_avg_price_eur_mwh,

            native_resolution_minutes =
                excluded.native_resolution_minutes,

            source =
                excluded.source;
        """,
        rows,
    )


# ==================================================
# INSERT UNIFIED PRICE ROWS
# ==================================================

def insert_unified_rows(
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
    missing_weighted_es: int,
    missing_weighted_pt: int,
    empty_files: list[str],
) -> None:

    stats_rows = connection.execute(
        """
        SELECT COUNT(*)

        FROM intraday_continuous_price_stats;
        """
    ).fetchone()[0]

    unified_rows = connection.execute(
        """
        SELECT COUNT(*)

        FROM market_price_data

        WHERE market =
            'intraday_continuous';
        """
    ).fetchone()[0]

    first_date, last_date = (
        connection.execute(
            """
            SELECT
                MIN(market_date),
                MAX(market_date)

            FROM
                intraday_continuous_price_stats;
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
                'intraday_continuous'

            GROUP BY country

            ORDER BY country;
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
                'intraday_continuous'

            GROUP BY
                native_resolution_minutes

            ORDER BY
                native_resolution_minutes;
            """
        ).fetchall()
    )

    expected_stats_rows = (
        source_periods * 2
    )

    expected_unified_rows = (
        source_periods * 2
        - missing_weighted_es
        - missing_weighted_pt
    )

    print()
    print("=" * 70)

    print(
        "OMIE CONTINUOUS INTRADAY LOAD SUMMARY"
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

    print()

    print(
        f"Expected statistics rows: "
        f"{expected_stats_rows}"
    )

    print(
        f"Actual statistics rows: "
        f"{stats_rows}"
    )

    print()

    print(
        f"Missing ES weighted prices: "
        f"{missing_weighted_es}"
    )

    print(
        f"Missing PT weighted prices: "
        f"{missing_weighted_pt}"
    )

    print()

    print(
        f"Expected unified price rows: "
        f"{expected_unified_rows}"
    )

    print(
        f"Actual unified price rows: "
        f"{unified_rows}"
    )

    print()

    print(
        f"Files with no delivery rows: "
        f"{len(empty_files)}"
    )

    print(
        f"First delivery date: "
        f"{first_date}"
    )

    print(
        f"Last delivery date: "
        f"{last_date}"
    )

    print()

    print(
        "Unified rows by country:"
    )

    for country, count in country_counts:

        print(
            f"  {country}: "
            f"{count}"
        )

    print()

    print(
        "Unified rows by native resolution:"
    )

    for (
        resolution,
        count,
    ) in resolution_counts:

        print(
            f"  {resolution} min: "
            f"{count}"
        )

    if empty_files:

        print()
        print(
            "Examples of empty source files:"
        )

        for filename in (
            empty_files[:10]
        ):

            print(
                f"  {filename}"
            )

    consistency_passed = (
        stats_rows
        == expected_stats_rows

        and unified_rows
        == expected_unified_rows
    )

    print()
    print("=" * 70)

    if consistency_passed:

        print(
            "CONTINUOUS INTRADAY "
            "LOAD CONSISTENCY PASSED"
        )

    else:

        print(
            "CONTINUOUS INTRADAY "
            "LOAD CONSISTENCY FAILED"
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
            "No precios_pibcic files found."
        )

    print("=" * 70)

    print(
        "LOADING OMIE CONTINUOUS INTRADAY"
    )

    print("=" * 70)

    print(
        f"Latest-revision files found: "
        f"{len(selected_files)}"
    )

    files_processed = 0
    total_source_periods = 0

    total_missing_weighted_es = 0
    total_missing_weighted_pt = 0

    empty_files = []

    with get_database_connection() as connection:

        create_market_price_table(
            connection
        )

        create_continuous_stats_table(
            connection
        )

        # Rebuild only continuous-intraday data.
        # Day-ahead and auction data remain untouched.

        connection.execute(
            """
            DELETE FROM market_price_data

            WHERE market =
                'intraday_continuous';
            """
        )

        connection.execute(
            """
            DELETE FROM
                intraday_continuous_price_stats;
            """
        )

        for index, (
            delivery_date,
            revision,
            path,
        ) in enumerate(
            selected_files,
            start=1,
        ):

            (
                stats_rows,
                unified_rows,
                stats,
            ) = read_continuous_file(
                path
            )

            insert_stats_rows(
                connection,
                stats_rows,
            )

            insert_unified_rows(
                connection,
                unified_rows,
            )

            files_processed += 1

            total_source_periods += (
                stats[
                    "source_periods"
                ]
            )

            total_missing_weighted_es += (
                stats[
                    "missing_weighted_es"
                ]
            )

            total_missing_weighted_pt += (
                stats[
                    "missing_weighted_pt"
                ]
            )

            if stats[
                "empty_source_file"
            ]:

                empty_files.append(
                    path.name
                )

            if (
                index == 1
                or index % 250 == 0
                or index
                == len(selected_files)
            ):

                print(
                    f"[{index}/"
                    f"{len(selected_files)}] "
                    f"{delivery_date} "
                    f"revision {revision}"
                )

        connection.commit()

        report(
            connection=connection,

            files_processed=
                files_processed,

            source_periods=
                total_source_periods,

            missing_weighted_es=
                total_missing_weighted_es,

            missing_weighted_pt=
                total_missing_weighted_pt,

            empty_files=
                empty_files,
        )


if __name__ == "__main__":

    main()
