"""Discover official TRTC Markdown pages from the product and SDK indexes."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from urllib.parse import urljoin


ORIGIN = "https://trtc.io"
DEFAULT_LANGUAGES = ("zh", "en")
PLATFORMS = ("general", "web", "ios", "android", "flutter")
LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*")
_ATX = re.compile(r" {0,3}(#{1,6})[ \t]+(.+)")
_INDEX_LINK = re.compile(r"^\s*[-*]\s+\[([^\]]+)\]\(([^)\s]+)\)")
_DOC_TYPES = {
    "general": 0,
    "guide": 1,
    "api": 2,
    "faq": 3,
    "pricing": 4,
}
_GUIDE_SECTIONS = {"get started", "basic features", "advanced features", "build with ai"}


@dataclass(frozen=True)
class MarkdownSource:
    url: str
    title: str
    language: str
    platforms: tuple[str, ...]
    doc_type: str

    @property
    def markdown_url(self) -> str:
        return f"{self.url}.md"


def index_url(language: str, platform: str) -> str:
    if not LANGUAGE_CODE.fullmatch(language) or platform not in PLATFORMS:
        raise ValueError(f"Invalid TRTC index scope: {language}/{platform}")
    prefix = "" if language == "en" else f"/{language}"
    suffix = "" if platform == "general" else f"/{platform}"
    return f"{ORIGIN}{prefix}/llms/rtc-engine{suffix}.txt"


def preferred_doc_type(*doc_types: str) -> str:
    return max(doc_types, key=_DOC_TYPES.__getitem__)


def _doc_type(heading: str) -> str:
    if heading in {"pricing", "pay-as-you-go", "billing"}:
        return "pricing"
    if re.search(r"\bfaqs?\b", heading):
        return "faq"
    if re.search(r"\bapis?\b", heading):
        return "api"
    if heading in _GUIDE_SECTIONS:
        return "guide"
    return "general"


def parse_index(index: str, language: str, platform: str) -> list[MarkdownSource]:
    base = index_url(language, platform)
    prefix = "" if language == "en" else f"/{language}"
    document = re.compile(rf"{re.escape(ORIGIN + prefix)}/document/[0-9]+\.md")
    headings: list[tuple[int, str]] = []
    pages = []
    for line in index.splitlines():
        if heading := _ATX.fullmatch(line):
            level = len(heading[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, heading[2].strip().lower()))
        if link := _INDEX_LINK.match(line):
            url = urljoin(base, link[2])
            if document.fullmatch(url):
                doc_type = preferred_doc_type("general", *(_doc_type(title) for _, title in headings))
                pages.append(MarkdownSource(url.removesuffix(".md"), link[1], language, (platform,), doc_type))
    return pages


_METADATA = re.compile(r"^> \*\*(Description|Keywords|Page Title|Source|URL)\*\*:[ \t]*(.*)$")
_AGENT_NOTE = re.compile(r"^[^\n]*\[llms\.txt\]\(https://trtc\.io/llms\.txt\)[^\n]*\r?\n", re.IGNORECASE)
_QUOTE_PREFIX = re.compile(r"(?:[ \t]*>[ \t]?)*")
_FENCE = re.compile(r"[ \t]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)?(`{3,}|~{3,})(.*)")
_HTML_TABLE = re.compile(r"^[ \t]*<table(?=[\s>])", re.IGNORECASE)
_TABLE_TAG = re.compile(r"<(/?)table(?=[\s>])[^>]*>", re.IGNORECASE)
_API_SECTION = re.compile(
    r"(?:^| > )(?:[0-9]+[.)、][ \t]*)?(?:API Description|接口描述|接口说明)(?:$| > )", re.IGNORECASE,
)
_TABLE_SEPARATOR = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*")
_CHUNK_SIZE = 1400
_OVERLAP = 180
_PROSE_BOUNDARY = re.compile(r"\s+|[。！？；.!?;](?=\s|[^\x00-\x7f])")


@dataclass(frozen=True)
class MarkdownPage:
    title: str
    description: str | None
    heading: str
    body: str


def _heading_text(value: str) -> str:
    return re.sub(r"[ \t]+#+[ \t]*$", "", value).strip()


def parse_markdown(raw: str) -> MarkdownPage:
    """Remove the publisher's prefatory metadata and retain the original body."""
    body = raw.lstrip("\ufeff \t\r\n")
    heading = ""
    first, _, rest = body.partition("\n")
    if match := re.fullmatch(r"#[ \t]+(.+)", first.rstrip("\r")):
        heading = _heading_text(match[1])
        body = rest.lstrip("\r\n")
    if match := _AGENT_NOTE.match(body):
        body = body[match.end():].lstrip("\r\n")

    metadata = {}
    while body:
        first, _, rest = body.partition("\n")
        match = _METADATA.fullmatch(first.rstrip("\r"))
        if not match:
            break
        metadata[match[1]] = match[2].strip()
        body = rest
    if metadata:
        body = re.sub(r"\A[ \t\r\n]*---[ \t]*\r?\n", "", body, count=1)
    return MarkdownPage(metadata.get("Page Title") or heading, metadata.get("Description"), heading, body)


@dataclass(frozen=True)
class _Block:
    start: int
    end: int
    atomic: bool = False
    heading: tuple[int, str] | None = None


def _quote_prefix(line: str) -> tuple[int, str]:
    prefix = _QUOTE_PREFIX.match(line)
    assert prefix is not None
    return prefix[0].count(">"), line[prefix.end():]


def _opening_fence(line: str) -> tuple[int, str] | None:
    depth, content = _quote_prefix(line)
    if match := _FENCE.fullmatch(content):
        marker, info = match.groups()
        if marker[0] == "~" or "`" not in info:
            return depth, marker
    return None


def _blocks(body: str) -> Iterator[_Block]:
    lines = list(re.finditer(r"[^\n]*\n|[^\n]+$", body))

    def line_at(index: int) -> str:
        return lines[index][0].rstrip("\r\n")

    def table_at(index: int) -> bool:
        return (
            index + 1 < len(lines)
            and "|" in line_at(index)
            and _TABLE_SEPARATOR.fullmatch(line_at(index + 1)) is not None
        )

    index = 0
    while index < len(lines):
        start = index
        line = line_at(index)
        index += 1
        if not line.strip():
            continue
        if heading := _ATX.fullmatch(line):
            yield _Block(lines[start].start(), lines[start].end(),
                         heading=(len(heading[1]), _heading_text(heading[2])))
        elif fence := _opening_fence(line):
            depth, marker = fence
            closing = re.compile(rf"[ \t]*{marker[0]}{{{len(marker)},}}[ \t]*")
            while index < len(lines):
                line_depth, content = _quote_prefix(line_at(index))
                if line_depth < depth:
                    break
                index += 1
                if line_depth == depth and closing.fullmatch(content):
                    break
            yield _Block(lines[start].start(), lines[index - 1].end(), atomic=True)
        elif _HTML_TABLE.match(line):
            depth = sum(-1 if tag[1] else 1 for tag in _TABLE_TAG.finditer(line))
            while depth > 0 and index < len(lines):
                depth += sum(-1 if tag[1] else 1 for tag in _TABLE_TAG.finditer(line_at(index)))
                index += 1
            yield _Block(lines[start].start(), lines[index - 1].end(), atomic=True)
        elif table_at(start):
            index += 1
            while index < len(lines):
                row = line_at(index)
                if "|" not in row or _ATX.fullmatch(row) or _opening_fence(row) or _HTML_TABLE.match(row):
                    break
                index += 1
            yield _Block(lines[start].start(), lines[index - 1].end(), atomic=True)
        else:
            while index < len(lines):
                line = line_at(index)
                if (
                    not line.strip() or _ATX.fullmatch(line) or _opening_fence(line)
                    or _HTML_TABLE.match(line) or table_at(index)
                ):
                    break
                index += 1
            yield _Block(lines[start].start(), lines[index - 1].end())


def _split_prose(prose: str) -> Iterator[str]:
    start = 0
    while len(prose) - start > _CHUNK_SIZE:
        target = start + _CHUNK_SIZE
        end = max((match.end() for match in _PROSE_BOUNDARY.finditer(prose, target - _OVERLAP, target)),
                  default=target)
        yield prose[start:end].strip()
        overlap = next(_PROSE_BOUNDARY.finditer(prose, end - _OVERLAP, end), None)
        start = overlap.end() if overlap else end - _OVERLAP
    if tail := prose[start:].strip():
        yield tail


def chunk_markdown(page: MarkdownPage) -> list[tuple[str, str]]:
    """Group adjacent blocks and keep even oversized fences and tables intact."""
    headings: list[tuple[int, str]] = [(1, page.heading)] if page.heading else []
    section = page.heading
    chunks: list[tuple[str, str]] = []
    pending: list[_Block] = []

    def flush() -> None:
        if pending:
            chunks.append((section, page.body[pending[0].start:pending[-1].end].rstrip("\r\n")))

    for block in _blocks(page.body):
        if block.heading:
            flush()
            pending.clear()
            level, heading = block.heading
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, heading))
            section = " > ".join(title for _, title in headings)
            continue

        if pending and block.end - pending[0].start > _CHUNK_SIZE:
            flush()
            last = pending[-1]
            overlap = not last.atomic and last.end - last.start <= _OVERLAP
            pending = [last] if overlap and block.end - last.start <= _CHUNK_SIZE else []
        if block.end - block.start > _CHUNK_SIZE:
            quote = page.body[block.start:block.end].rstrip("\r\n")
            chunks.extend((section, part) for part in ((quote,) if block.atomic else _split_prose(quote)))
        else:
            pending.append(block)

    flush()
    return chunks


def content_doc_type(chunks: Sequence[tuple[str, str]]) -> str:
    """Recognize API reference sections in the mixed product-level index."""
    return "api" if any(_API_SECTION.search(section) for section, _ in chunks) else "general"
