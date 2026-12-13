"""Build the location master (B-01, detailed design 1-9).

Usage (run from the project root; needs AWS credentials and internet access):

    OAG_PARQUET_URI=s3://<oag-bucket>/<oag-key> uv run python scripts/build_locations.py
    # or: uv run python scripts/build_locations.py --oag-uri s3://<oag-bucket>/<oag-key>

Output: data/locations/{airports,cities,aliases}.csv. Review the contents before committing.
"""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from locations_builder.merge import MASTER_FILES, MasterData, build_master, read_manual_aliases, write_master
from locations_builder.oag_codes import extract_oag_codes
from locations_builder.ourairports import fetch_ourairports
from locations_builder.wikidata import fetch_wikidata
from pydantic import TypeAdapter, ValidationError

from flight_time_mcp.config import DEFAULT_AWS_REGION

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "locations"
DEFAULT_MANUAL = ROOT / "scripts" / "data" / "manual_aliases.csv"


def _env_flag(name: str) -> bool:
    """Read a boolean environment variable the same way the server's Settings does (pydantic)."""
    value = os.environ.get(name)
    if value is None:
        return False
    try:
        return TypeAdapter(bool).validate_python(value)
    except ValidationError:
        raise SystemExit(f"{name} must be a boolean (true/false): {value!r}") from None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the location master CSVs (B-01)")
    # Required: from --oag-uri or OAG_PARQUET_URI (no default, the data location is deployment-specific)
    parser.add_argument("--oag-uri", default=os.environ.get("OAG_PARQUET_URI") or None)
    # The region default is shared with the server settings (flight_time_mcp.config)
    parser.add_argument("--aws-region", default=os.environ.get("AWS_REGION", DEFAULT_AWS_REGION))
    parser.add_argument("--manual", type=Path, default=DEFAULT_MANUAL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    # Development helper: install the DuckDB httpfs/aws extensions if they are missing
    parser.add_argument(
        "--install-extensions",
        action=argparse.BooleanOptionalAction,
        default=None,  # not given: read DUCKDB_INSTALL_EXTENSIONS (so the option wins over a bad value)
    )
    args = parser.parse_args()
    if not args.oag_uri:
        parser.error("the OAG data location is required: pass --oag-uri or set OAG_PARQUET_URI")

    print("1/4 Extracting airport and city codes from the OAG data")
    install_extensions = (
        _env_flag("DUCKDB_INSTALL_EXTENSIONS") if args.install_extensions is None else args.install_extensions
    )
    oag = extract_oag_codes(args.oag_uri, args.aws_region, install_extensions=install_extensions)
    print(f"  {len(oag)} airports, {len({a.city_code for a in oag.values()})} cities")

    try:
        print("2/4 Fetching OurAirports")
        ourairports = fetch_ourairports()
        print(f"  {len(ourairports)} airports with an IATA code")
        print("3/4 Querying Wikidata")
        wikidata = fetch_wikidata(oag.keys())
        print(f"  {len(wikidata)} matches")
    except Exception as e:
        print(f"Failed to fetch external data; exiting without writing anything: {e}", file=sys.stderr)
        return 1

    print("4/4 Building and writing the location master")
    data = build_master(oag, ourairports, wikidata, read_manual_aliases(args.manual))
    replace_master_files(data, args.output)
    print_report(data, args.output)
    return 0


def replace_master_files(data: MasterData, output: Path) -> None:
    """Replace the three CSVs together. On failure partway through, restore the original files.

    Works on the same filesystem (same parent directory as the output) and swaps files with os.replace.
    """
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".locations-", dir=output.parent) as tmp:
        new_dir = Path(tmp) / "new"
        backup_dir = Path(tmp) / "backup"
        backup_dir.mkdir()
        write_master(data, new_dir)

        replaced: list[str] = []
        try:
            for name in MASTER_FILES:
                if (output / name).exists():
                    (output / name).replace(backup_dir / name)
                (new_dir / name).replace(output / name)
                replaced.append(name)
        except OSError:
            for name in MASTER_FILES:
                if (backup_dir / name).exists():
                    (backup_dir / name).replace(output / name)
                elif name in replaced:
                    (output / name).unlink(missing_ok=True)
            raise


def print_report(data: MasterData, output: Path) -> None:
    print()
    print(f"Output: {output}")
    print(f"  airports.csv : {len(data.airports)} rows")
    print(f"  cities.csv   : {len(data.cities)} rows")
    print(f"  aliases.csv  : {len(data.aliases)} rows")
    print(f"  Airports without a Japanese name: {len(data.airports_without_ja)}")
    print(f"  Cities without a Japanese name: {len(data.cities_without_ja)}")
    print(f"  Airports without a name: {len(data.airports_without_name)} {data.airports_without_name[:20]}")
    print(f"  Airports not in OurAirports: {len(data.airports_not_in_ourairports)}")
    print(f"    {data.airports_not_in_ourairports[:50]}")
    if data.skipped_manual:
        print(f"  Manual aliases skipped (not in the location master): {data.skipped_manual}")


if __name__ == "__main__":
    sys.exit(main())
