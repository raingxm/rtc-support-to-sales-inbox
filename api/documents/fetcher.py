"""HTTP fetching and HTML body extraction for official TRTC reading pages."""

import gzip
from dataclasses import dataclass
from http.client import HTTPException
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


_MAX_PAGE_BYTES = 2_000_000
_BLOCKS = {"div", "p", "li", "ol", "ul", "br", "pre", "table", "section", "h2", "h3", "h4"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


@dataclass(frozen=True)
class ReadingPage:
    status: int
    html: str = ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_text(url: str, accept: str, media_types: set[str]) -> tuple[int, bytes]:
    request = Request(url, headers={"Accept": accept, "User-Agent": "RTC-Pilot-Docs/1.0"})
    with build_opener(_NoRedirect()).open(request, timeout=8) as response:
        if response.headers.get_content_type() not in media_types:
            raise ValueError("Unexpected document content type.")
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=response) as compressed:
                body = compressed.read(_MAX_PAGE_BYTES + 1)
        elif encoding == "identity":
            body = response.read(_MAX_PAGE_BYTES + 1)
        else:
            raise ValueError("Unexpected document content encoding.")
        if len(body) > _MAX_PAGE_BYTES:
            raise ValueError("Document exceeds the download size limit.")
        return response.status, body


def fetch_markdown_text(url: str) -> str:
    status, body = _fetch_text(url, "text/markdown, text/plain", {"text/markdown", "text/plain"})
    if status != 200:
        raise ValueError(f"Unexpected HTTP {status}.")
    return body.decode("utf-8")


def fetch_reading_page(url: str) -> ReadingPage:
    try:
        status, body = _fetch_text(url, "text/html", {"text/html"})
        return ReadingPage(status, body.decode("utf-8", errors="replace"))
    except ValueError:
        return ReadingPage(502)
    except HTTPError as error:
        with error:
            return ReadingPage(error.code)
    except (URLError, OSError, EOFError, HTTPException):
        return ReadingPage(503)


class ReadingText(HTMLParser):
    """Read the rendered document body, excluding navigation and embedded data."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.root: str | None = None
        self.depth = 0
        self.hidden: str | None = None

    def handle_starttag(self, tag, attrs):
        if self.root is None:
            if tag == "article" or dict(attrs).get("data-slate-editor") == "true":
                self.root = tag
                self.depth = 1
            return
        if tag == self.root:
            self.depth += 1
        if tag in {"script", "style"}:
            self.hidden = tag
        if not self.hidden:
            if tag in _HEADINGS:
                self.parts.append(f"\n\x00{tag[1]}:")
            else:
                self._boundary(tag)

    def handle_endtag(self, tag):
        if self.root is None:
            return
        if tag == self.hidden:
            self.hidden = None
        if not self.hidden:
            self._boundary(tag)
        if tag == self.root:
            self.depth -= 1
            if not self.depth:
                self.root = None

    def handle_data(self, data):
        if self.root and not self.hidden:
            self.parts.append(data.replace("\ufeff", ""))

    def _boundary(self, tag: str) -> None:
        if tag in _BLOCKS or tag in _HEADINGS or tag in {"tr", "td", "th"}:
            self.parts.append("\n")

    def lines(self) -> list[str]:
        return [line[3:] if line.startswith("\x00") else line
                for text in "".join(self.parts).splitlines() if (line := text.strip())]

    def sections(self) -> list[tuple[str, list[str]]]:
        sections: list[tuple[str, list[str]]] = [("", [])]
        headings: list[tuple[int, str]] = []
        for text in "".join(self.parts).splitlines():
            line = text.strip()
            if line.startswith("\x00"):
                level = int(line[1])
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, line[3:]))
                sections.append((" > ".join(heading for _, heading in headings), []))
            elif line:
                sections[-1][1].append(line)
        return sections
