"""地点マスタ作成（B-01）の結合テスト用ヘルパー（外部サービスのモックと main() の実行）。

OurAirports・Wikidata は httpx.MockTransport で返すレスポンスを固定する（実際には接続しない）。
リトライの待機（time.sleep）は記録だけして待たない。
"""

import csv
import shutil
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import build_locations
import httpx
import pytest
from locations_builder import http as http_module
from locations_builder.oag_codes import OagAirport

from tests.fixtures.make_integration_fixtures import (
    DSMB_MANUAL,
    DSMB_MANUAL_HEADER,
    DSMB_WIKIDATA,
    ourairports_csv,
)

# monkeypatch で差し替える前の本物（差し替えのたびに継承が連なって transport が上書きされるのを防ぐ）
_REAL_HTTPX_CLIENT = httpx.Client

OURAIRPORTS_HOST = "davidmegginson.github.io"
WIKIDATA_HOST = "query.wikidata.org"
_VALUES = "VALUES ?iata {"


@dataclass
class Recorded:
    method: str
    url: str
    headers: dict[str, str]
    body: str
    timeout: dict[str, Any] | None


@dataclass
class ExternalWorld:
    """OurAirports・Wikidata のモック。受けたリクエストと待機時間を記録する。"""

    ourairports_text: str = field(default_factory=ourairports_csv)
    wikidata_bindings: list[dict[str, Any]] = field(default_factory=lambda: list(DSMB_WIKIDATA))
    # 1 回目から順に返す失敗（ステータス, ヘッダー）。使い切ったら正常応答
    ourairports_failures: list[tuple[int, dict[str, str]]] = field(default_factory=list)
    wikidata_failures: list[tuple[int, dict[str, str]]] = field(default_factory=list)
    ourairports_always: int | None = None
    wikidata_always: int | None = None
    # 要求された IATA コードから binding を作る（指定時は wikidata_bindings より優先）
    wikidata_factory: Callable[[list[str]], list[dict[str, Any]]] | None = None
    requests: list[Recorded] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)

    # -- 集計 ---------------------------------------------------------------
    def _of(self, host: str) -> list[Recorded]:
        return [r for r in self.requests if host in r.url]

    @property
    def ourairports_requests(self) -> list[Recorded]:
        return self._of(OURAIRPORTS_HOST)

    @property
    def wikidata_requests(self) -> list[Recorded]:
        return self._of(WIKIDATA_HOST)

    @staticmethod
    def requested_codes(request: Recorded) -> list[str]:
        """Wikidata への問い合わせの VALUES に含まれる IATA コード。"""
        query = parse_qs(request.body)["query"][0]
        values = query.split(_VALUES, 1)[1].split("}", 1)[0]
        return [code.strip('"') for code in values.split()]

    # -- モックの本体 ---------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(
            Recorded(
                method=request.method,
                url=str(request.url),
                headers={k.lower(): v for k, v in request.headers.items()},
                body=request.content.decode("utf-8", errors="replace"),
                timeout=request.extensions.get("timeout"),
            )
        )
        host = request.url.host
        if host == OURAIRPORTS_HOST:
            return self._ourairports(request)
        if host == WIKIDATA_HOST:
            return self._wikidata(request)
        self.unexpected.append(str(request.url))
        raise httpx.ConnectError("unexpected host in test", request=request)

    def _ourairports(self, request: httpx.Request) -> httpx.Response:
        index = len(self.ourairports_requests) - 1
        if self.ourairports_always is not None:
            return httpx.Response(self.ourairports_always, request=request)
        if index < len(self.ourairports_failures):
            status, headers = self.ourairports_failures[index]
            return httpx.Response(status, headers=headers, request=request)
        return httpx.Response(200, text=self.ourairports_text, request=request)

    def _wikidata(self, request: httpx.Request) -> httpx.Response:
        index = len(self.wikidata_requests) - 1
        if self.wikidata_always is not None:
            return httpx.Response(self.wikidata_always, request=request)
        if index < len(self.wikidata_failures):
            status, headers = self.wikidata_failures[index]
            return httpx.Response(status, headers=headers, request=request)
        codes = self.requested_codes(self.requests[-1])
        if self.wikidata_factory is not None:
            bindings = self.wikidata_factory(codes)
        else:
            bindings = [b for b in self.wikidata_bindings if b["iata"]["value"] in codes]
        return httpx.Response(
            200,
            json={"results": {"bindings": bindings}},
            headers={"Content-Type": "application/sparql-results+json"},
            request=request,
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """httpx.Client を MockTransport 付きにし、リトライの待機を記録だけにする。"""
        transport = httpx.MockTransport(self.handler)

        class _MockedClient(_REAL_HTTPX_CLIENT):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs["transport"] = transport
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(httpx, "Client", _MockedClient)
        monkeypatch.setattr(http_module, "time", SimpleNamespace(sleep=self.sleeps.append))


# ---------------------------------------------------------------------------
# main() の実行
# ---------------------------------------------------------------------------


@dataclass
class B01Run:
    rc: int
    exception: Exception | None
    output: Path
    stdout: str
    stderr: str
    world: ExternalWorld

    @property
    def parent(self) -> Path:
        return self.output.parent


def write_manual(path: Path, rows: Iterable[tuple[str, ...]] = DSMB_MANUAL) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(DSMB_MANUAL_HEADER)
        writer.writerows(rows)
    return path


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def master_bytes(directory: Path) -> dict[str, bytes]:
    return {name: (directory / name).read_bytes() for name in ("airports.csv", "cities.csv", "aliases.csv")}


def jkt_oag() -> dict[str, OagAirport]:
    return {
        "CGK": OagAirport(airport_code="CGK", city_code="JKT", country="ID", departure_flight_count=10),
        "HLP": OagAirport(airport_code="HLP", city_code="JKT", country="ID", departure_flight_count=3),
    }


class B01Runner:
    """scripts/build_locations.py の main() を、外部取得をモックにして実行する。"""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], oag: Path
    ) -> None:
        self._monkeypatch = monkeypatch
        self._tmp_path = tmp_path
        self._capsys = capsys
        self._oag = oag

    def output_dir(self, name: str) -> Path:
        """出力先。親ディレクトリ（一時ファイルを作る場所）は run ごとに別にする。"""
        return self._tmp_path / name / "locations"

    def run(
        self,
        name: str = "run",
        *,
        manual_rows: Iterable[tuple[str, ...]] = DSMB_MANUAL,
        world: ExternalWorld | None = None,
        oag_airports: dict[str, OagAirport] | None = None,
        existing: Path | None = None,
    ) -> B01Run:
        world = world or ExternalWorld()
        output = self.output_dir(name)
        if existing is not None:
            shutil.copytree(existing, output)
        manual = write_manual(self._tmp_path / f"{name}_manual.csv", manual_rows)

        world.install(self._monkeypatch)
        if oag_airports is not None:
            fixed = oag_airports
            self._monkeypatch.setattr(
                build_locations, "extract_oag_codes", lambda _uri, _region, **_kw: fixed
            )
        self._monkeypatch.setattr(
            sys,
            "argv",
            [
                "build_locations.py",
                "--oag-uri",
                str(self._oag),
                "--aws-region",
                "ap-northeast-1",
                "--manual",
                str(manual),
                "--output",
                str(output),
            ],
        )
        rc = 0
        exception: Exception | None = None
        try:
            rc = build_locations.main()
        except Exception as e:
            rc, exception = 1, e
        captured = self._capsys.readouterr()
        return B01Run(
            rc=rc, exception=exception, output=output, stdout=captured.out, stderr=captured.err, world=world
        )
