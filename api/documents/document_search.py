"""Full-text retrieval over sections of approved official reading pages."""

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit


SdkVersion = tuple[int, int, int]
_HEADING_SEPARATOR = " > "
_SECTION_ELIGIBLE = """
    NOT EXISTS (
        SELECT 1 FROM json_each(?) AS rule
        WHERE json_extract(rule.value, '$.url') = document_passages.url
          AND instr(' > ' || section || ' > ', json_extract(rule.value, '$.section')) > 0
    )
"""


@dataclass(frozen=True)
class SectionVersion:
    url: str
    heading: str
    minimum: SdkVersion

    def covers(self, url: str, section: str) -> bool:
        return self.url == url and self.heading in section.split(_HEADING_SEPARATOR)


def web_corpus() -> tuple[tuple[str, ...], tuple[SectionVersion, ...]]:
    with Path(__file__).with_name("trtc_web_sources.json").open(encoding="utf-8") as source:
        manifest = json.load(source)
    urls = tuple(manifest["pages"])
    for url in urls:
        if not re.fullmatch(r"https://(?:trtc\.io/(?:zh/)?document|cloud\.tencent\.com/document/product/647)/[0-9]+", url):
            raise ValueError(f"Expected an official TRTC reading page: {url}")
    versions = []
    for item in manifest["section_versions"]:
        match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)", item["minimum"])
        if item["url"] not in urls or not item["heading"] or match is None:
            raise ValueError("Section versions must name an approved page, heading and three-part SDK version.")
        major, minor, patch = map(int, match.groups())
        versions.append(SectionVersion(item["url"], item["heading"], (major, minor, patch)))
    return urls, tuple(versions)


def _excluded_sections(version: SdkVersion | None, rules: Sequence[SectionVersion]) -> str:
    return json.dumps([
        {"url": rule.url, "section": f"{_HEADING_SEPARATOR}{rule.heading}{_HEADING_SEPARATOR}"}
        for rule in rules if version is None or version < rule.minimum
    ], ensure_ascii=False)


def verified_at(
    connection: sqlite3.Connection, url: str, quote: str, version: SdkVersion | None, rules: Sequence[SectionVersion],
) -> str | None:
    return connection.execute(f"""
        SELECT MAX(checked_at) FROM document_passages
        WHERE url = ? AND instr(quote, ?) > 0 AND {_SECTION_ELIGIBLE}
    """, (url, quote, _excluded_sections(version, rules))).fetchone()[0]

_TERMS = re.compile(r"[\u3400-\u9fff]+|-[0-9]+|[a-z0-9_]+", re.IGNORECASE | re.ASCII)
_IDENTIFIER = re.compile(r"\b(?:[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+|[a-zA-Z]+[a-z][A-Z][a-zA-Z0-9]*)\b", re.ASCII)
_COMMON = frozenset("a an and are can do for how i in is it my of on or the to use what with you".split())
_CHUNK_SIZE = 1400


def document_terms(text: str) -> list[str]:
    words = []
    for token in _TERMS.findall(text.casefold()):
        if token[0] >= "\u3400":
            words.extend(token[i:i + 2] for i in range(max(1, len(token) - 1)))
        elif token.startswith("-"):
            words.append("negative" + token[1:])
        elif len(token) > 1 and token not in _COMMON:
            words.append(token)
    return words


def heading_terms(section: str) -> list[str]:
    return document_terms(section.rsplit(_HEADING_SEPARATOR, 1)[-1])


def query_terms(text: str) -> list[str]:
    return list(dict.fromkeys(document_terms(text)))[:48]


@dataclass(frozen=True)
class SearchExcerpt:
    url: str
    text: str
    section: str


def create_index(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS document_passages (
            id INTEGER PRIMARY KEY, url TEXT NOT NULL, quote TEXT NOT NULL,
            checked_at TEXT NOT NULL, language TEXT NOT NULL, section TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS document_page_url ON document_passages(url)")
    connection.execute("CREATE VIRTUAL TABLE IF NOT EXISTS document_terms USING fts5(headings, terms)")


def replace_page(
    connection: sqlite3.Connection, url: str, sections: Sequence[tuple[str, list[str]]], checked_at: str,
) -> None:
    connection.execute("DELETE FROM document_terms WHERE rowid IN (SELECT id FROM document_passages WHERE url = ?)", (url,))
    connection.execute("DELETE FROM document_passages WHERE url = ?", (url,))
    language = document_language(url)
    for heading, quote in chunk_sections(sections):
        row = connection.execute(
            "INSERT INTO document_passages (url, quote, checked_at, language, section) VALUES (?, ?, ?, ?, ?)",
            (url, quote, checked_at, language, heading),
        )
        connection.execute("INSERT INTO document_terms (rowid, headings, terms) VALUES (?, ?, ?)", (
            row.lastrowid, " ".join(heading_terms(heading)), " ".join(document_terms(quote)),
        ))


def document_language(url: str) -> str:
    return "zh" if "/zh/" in url or urlsplit(url).hostname == "cloud.tencent.com" else "en"


def chunk_sections(sections: Sequence[tuple[str, list[str]]]) -> list[tuple[str, str]]:
    rows = []
    for heading, lines in sections:
        current = []
        size = 0
        for line in lines:
            if current and size + len(line) + 1 > _CHUNK_SIZE:
                rows.append((heading, "\n".join(current)))
                current = current[-1:] if len(current[-1]) < _CHUNK_SIZE // 4 else []
                size = sum(len(item) + 1 for item in current)
            current.append(line)
            size += len(line) + 1
        if current:
            rows.append((heading, "\n".join(current)))
    return [(heading, quote) for heading, quote in rows if len(quote) <= _CHUNK_SIZE * 2]


def search_with_candidates(
    connection: sqlite3.Connection, latest: str, previous: str, language: str, *,
    sources: Sequence[str], version: SdkVersion | None = None, section_versions: Sequence[SectionVersion] = (),
    limit: int = 12, candidate_limit: int | None = None,
) -> tuple[list[SearchExcerpt], list[SearchExcerpt]]:
    terms = query_terms(latest)
    if not terms or not sources:
        return [], []
    cap = limit * 8 if candidate_limit is None else candidate_limit
    expression = " OR ".join(f'"{term}"' for term in terms)
    placeholders = ", ".join("?" for _ in sources)
    rows = connection.execute(f"""
        SELECT url, quote, section, language, -bm25(document_terms, 2, 1)
        FROM document_terms JOIN document_passages ON document_passages.id = document_terms.rowid
        WHERE document_terms MATCH ? AND url IN ({placeholders}) AND {_SECTION_ELIGIBLE}
        ORDER BY 5 DESC, url, id LIMIT ?
    """, (expression, *sources, _excluded_sections(version, section_versions), cap)).fetchall()
    candidates = [SearchExcerpt(url, quote, section) for url, quote, section, _, _ in rows]
    return candidates, rank_excerpts(rows, latest, previous, language, limit)


def search(
    connection: sqlite3.Connection, latest: str, previous: str, language: str, *,
    sources: Sequence[str], version: SdkVersion | None = None, section_versions: Sequence[SectionVersion] = (),
    limit: int = 12, candidate_limit: int | None = None,
) -> list[SearchExcerpt]:
    return search_with_candidates(
        connection, latest, previous, language, sources=sources, version=version,
        section_versions=section_versions, limit=limit, candidate_limit=candidate_limit,
    )[1]


def diagnose_miss(
    connection: sqlite3.Connection, urls: Sequence[str], quote: str, version: SdkVersion | None,
    rules: Sequence[SectionVersion], sources: Sequence[str], candidates: Sequence[SearchExcerpt],
) -> str:
    allowed = tuple(urls) if urls else tuple(sources)
    if any(item.url in allowed and quote in item.text for item in candidates):
        return "outside top 12"
    if any(verified_at(connection, url, quote, version, rules) for url in allowed):
        return "outside candidate cap"
    if any(verified_at(connection, url, quote, None, ()) for url in allowed):
        return "excluded by SDK version"
    if any(connection.execute("SELECT 1 FROM document_passages WHERE url = ?", (url,)).fetchone() for url in allowed):
        return "source indexed, expected text absent"
    return "source not indexed"


def rank_excerpts(
    rows: list[tuple[str, str, str, str, float]], latest: str, previous: str, language: str, limit: int,
) -> list[SearchExcerpt]:
    context = set(list(dict.fromkeys(document_terms(previous)))[:24])
    identifiers = {term.casefold() for term in _IDENTIFIER.findall(latest)}

    def ranking(row: tuple[str, str, str, str, float]) -> float:
        words = document_terms(f"{row[2]} {row[1]}")
        return row[4] * (1.2 if row[3] == language else 1) * (
            1 + min(0.2, len(context.intersection(words)) * 0.02)
        )

    rows.sort(key=ranking, reverse=True)
    if not rows:
        return []
    # Let several strong matches identify the page to expand. A mention of the
    # demo can rank its landing guide first even when the question spans auth sections.
    selected = rows[:limit - limit // 2]
    leading = rows[:8]
    anchored = [row for row in leading if identifiers.intersection(document_terms(f"{row[2]} {row[1]}"))]
    page, _ = Counter(row[0] for row in anchored or leading).most_common(1)[0]
    headings = {row[2] for row in selected if row[0] == page}
    for row in rows[len(selected):]:
        if len(selected) == limit:
            break
        if row[0] == page and row[2] not in headings:
            selected.append(row)
            headings.add(row[2])
    selected.extend(islice((row for row in rows if row not in selected), limit - len(selected)))
    return [SearchExcerpt(url, quote, section) for url, quote, section, _, _ in selected]
