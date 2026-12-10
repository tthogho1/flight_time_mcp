"""Wikidata airport names and served-city names (CC0, detailed design 6-6)."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from locations_builder.http import new_client, with_retry

SPARQL_URL = "https://query.wikidata.org/sparql"
BATCH_SIZE = 500

# P238 = IATA airport code, P931 = place served, P576 = dissolved date
_QUERY_TEMPLATE = """
SELECT ?item ?iata (SAMPLE(?lja) AS ?labelJa) (SAMPLE(?len) AS ?labelEn)
       (SAMPLE(?cja) AS ?cityJa) (SAMPLE(?cen) AS ?cityEn) (SAMPLE(?d) AS ?dissolved)
       (GROUP_CONCAT(DISTINCT ?aja; separator="|") AS ?altJa)
       (GROUP_CONCAT(DISTINCT ?aen; separator="|") AS ?altEn)
WHERE {
  VALUES ?iata { %s }
  ?item wdt:P238 ?iata .
  OPTIONAL { ?item rdfs:label ?lja FILTER(LANG(?lja) = "ja") }
  OPTIONAL { ?item rdfs:label ?len FILTER(LANG(?len) = "en") }
  OPTIONAL { ?item skos:altLabel ?aja FILTER(LANG(?aja) = "ja") }
  OPTIONAL { ?item skos:altLabel ?aen FILTER(LANG(?aen) = "en") }
  OPTIONAL { ?item wdt:P931 ?city .
             OPTIONAL { ?city rdfs:label ?cja FILTER(LANG(?cja) = "ja") }
             OPTIONAL { ?city rdfs:label ?cen FILTER(LANG(?cen) = "en") } }
  OPTIONAL { ?item wdt:P576 ?d }
}
GROUP BY ?item ?iata
"""


@dataclass(frozen=True)
class WikidataAirport:
    qid: str
    iata: str
    label_ja: str | None
    label_en: str | None
    city_ja: str | None
    city_en: str | None
    dissolved: bool
    alt_ja: tuple[str, ...] = field(default_factory=tuple)
    alt_en: tuple[str, ...] = field(default_factory=tuple)

    @property
    def qid_number(self) -> int:
        return int(self.qid.lstrip("Q"))


def fetch_wikidata(iata_codes: Iterable[str]) -> dict[str, WikidataAirport]:
    """IATA code -> Wikidata airport. Queries OAG airport codes in batches of 500."""
    codes = sorted({c for c in iata_codes if c.isalnum() and len(c) == 3})
    items: list[WikidataAirport] = []
    with new_client(timeout_seconds=120) as client:
        for start in range(0, len(codes), BATCH_SIZE):
            batch = codes[start : start + BATCH_SIZE]
            values = " ".join(f'"{c}"' for c in batch)  # c is always 3 alphanumeric characters
            query = _QUERY_TEMPLATE % values
            response = with_retry(
                lambda q=query: client.post(
                    SPARQL_URL, data={"query": q}, headers={"Accept": "application/sparql-results+json"}
                ),
                f"Wikidata batch {start // BATCH_SIZE + 1}",
            )
            items.extend(parse_bindings(response.json()["results"]["bindings"]))
            print(f"  Wikidata: {min(start + BATCH_SIZE, len(codes))}/{len(codes)} codes")
    return choose_items(items)


def parse_bindings(bindings: list[dict]) -> list[WikidataAirport]:
    def value(b: dict, key: str) -> str | None:
        v = b.get(key, {}).get("value")
        return v or None

    def split(v: str | None) -> tuple[str, ...]:
        return tuple(x for x in (v or "").split("|") if x)

    return [
        WikidataAirport(
            qid=b["item"]["value"].rsplit("/", 1)[1],
            iata=b["iata"]["value"],
            label_ja=value(b, "labelJa"),
            label_en=value(b, "labelEn"),
            city_ja=value(b, "cityJa"),
            city_en=value(b, "cityEn"),
            dissolved=value(b, "dissolved") is not None,
            alt_ja=split(value(b, "altJa")),
            alt_en=split(value(b, "altEn")),
        )
        for b in bindings
    ]


def choose_items(items: list[WikidataAirport]) -> dict[str, WikidataAirport]:
    """If several items share an IATA code, prefer one not dissolved, then the lowest QID."""
    best: dict[str, WikidataAirport] = {}
    for item in items:
        current = best.get(item.iata)
        if current is None or (item.dissolved, item.qid_number) < (current.dissolved, current.qid_number):
            best[item.iata] = item
    return best
