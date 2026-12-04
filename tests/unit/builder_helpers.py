"""locations-builder の仕様書 2 のヘルパー（データクラスと HTTP のスタブ）。"""

from collections.abc import Callable
from typing import Any

import httpx
from locations_builder import http as http_module
from locations_builder.merge import ManualAlias
from locations_builder.oag_codes import OagAirport
from locations_builder.ourairports import OurAirport
from locations_builder.wikidata import WikidataAirport


def oag(code: str, city: str, country: str, count: int) -> OagAirport:
    return OagAirport(airport_code=code, city_code=city, country=country, departure_flight_count=count)


def oa(
    iata: str, name: str, municipality: str, country: str = "XX", type: str = "large_airport"
) -> OurAirport:
    return OurAirport(iata, name, municipality, country, type)


def wd(
    iata: str,
    qid: str = "Q1",
    label_ja: str | None = None,
    label_en: str | None = None,
    city_ja: str | None = None,
    city_en: str | None = None,
    dissolved: bool = False,
    alt_ja: tuple[str, ...] = (),
    alt_en: tuple[str, ...] = (),
) -> WikidataAirport:
    return WikidataAirport(
        qid=qid,
        iata=iata,
        label_ja=label_ja,
        label_en=label_en,
        city_ja=city_ja,
        city_en=city_en,
        dissolved=dissolved,
        alt_ja=alt_ja,
        alt_en=alt_en,
    )


def man(kind: str, code: str, alias: str, lang: str = "en", primary: bool = False) -> ManualAlias:
    return ManualAlias(kind, code, alias, lang, primary)


def fake_response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, headers=headers, request=httpx.Request("GET", "https://example.test"))


def make_fake_new_client(handler: Callable[[httpx.Request], httpx.Response], timeouts: list[float]):
    """new_client の代わりに使う関数。実際の設定（User-Agent 等）で MockTransport のクライアントを作る。"""
    real_new_client = http_module.new_client

    def fake_new_client(timeout_seconds: float) -> httpx.Client:
        timeouts.append(timeout_seconds)
        real = real_new_client(timeout_seconds)
        client = httpx.Client(
            transport=httpx.MockTransport(handler),
            timeout=real.timeout,
            headers=real.headers,
            follow_redirects=real.follow_redirects,
        )
        real.close()
        return client

    return fake_new_client


def aliases_of(data: Any, kind: str, code: str) -> dict[str, str]:
    """(kind, code) の別名を {alias_norm: source} で返す。"""
    return {r["alias_norm"]: r["source"] for r in data.aliases if r["kind"] == kind and r["code"] == code}
