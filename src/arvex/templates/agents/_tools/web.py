"""Fetch the one public page the user approved."""

from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class PageText(HTMLParser):
    HIDDEN = {"script", "style", "noscript", "svg", "template"}
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "pre", "section", "article"}

    def __init__(self):
        super().__init__()
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        self.hidden += tag in self.HIDDEN
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        self.hidden -= tag in self.HIDDEN and self.hidden > 0

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch_url(*, workspace, url):
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        raise ValueError("Use an http or https address.")
    try:
        with build_opener(NoRedirect).open(Request(url, headers={"User-Agent": "arvex"}), timeout=20) as response:
            kind = response.headers.get_content_type()
            raw = response.read(2_000_000)
            charset = response.headers.get_content_charset() or "utf-8"
    except HTTPError as error:
        location = error.headers.get("Location")
        error.close()
        raise ValueError(f"The page redirects to {location}" if location else f"The page returned HTTP {error.code}.") from None
    except (URLError, OSError) as error:
        raise ValueError(f"Could not fetch the page: {getattr(error, 'reason', error)}") from None
    if not (kind.startswith("text/") or kind in ("application/json", "application/xml")):
        raise ValueError(f"That address returned {kind}, not text.")
    try:
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    if kind == "text/html":
        parser = PageText()
        parser.feed(text)
        text = "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())
    return {"url": url, "text": text[:16_000], "truncated": len(text) > 16_000}
