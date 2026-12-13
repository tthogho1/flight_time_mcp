"""単体テスト: build_locations.py（docs/tests/unit/locations-builder.md 3-5）。"""

import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

import build_locations
import pytest
from locations_builder.merge import MASTER_FILES, MasterData, build_master, write_master

from tests.conftest import DUMMY_OAG_URI
from tests.unit.builder_helpers import oa, oag, wd

FILES = tuple(MASTER_FILES)


def _data() -> MasterData:
    return build_master(
        {"HND": oag("HND", "TYO", "JP", 100)},
        {"HND": oa("HND", "Tokyo Haneda International Airport", "Tokyo", "JP")},
        {"HND": wd("HND", label_ja="羽田空港", city_en="Tokyo", city_ja="東京")},
        [],
    )


def _write_old(output: Path, names: tuple[str, ...] = FILES) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name in names:
        (output / name).write_text("old", encoding="utf-8")


def _read_all(directory: Path) -> dict[str, str]:
    return {name: (directory / name).read_text(encoding="utf-8") for name in FILES}


def _leftovers(parent: Path) -> list[Path]:
    return [p for p in parent.iterdir() if p.name.startswith(".locations-")]


def _fail_replace(monkeypatch: pytest.MonkeyPatch, fail_name: str) -> None:
    """一時ディレクトリの new/<fail_name> を output へ置く呼び出しだけ OSError にする。"""
    real = Path.replace

    def fake(self: Path, target):
        if self.name == fail_name and self.parent.name == "new":
            raise OSError("boom")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", fake)


# --------------------------------------------------------------------------
# replace_master_files
# --------------------------------------------------------------------------


def test_ut_rep_001_新規の出力先への書き出し(tmp_path):
    output = tmp_path / "data" / "locations"
    data = _data()
    build_locations.replace_master_files(data, output)
    expected_dir = tmp_path / "expected"
    write_master(data, expected_dir)
    assert _read_all(output) == _read_all(expected_dir)
    assert _leftovers(tmp_path / "data") == []


def test_ut_rep_002_既存のファイルの置き換え(tmp_path):
    output = tmp_path / "locations"
    _write_old(output)
    (output / "README.txt").write_text("keep", encoding="utf-8")
    data = _data()
    build_locations.replace_master_files(data, output)
    for name, text in _read_all(output).items():
        assert text != "old", name
        assert text.startswith(("airport_code", "city_code", "alias_norm")), name
    assert (output / "README.txt").read_text(encoding="utf-8") == "keep"


def test_ut_rep_003_途中で失敗したら元に戻す(tmp_path, monkeypatch):
    output = tmp_path / "locations"
    _write_old(output)
    _fail_replace(monkeypatch, "cities.csv")
    with pytest.raises(OSError, match="boom"):
        build_locations.replace_master_files(_data(), output)
    assert _read_all(output) == dict.fromkeys(FILES, "old")
    assert _leftovers(tmp_path) == []


def test_ut_rep_004_元のファイルがなかった場合の失敗(tmp_path, monkeypatch):
    output = tmp_path / "locations"
    output.mkdir()
    _fail_replace(monkeypatch, "cities.csv")
    with pytest.raises(OSError, match="boom"):
        build_locations.replace_master_files(_data(), output)
    assert [p.name for p in output.iterdir() if p.name in FILES] == []


def test_ut_rep_005_一部のファイルだけがあった場合の失敗(tmp_path, monkeypatch):
    output = tmp_path / "locations"
    _write_old(output, ("airports.csv",))
    _fail_replace(monkeypatch, "aliases.csv")
    with pytest.raises(OSError, match="boom"):
        build_locations.replace_master_files(_data(), output)
    assert (output / "airports.csv").read_text(encoding="utf-8") == "old"
    assert not (output / "cities.csv").exists()
    assert not (output / "aliases.csv").exists()


def test_ut_rep_006_作業ディレクトリは出力先と同じ場所に作る(tmp_path, monkeypatch):
    calls: list[dict] = []
    real = tempfile.TemporaryDirectory

    def wrapper(*args, **kwargs):
        calls.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(build_locations.tempfile, "TemporaryDirectory", wrapper)
    output = tmp_path / "data" / "locations"
    build_locations.replace_master_files(_data(), output)
    assert len(calls) == 1
    assert Path(calls[0]["dir"]) == output.parent
    assert calls[0]["prefix"] == ".locations-"


def test_ut_rep_007_書き出しに失敗したら既存のファイルに触れない(tmp_path, monkeypatch):
    output = tmp_path / "locations"
    _write_old(output)
    monkeypatch.setattr(build_locations, "write_master", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        build_locations.replace_master_files(_data(), output)
    assert _read_all(output) == dict.fromkeys(FILES, "old")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


@pytest.fixture
def main_env(tmp_path, monkeypatch):
    """main() の外部取得をモックにし、sys.argv と環境変数を整える。"""
    manual = tmp_path / "manual.csv"
    manual.write_text("kind,code,alias,lang,is_primary\n", encoding="utf-8")
    output = tmp_path / "out" / "locations"
    mocks = SimpleMocks(
        extract=Mock(return_value={"HND": oag("HND", "TYO", "JP", 100)}),
        ourairports=Mock(return_value={"HND": oa("HND", "Tokyo Haneda Airport", "Tokyo", "JP")}),
        wikidata=Mock(return_value={"HND": wd("HND", label_ja="羽田空港", city_en="Tokyo", city_ja="東京")}),
    )
    monkeypatch.setattr(build_locations, "extract_oag_codes", mocks.extract)
    monkeypatch.setattr(build_locations, "fetch_ourairports", mocks.ourairports)
    monkeypatch.setattr(build_locations, "fetch_wikidata", mocks.wikidata)
    monkeypatch.setenv("OAG_PARQUET_URI", DUMMY_OAG_URI)  # 必須（既定値はない）
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("DUCKDB_INSTALL_EXTENSIONS", raising=False)
    monkeypatch.setattr(sys, "argv", ["build_locations.py", "--manual", str(manual), "--output", str(output)])
    mocks.manual = manual
    mocks.output = output
    return mocks


class SimpleMocks:
    def __init__(self, extract: Mock, ourairports: Mock, wikidata: Mock) -> None:
        self.extract = extract
        self.ourairports = ourairports
        self.wikidata = wikidata
        self.manual: Path
        self.output: Path


def test_ut_rep_010_main_正常終了(main_env, capsys):
    assert build_locations.main() == 0
    for name in FILES:
        assert (main_env.output / name).exists()
    assert list(main_env.wikidata.call_args.args[0]) == ["HND"]
    out = capsys.readouterr().out
    for name in FILES:
        assert name in out


def test_ut_rep_011_main_ourairports_の取得失敗(main_env, capsys):
    _write_old(main_env.output)
    main_env.ourairports.side_effect = RuntimeError("giving up")
    assert build_locations.main() == 1
    assert "giving up" in capsys.readouterr().err
    main_env.wikidata.assert_not_called()
    assert _read_all(main_env.output) == dict.fromkeys(FILES, "old")


def test_ut_rep_012_main_wikidata_の取得失敗(main_env):
    main_env.wikidata.side_effect = RuntimeError("giving up")
    assert build_locations.main() == 1
    assert not main_env.output.exists()


def test_ut_rep_013_main_a_既定値(main_env):
    build_locations.main()
    assert main_env.extract.call_args.args == (DUMMY_OAG_URI, "ap-northeast-1")
    assert main_env.extract.call_args.kwargs == {"install_extensions": False}


def test_ut_rep_013_main_b_環境変数(main_env, monkeypatch):
    monkeypatch.setenv("OAG_PARQUET_URI", "/e/oag.parquet")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    build_locations.main()
    assert main_env.extract.call_args.args == ("/e/oag.parquet", "us-east-1")


def test_ut_rep_013_main_c_コマンドライン引数が最優先(main_env, monkeypatch):
    monkeypatch.setenv("OAG_PARQUET_URI", "/e/oag.parquet")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--oag-uri", "/c/oag.parquet", "--aws-region", "eu-west-1"])
    build_locations.main()
    assert main_env.extract.call_args.args == ("/c/oag.parquet", "eu-west-1")


@pytest.mark.parametrize("skipped", [[], ["airport:XXX:どこか"]], ids=["a", "b"])
def test_ut_rep_014_print_report(capsys, tmp_path, skipped):
    data = MasterData(
        airports=[{"airport_code": "A"}, {"airport_code": "B"}],
        cities=[{"city_code": "C"}],
        aliases=[{}] * 5,
        airports_without_ja=["A"],
        cities_without_ja=[],
        airports_not_in_ourairports=["B"],
        skipped_manual=skipped,
    )
    build_locations.print_report(data, tmp_path / "out")
    out = capsys.readouterr().out
    assert str(tmp_path / "out") in out
    assert "airports.csv : 2 rows" in out
    assert "cities.csv   : 1 rows" in out
    assert "aliases.csv  : 5 rows" in out
    assert "Airports without a Japanese name: 1" in out
    assert "Cities without a Japanese name: 0" in out
    assert "Airports not in OurAirports: 1" in out
    assert "B" in out
    assert ("airport:XXX:どこか" in out) is bool(skipped)


@pytest.mark.parametrize(
    ("env", "argv", "expected"),
    [
        (None, [], False),
        ("true", [], True),
        ("1", [], True),
        ("0", [], False),
        (None, ["--install-extensions"], True),
        ("true", ["--no-install-extensions"], False),
        ("false", ["--install-extensions"], True),
        ("maybe", ["--no-install-extensions"], False),
        ("maybe", ["--install-extensions"], True),
    ],
    ids=["d", "e", "e-1", "e-0", "f", "g", "h", "i", "j"],
)
def test_ut_rep_013_main_install_extensions(main_env, monkeypatch, env, argv, expected):
    if env is not None:
        monkeypatch.setenv("DUCKDB_INSTALL_EXTENSIONS", env)
    monkeypatch.setattr(sys, "argv", [*sys.argv, *argv])
    assert build_locations.main() == 0
    assert main_env.extract.call_args.kwargs == {"install_extensions": expected}


def test_ut_rep_013_main_k_環境変数が不正値で引数なし(main_env, monkeypatch):
    monkeypatch.setenv("DUCKDB_INSTALL_EXTENSIONS", "maybe")
    with pytest.raises(SystemExit, match="DUCKDB_INSTALL_EXTENSIONS must be a boolean"):
        build_locations.main()
    main_env.extract.assert_not_called()
    assert not main_env.output.exists()


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_ut_rep_013_main_l_oag_の場所がない(main_env, monkeypatch, capsys, value):
    if value is None:
        monkeypatch.delenv("OAG_PARQUET_URI", raising=False)
    else:
        monkeypatch.setenv("OAG_PARQUET_URI", value)
    with pytest.raises(SystemExit) as exc_info:
        build_locations.main()
    assert exc_info.value.code == 2
    assert "--oag-uri or set OAG_PARQUET_URI" in capsys.readouterr().err
    main_env.extract.assert_not_called()


def test_ut_rep_013_main_m_oag_の場所は引数だけでもよい(main_env, monkeypatch):
    monkeypatch.delenv("OAG_PARQUET_URI", raising=False)
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--oag-uri", "/c/oag.parquet"])
    assert build_locations.main() == 0
    assert main_env.extract.call_args.args[0] == "/c/oag.parquet"
