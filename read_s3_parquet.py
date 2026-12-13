"""
Sample script that reads Parquet data on S3 with DuckDB.

Usage:
  OAG_PARQUET_URI=s3://<oag-bucket>/<oag-key> uv run python read_s3_parquet.py
  uv run python read_s3_parquet.py s3://<oag-bucket>/<oag-key>

Files without an extension (e.g. part-00000, data_0001) can still be
read with read_parquet() as long as they are Parquet.
"""

import os
import sys

import duckdb

# Official column names of the OAG schedule data (the Parquet files carry no
# column names, so they are assigned explicitly from the known schema)
OAG_COLUMNS = [
    "CARRIER", "CARRIER_CD_ICAO", "FLTNO", "FLTSUFFX", "DEPAPT",
    "DEP_PORT_CD_ICAO", "DEPTERM", "DEPCITY", "DEPCTRY", "ARRAPT",
    "ARR_PORT_CD_ICAO", "ARRTERM", "ARRCITY", "ARRCTRY", "DEPTIM",
    "ARRTIM", "ARRDAY", "ELPTIM", "FLIGHT_DATE", "STOPS",
    "GENACFT", "INPACFT", "EQUIPMENT_CD_ICAO", "ACFTCHANGE", "SERVICE",
    "PX", "MEALS", "FRTCLASS", "TONS", "COMM10_50",
    "OPERATING", "GHOST", "DUPCARFL", "SAD", "SAD_NAME",
    "ACFT_OWNER", "RESTRICT", "DOMINT", "ROUTING", "LONGEST",
    "INTAPT", "DISTANCE", "GOVT_APP", "INFLTSERVICE", "SECUREFLT",
    "FIRST_CLASS_SEATS", "BUSINESS_CLASS_SEATS", "PREMIUM_ECONOMY_CLASS_SEATS",
    "ECONOMY_PLUS_CLASS_SEATS", "ECONOMY_CLASS_SEATS", "TOTAL_SEATS",
    "OAG_SCHEDULE_FINGERPRINT", "FILE_DATE",
]


def main():
    base_path = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("OAG_PARQUET_URI")
    if not base_path:
        sys.exit("Pass the Parquet location as an argument or set OAG_PARQUET_URI")

    con = duckdb.connect()

    # Install and load the httpfs extension needed for S3 access
    con.execute("INSTALL httpfs;")
    con.execute("LOAD httpfs;")

    # With IAM roles: the CREDENTIAL_CHAIN provider automatically detects
    # EC2 instance roles, ECS task roles, AssumeRole, etc.
    # (When run locally, ~/.aws/credentials and AWS_PROFILE are also used)
    con.execute(
        """
        CREATE OR REPLACE SECRET s3_secret (
            TYPE S3,
            PROVIDER CREDENTIAL_CHAIN,
            REGION 'ap-northeast-1'
        );
        """
    )

    query = "SELECT * FROM read_parquet($path)"

    print(f"Running: {query} (path={base_path})")
    df = con.execute(query, {"path": base_path}).df()

    # Parquet has no column names, so assign the known OAG schema names
    if len(df.columns) == len(OAG_COLUMNS):
        df.columns = OAG_COLUMNS
    else:
        print(
            f"Warning: column count mismatch "
            f"(data: {len(df.columns)} columns, schema: {len(OAG_COLUMNS)} columns)."
            " Skipping column name assignment."
        )

    print(f"Rows: {len(df)}")
    print(df.head())

    return df


if __name__ == "__main__":
    main()

