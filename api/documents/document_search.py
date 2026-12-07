"""Token, chunk, and ranking rules for sections of approved official reading pages."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit


SdkVersion = tuple[int, int, int]
_HEADING_SEPARATOR = " > "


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
