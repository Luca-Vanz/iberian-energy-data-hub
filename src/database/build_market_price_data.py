from src.config import IS_PUBLIC
from src.database.connection import get_database_connection


DAY_AHEAD_15_MIN_START = "20251001"


def create_market_price_table(connection) -> None:

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS market_price_data (

            timestamp_utc TEXT NOT NULL,
            timestamp_market TEXT NOT NULL,
            market_date TEXT NOT NULL,
            period INTEGER NOT NULL,

            country TEXT NOT NULL,

            market TEXT NOT NULL,
            market_stage TEXT NOT NULL,
            direction TEXT NOT NULL,

            session INTEGER NOT NULL,

            price_value REAL NOT NULL,
            price_unit TEXT NOT NULL,

            native_resolution_minutes INTEGER NOT NULL,

            source TEXT NOT NULL,
            source_id TEXT NOT NULL,

            PRIMARY KEY (
                timestamp_utc,
                country,
                market,
                market_stage,
                direction,
                session,
                source_id
            )
        );
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS
            idx_market_price_query

        ON market_price_data (
            market,
            country,
            market_date,
            direction
        );
        """
    )

    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS
            idx_market_price_timestamp

        ON market_price_data (
            timestamp_utc
        );
        """
    )


def sync_omie_day_ahead(connection) -> None:

    connection.execute(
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

        SELECT

            timestamp_utc,
            timestamp_market,
            market_date,
            period,

            bidding_zone,

            'day_ahead',
            'energy',
            'none',

            0,

            price_eur_mwh,
            'EUR/MWh',

            CASE
                WHEN market_date >= ?
                    THEN 15
                ELSE 60
            END,

            'OMIE',
            'marginalpdbc'

        FROM omie_day_ahead_prices

        WHERE 1 = 1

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
                excluded.native_resolution_minutes;
        """,
        (
            DAY_AHEAD_15_MIN_START,
        ),
    )


def report(connection) -> None:

    total_rows = connection.execute(
        """
        SELECT COUNT(*)
        FROM market_price_data;
        """
    ).fetchone()[0]

    day_ahead_rows = connection.execute(
        """
        SELECT COUNT(*)

        FROM market_price_data

        WHERE market = 'day_ahead';
        """
    ).fetchone()[0]

    first_date, last_date = connection.execute(
        """
        SELECT
            MIN(market_date),
            MAX(market_date)

        FROM market_price_data

        WHERE market = 'day_ahead';
        """
    ).fetchone()

    country_counts = connection.execute(
        """
        SELECT
            country,
            COUNT(*)

        FROM market_price_data

        WHERE market = 'day_ahead'

        GROUP BY country

        ORDER BY country;
        """
    ).fetchall()

    resolution_counts = connection.execute(
        """
        SELECT
            native_resolution_minutes,
            COUNT(*)

        FROM market_price_data

        WHERE market = 'day_ahead'

        GROUP BY native_resolution_minutes

        ORDER BY native_resolution_minutes;
        """
    ).fetchall()

    print("=" * 65)
    print("UNIFIED MARKET PRICE DATABASE")
    print("=" * 65)

    print(
        f"Total market price rows: "
        f"{total_rows}"
    )

    print(
        f"Day-ahead rows: "
        f"{day_ahead_rows}"
    )

    print(
        f"First day-ahead date: "
        f"{first_date}"
    )

    print(
        f"Last day-ahead date: "
        f"{last_date}"
    )

    print()

    print("Rows by country:")

    for country, count in country_counts:

        print(
            f"  {country}: {count}"
        )

    print()

    print(
        "Rows by native resolution:"
    )

    for resolution, count in resolution_counts:

        print(
            f"  {resolution} min: "
            f"{count}"
        )

    print("=" * 65)


def main() -> None:

    if IS_PUBLIC:

        raise RuntimeError(
            "Do not build market-price data "
            "while IBERIAN_APP_MODE=public."
        )

    with get_database_connection() as connection:

        create_market_price_table(
            connection
        )

        sync_omie_day_ahead(
            connection
        )

        connection.commit()

        report(
            connection
        )


if __name__ == "__main__":

    main()