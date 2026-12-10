"""Build the location master (B-01, detailed design 1-9).

Usage (run from the project root; needs AWS credentials and internet access):

    uv run python scripts/build_locations.py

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

from flight_time_mcp.config import DEFAULT_AWS_REGION, DEFAULT_OAG_PARQUET_URI

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT / "data" / "locations"
DEFAULT_MANUAL = ROOT / "scripts" / "data" / "manual_aliases.csv"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the location master CSVs (B-01)")
    # Defaults are shared with the server settings (flight_time_mcp.config)
    parser.add_argument("--oag-uri", default=os.environ.get("OAG_PARQUET_URI", DEFAULT_OAG_PARQUET_URI))
    parser.add_argument("--aws-region", default=os.environ.get("AWS_REGION", DEFAULT_AWS_REGION))
    parser.add_argument("--manual", type=Path, default=DEFAULT_MANUAL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    print("1/4 OAG データから空港・都市コードを抽出")
    oag = extract_oag_codes(args.oag_uri, args.aws_region)
    print(f"  空港 {len(oag)} 件、都市 {len({a.city_code for a in oag.values()})} 件")

    try:
        print("2/4 OurAirports を取得")
        ourairports = fetch_ourairports()
        print(f"  IATA コード付きの空港 {len(ourairports)} 件")
        print("3/4 Wikidata を問い合わせ")
        wikidata = fetch_wikidata(oag.keys())
        print(f"  該当 {len(wikidata)} 件")
    except Exception as e:
        print(f"外部データの取得に失敗したため、何も書き出さずに終了します: {e}", file=sys.stderr)
        return 1

    print("4/4 地点マスタを組み立てて書き出し")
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
    print(f"出力先: {output}")
    print(f"  airports.csv : {len(data.airports)} 件")
    print(f"  cities.csv   : {len(data.cities)} 件")
    print(f"  aliases.csv  : {len(data.aliases)} 件")
    print(f"  日本語名がない空港: {len(data.airports_without_ja)} 件")
    print(f"  日本語名がない都市: {len(data.cities_without_ja)} 件")
    print(f"  名前がない空港: {len(data.airports_without_name)} 件 {data.airports_without_name[:20]}")
    print(f"  OurAirports にない空港: {len(data.airports_not_in_ourairports)} 件")
    print(f"    {data.airports_not_in_ourairports[:50]}")
    if data.skipped_manual:
        print(f"  地点マスタにないため使わなかった手作業の別名: {data.skipped_manual}")


if __name__ == "__main__":
    sys.exit(main())
