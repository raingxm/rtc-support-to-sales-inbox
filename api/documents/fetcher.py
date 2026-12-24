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


def fetch_reading_page(url: str) -> ReadingPage:
    request = Request(url, headers={"Accept": "text/html", "User-Agent": "RTC-Pilot-Docs/1.0"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=8) as response:
            encoding = response.headers.get("Content-Encoding", "identity").lower()
            if encoding == "gzip":
                with gzip.GzipFile(fileobj=response) as compressed:
                    body = compressed.read(_MAX_PAGE_BYTES + 1)
            elif encoding == "identity":
                body = response.read(_MAX_PAGE_BYTES + 1)
            else:
                return ReadingPage(502)
            if len(body) > _MAX_PAGE_BYTES or response.headers.get_content_type() != "text/html":
                return ReadingPage(502)
            return ReadingPage(response.status, body.decode("utf-8", errors="replace"))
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
