"""The testbench's pricing service: the price report's math as MCP tools.

Thin on purpose.  Every number comes from pricing.py, the one Python copy of
the report's math, and every word a reader sees in a tool's description comes
from there too (pricing.DESCRIPTIONS).  This file only wraps it: argument
checks, the size cap, errors in words, and the hosted page at /report/.

What it does not have, so nothing here needs guarding: no secrets, no gateway
key, no model calls, no identity headers, nothing written to disk.  A pasted
usage report is parsed in memory and dropped when the call returns.

What it uses from pricing.py: price_prompt, price_usage, price_agent_loop,
price_search, findings, report (given price_usage's and price_agent_loop's results for its
usage and agent_loop sections), and DESCRIPTIONS, one per tool.  A tool's
defaults are pricing's own: an argument the model leaves out is passed as
None or not at all, never as a second opinion.

A ValueError raised there is a reader's mistake, and its message is shown to
them as it stands.  Anything else is masked (mask_error_details).
"""

import os
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

import notice
import pricing

HERE = Path(__file__).resolve().parent

# A pasted report bigger than this goes to the hosted page, which parses it in
# the browser.  Copying a 170 KB bill into a tool's arguments costs about 60k
# output tokens, so the page is the better route for big files anyway.
REPORT_MAX_BYTES = int(os.environ.get("PRICING_REPORT_MAX_BYTES", "200000"))

# The full page's public address, for the tools to link to, and only while
# the box publishes the page: PRICING_REPORT_PUBLIC=on is the same switch the
# edge reads before it routes /report/.  Off or unset, they don't link: a link
# to a 404, or to a host the reader can't name, helps no one.
REPORT_PUBLIC = os.environ.get("PRICING_REPORT_PUBLIC", "off").strip().lower() == "on"
REPORT_URL = os.environ.get("PRICING_REPORT_URL", "").strip() if REPORT_PUBLIC else ""

# The page served at /report/, written by pricing's build step.
REPORT_PAGE = Path(os.environ.get("PRICING_REPORT_PAGE", HERE / "report.html"))

# The page parses a pasted bill in the browser.  connect-src 'none' is what
# makes "it never leaves your browser" true rather than promised: the page
# can't send anything anywhere, even if a later edit tries to.
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data:; font-src data:; connect-src 'none'; form-action 'none'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False,
             "idempotentHint": True, "openWorldHint": False}

mcp = FastMCP("testbench-pricing", mask_error_details=True)


def _words(name: str) -> str:
    """A tool's description, from pricing.py, where the reader-facing words live."""
    text = (getattr(pricing, "DESCRIPTIONS", None) or {}).get(name, "").strip()
    if not text:
        raise RuntimeError(f"pricing.DESCRIPTIONS has no description for {name}")
    return text


def _call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except ValueError as e:
        raise ToolError(str(e)) from None


def _with_link(result):
    """Add the hosted page's address to a result, when there is one."""
    if REPORT_URL and isinstance(result, dict):
        return {**result, "full_report": REPORT_URL}
    if REPORT_URL and isinstance(result, str):
        return f"{result.rstrip()}\n\nThe full report, with a calculator: {REPORT_URL}\n"
    return result


def _share(cached_share):
    if cached_share is not None and not 0.0 <= cached_share <= 1.0:
        raise ToolError("cached_share is a fraction of the input, from 0 to 1.")


def _counts(*values):
    if any(v is not None and v < 0 for v in values):
        raise ToolError("Pages and token counts can't be negative.")


def _usage(report, months, cached_share, mode_overrides):
    size = len(report.encode("utf-8"))
    if size > REPORT_MAX_BYTES:
        where = f" at {REPORT_URL}" if REPORT_URL else ""
        raise ToolError(
            f"That report is {size // 1000} KB, over the {REPORT_MAX_BYTES // 1000} KB this tool "
            f"takes.  Open the full report{where} and paste it into its calculator, which reads "
            "it in your browser.")
    if months is not None and months <= 0:
        raise ToolError("months has to be more than zero.")
    _share(cached_share)
    kw = {"months": months, "mode_overrides": mode_overrides or None}
    if cached_share is not None:
        kw["cached_share"] = cached_share
    return _call(pricing.price_usage, report, **kw)


def _loop(pages, tokens_per_page, thinking_tokens, answer_tokens, model):
    _counts(pages, tokens_per_page, thinking_tokens, answer_tokens)
    # Only what the model gave: a size it left out takes pricing's own default.
    given = {"thinking_tokens": thinking_tokens, "answer_tokens": answer_tokens, "model": model}
    kw = {k: v for k, v in given.items() if v is not None and v != ""}
    return _call(pricing.price_agent_loop, pages, tokens_per_page, **kw)


@mcp.tool(description=_words("price_prompt"), annotations=READ_ONLY)
def price_prompt(mode: str, input_tokens: int | None = None, output_tokens: int | None = None,
                 cached_share: float = 0.0) -> dict:
    _counts(input_tokens, output_tokens)
    _share(cached_share)
    return _call(pricing.price_prompt, mode, input_tokens, output_tokens, cached_share)


@mcp.tool(description=_words("price_usage"), annotations=READ_ONLY)
def price_usage(report: str, months: float | None = None, cached_share: float | None = None,
                mode_overrides: dict[str, str] | None = None) -> dict:
    return _with_link(_usage(report, months, cached_share, mode_overrides))


@mcp.tool(description=_words("price_agent_loop"), annotations=READ_ONLY)
def price_agent_loop(pages: int, tokens_per_page: int, thinking_tokens: int | None = None,
                     answer_tokens: int | None = None, model: str | None = None) -> dict:
    return _loop(pages, tokens_per_page, thinking_tokens, answer_tokens, model)


@mcp.tool(description=_words("price_search"), annotations=READ_ONLY)
def price_search(people: int = 100, chats_per_person_month: float = 20, search_share: float = 0.25,
                 followups: float = 1.0, level: str | None = None, instead: str | None = None,
                 model: str | None = None) -> dict:
    given = {"level": level, "instead": instead, "model": model}
    kw = {k: v for k, v in given.items() if v is not None and v != ""}
    return _call(pricing.price_search, people, chats_per_person_month, search_share, followups, **kw)


@mcp.tool(description=_words("findings"), annotations=READ_ONLY)
def findings(topic: str | None = None) -> dict:
    return _call(pricing.findings, topic)


@mcp.tool(description=_words("report"), annotations=READ_ONLY)
def report(sections: list[str] | None = None, usage_report: str | None = None,
           months: float | None = None, cached_share: float | None = None,
           mode_overrides: dict[str, str] | None = None, loop_pages: int | None = None,
           loop_tokens_per_page: int | None = None, loop_thinking_tokens: int | None = None,
           loop_answer_tokens: int | None = None, loop_model: str | None = None) -> str:
    known = getattr(pricing, "SECTIONS", None)
    if known and sections:
        unknown = [s for s in sections if s not in known]
        if unknown:
            raise ToolError(f"There's no section called {', '.join(unknown)}.  "
                            f"The sections are {', '.join(known)}.")
    usage = _usage(usage_report, months, cached_share, mode_overrides) if usage_report else None
    loop = None
    if loop_pages is not None or loop_tokens_per_page is not None:
        if loop_pages is None or loop_tokens_per_page is None:
            raise ToolError("An agent loop needs both loop_pages and loop_tokens_per_page.")
        loop = _loop(loop_pages, loop_tokens_per_page, loop_thinking_tokens,
                     loop_answer_tokens, loop_model)
    return _with_link(_call(pricing.report, sections, usage, loop))


@mcp.custom_route("/report/", methods=["GET"])
@mcp.custom_route("/report", methods=["GET"])
async def report_page(request: Request) -> Response:
    try:
        body = REPORT_PAGE.read_bytes()
    except OSError:
        return Response("The report page hasn't been built.\n", status_code=404,
                        media_type="text/plain")
    return Response(body, media_type="text/html; charset=utf-8", headers=PAGE_HEADERS)


# The testbench's privacy notice, which the chat's privacy link opens: the text
# between NOTICE.md's two rules, institution filled in (notice.py).  Built once
# at start, so a notice that won't build stops the service rather than serving
# a wrong page.  No script runs on it at all.
NOTICE_FILE = Path(os.environ.get("PRICING_NOTICE", HERE / "NOTICE.md"))
NOTICE_HEADERS = {**PAGE_HEADERS, "Content-Security-Policy": (
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")}
NOTICE_PAGE = (notice.page(NOTICE_FILE.read_text(encoding="utf-8"),
                           os.environ.get("PRICING_INSTITUTION_NAME", "").strip() or "the institution")
               if NOTICE_FILE.is_file() else None)


@mcp.custom_route("/privacy/", methods=["GET"])
@mcp.custom_route("/privacy", methods=["GET"])
async def privacy_page(request: Request) -> Response:
    if NOTICE_PAGE is None:
        return Response("The privacy notice isn't in this build.\n", status_code=404, media_type="text/plain")
    return Response(NOTICE_PAGE, media_type="text/html; charset=utf-8", headers=NOTICE_HEADERS)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "report_page": REPORT_PAGE.is_file(),
                         "privacy_page": NOTICE_PAGE is not None})


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8080)
