"""What read_page does with an address once the server has traced it: fetch it
through the egress proxy, and make its text plain.

The address itself was checked before it got here (server.py: it came back
from this person's own search).  What this file keeps is the rest of the
hygiene: https only, port 443 only, no credentials in the address, no cookies
and no Referer sent, every redirect hop checked again, a cap on bytes, and
only text, HTML and PDF read.  Whether an address is public is the proxy's
call (egress.py), since it is the one that resolves the name and connects.

Page text is a stranger's text.  It comes back cleaned: no markup, no control
or direction-override characters, and the markdown that would make the chat
fetch something (an image opener) or carry something (a link) broken up, so
text the model copies from a page can't draw a picture or make a live link.
"""

import asyncio
import html
import io
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

HTML_MAX = 3 * 1024 * 1024
PDF_MAX = 10 * 1024 * 1024
PDF_PAGES_MAX = 150
PDF_SECONDS = 20.0
REDIRECTS_MAX = 5
TIMEOUT = 15.0
PART_CHARS = 16000      # one read_page answer; under LibreChat's middle cut (server.py)
REDIRECT_CODES = (301, 302, 303, 307, 308)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‏‪-‮⁦-⁩]")
_SPACES = re.compile(r"[ \t\r\f\v\xa0]+")
_BLANKS = re.compile(r"\n{3,}")
_BARE = re.compile(r"^(-|#{1,6})$")
_ITEM_GAP = re.compile(r"\n\n+- ")


class PageError(Exception):
    """Words for the reader: why this page can't be read."""


def https(url):
    """The address as it will be fetched: http becomes https (the same page,
    never a different one), and anything else that isn't a plain public web
    address is refused before it reaches the proxy."""
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        raise PageError("That address isn't one this tool can read.") from None
    if p.scheme not in ("http", "https") or not p.hostname:
        raise PageError("Only web pages (https) can be read.")
    if p.username is not None or p.password is not None:
        raise PageError("An address with a name or password in it isn't read.")
    if port not in (None, 80, 443) or (p.scheme == "https" and port == 80):
        raise PageError("Only pages on the standard web port are read.")
    host = p.hostname.encode("idna").decode("ascii") if not p.hostname.isascii() else p.hostname
    return urlunsplit(("https", host, p.path or "/", p.query, ""))


class _Text(HTMLParser):
    """HTML to plain text: blocks become lines, list items get a dash,
    headings their #s, and nothing hidden or navigational is kept.  If the
    page marks its main content (main, article), that's the text."""

    SKIP = {"script", "style", "noscript", "template", "svg", "head", "nav", "footer",
            "aside", "form", "iframe", "object", "button", "select", "dialog"}
    BLOCK = {"p", "div", "section", "br", "tr", "table", "ul", "ol", "dl", "dt", "dd",
             "pre", "blockquote", "figure", "figcaption", "hr", "header", "main", "article",
             "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th"}
    VOID = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed",
            "source", "track", "wbr", "param"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.main = 0
        self.all, self.inmain = [], []
        self.title, self._in_title = [], False

    def _put(self, s):
        self.all.append(s)
        if self.main:
            self.inmain.append(s)

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.VOID:
            if tag in ("br", "hr") and not self.skip:
                self._put("\n")
            return
        if self.skip or tag in self.SKIP or any(k == "hidden" or (k == "aria-hidden" and v == "true")
                                                for k, v in attrs):
            self.skip += 1
            return
        if tag in ("main", "article"):
            self.main += 1
        if tag in self.BLOCK:
            self._put("\n")
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._put("#" * int(tag[1]) + " ")
        elif tag == "li":
            self._put("- ")
        elif tag in ("td", "th"):
            self._put(" | ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.VOID:
            return
        if self.skip:
            self.skip -= 1
            return
        if tag in self.BLOCK:
            self._put("\n")
        if tag in ("main", "article") and self.main:
            self.main -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title.append(data)
        elif not self.skip:
            self._put(data)


def clean(text):
    """Outside text, made plain and harmless to copy into an answer."""
    t = _CONTROL.sub("", html.unescape(text) if "&" in text else text)
    t = t.replace("![", "! [").replace("](", "] (")
    lines = [_SPACES.sub(" ", ln).strip() for ln in t.split("\n")]
    # A list item or a heading whose text sat in a nested block comes out as a
    # bare "-" or "#" with its words lines later; put them back together.
    out = []
    for ln in lines:
        if out and ln and _BARE.match(out[-1]):
            out[-1] = out[-1] + " " + ln
        elif ln or (out and out[-1]):
            out.append(ln)
    out = [ln for ln in out if not _BARE.match(ln)]
    t = "\n".join(out)
    # List items one to a line, not a blank line between each.
    t = _ITEM_GAP.sub("\n- ", t)
    return _BLANKS.sub("\n\n", t).strip()


def html_text(body):
    p = _Text()
    try:
        p.feed(body)
        p.close()
    except Exception:
        pass
    main = clean("".join(p.inmain))
    text = main if len(main) >= 500 else clean("".join(p.all))
    return clean(" ".join(p.title))[:300], text


def pdf_text(data):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages):
        if i >= PDF_PAGES_MAX:
            pages.append(f"[The rest of the PDF, after page {PDF_PAGES_MAX}, isn't read.]")
            break
        pages.append(page.extract_text() or "")
    title = ""
    try:
        title = str((reader.metadata or {}).get("/Title") or "")
    except Exception:
        pass
    return clean(title)[:300], clean("\n\n".join(pages))


def parts(text):
    """The text in pieces of at most PART_CHARS, cut at a paragraph or a line."""
    out = []
    while len(text) > PART_CHARS:
        cut = text.rfind("\n\n", 0, PART_CHARS)
        if cut < PART_CHARS // 2:
            cut = text.rfind("\n", 0, PART_CHARS)
        if cut < PART_CHARS // 2:
            cut = PART_CHARS
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    out.append(text)
    return out


async def fetch(client, url, user_agent):
    """GET a page through the client's proxy: (final address, kind, title, text).
    Raises PageError with words for the reader."""
    import httpx
    hdrs = {"User-Agent": user_agent, "Accept-Language": "en;q=0.9, *;q=0.5",
            "Accept": "text/html, application/xhtml+xml, text/plain;q=0.9, application/pdf;q=0.8"}
    for _hop in range(REDIRECTS_MAX + 1):
        url = https(url)
        client.cookies.clear()      # never send a cookie, even one set a hop ago
        try:
            async with client.stream("GET", url, headers=hdrs) as r:
                if r.status_code in REDIRECT_CODES:
                    loc = r.headers.get("location")
                    if not loc:
                        raise PageError("The page sent a redirect with nowhere to go.")
                    url = urljoin(url, loc)
                    continue
                if r.status_code != 200:
                    raise PageError(f"The site answered {r.status_code}, so there's no page to read.")
                kind = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                if kind in ("text/html", "application/xhtml+xml", "text/plain", ""):
                    cap, what = HTML_MAX, "html" if kind != "text/plain" else "text"
                elif kind == "application/pdf":
                    cap, what = PDF_MAX, "pdf"
                else:
                    raise PageError(f"That address is a {kind or 'file'}, not a page this tool reads "
                                    "(it reads web pages, plain text and PDFs).")
                body, cut = bytearray(), False
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > cap:
                        cut = True
                        del body[cap:]
                        break
                charset = r.charset_encoding or "utf-8"
        except PageError:
            raise
        except httpx.ProxyError as e:
            code = str(e)
            if "403" in code:
                raise PageError("That address is a private or local one, and this tool reads "
                                "only the public web.") from None
            raise PageError("The site couldn't be reached.") from None
        except httpx.TimeoutException:
            raise PageError(f"The site didn't answer within {int(TIMEOUT)} seconds.") from None
        except httpx.HTTPError:
            raise PageError("The site couldn't be reached, or broke off the answer.") from None
        if what == "pdf":
            if cut:
                raise PageError(f"The PDF is over {PDF_MAX // (1024 * 1024)} MB, too large to read here.")
            try:
                title, text = await asyncio.wait_for(asyncio.to_thread(pdf_text, bytes(body)), PDF_SECONDS)
            except asyncio.TimeoutError:
                raise PageError("The PDF took too long to read.") from None
            except Exception:
                raise PageError("The PDF couldn't be read.") from None
        else:
            raw = bytes(body).decode(charset, errors="replace")
            title, text = html_text(raw) if what == "html" else ("", clean(raw))
            if cut:
                text += f"\n\n[The page is over {HTML_MAX // (1024 * 1024)} MB; the rest isn't read.]"
        if not text:
            raise PageError("The page has no text to read: it may be built by script in a browser, "
                            "or be an image.")
        return url, what, title, text
    raise PageError(f"The page redirected more than {REDIRECTS_MAX} times.")
