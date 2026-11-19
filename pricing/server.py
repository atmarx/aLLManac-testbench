"""The testbench's pricing service: the price report's math as MCP tools.

Thin on purpose.  Every number comes from pricing.py, the one Python copy of
the report's math, and every word a reader sees in a tool's description comes
from there too (pricing.DESCRIPTIONS).  This file only wraps it: argument
checks, the size cap, errors in words, and the hosted page at /report/.

What it does not have, so nothing here needs guarding: no secrets, no gateway
key, no model calls, no identity headers, nothing written to disk.  A pasted
usage report is parsed in memory and dropped when the call returns.

The interface it expects from pricing.py:

    price_prompt(mode, input_tokens, output_tokens, cached_share) -> dict
    price_usage(report, months, cached_share, mode_overrides) -> dict
    price_agent_loop(pages, tokens_per_page, thinking_tokens,
                     answer_tokens, model) -> dict
    findings(topic) -> dict          # topic None: what topics there are
    report(sections) -> str          # markdown; sections None: all of them
    DESCRIPTIONS: dict[str, str]     # tool name -> its description

A ValueError raised there is a reader's mistake, and its message is shown to
them as it stands.  Anything else is masked (mask_error_details).
"""

import os
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

import pricing

HERE = Path(__file__).resolve().parent

# A pasted report bigger than this goes to the hosted page, which parses it in
# the browser.  Copying a 170 KB bill into a tool's arguments costs about 60k
# output tokens, so the page is the better route for big files anyway.
REPORT_MAX_BYTES = int(os.environ.get("PRICING_REPORT_MAX_BYTES", "200000"))

# The full page's public address, for the tools to link to.  Unset, they
# don't link: a path on a host the reader can't name helps no one.
REPORT_URL = os.environ.get("PRICING_REPORT_URL", "").strip()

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


def _call(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise ToolError(str(e)) from None


def _with_link(result):
    """Add the hosted page's address to a result, when there is one."""
    if REPORT_URL and isinstance(result, dict):
        return {**result, "full_report": REPORT_URL}
    if REPORT_URL and isinstance(result, str):
        return f"{result.rstrip()}\n\nThe full report, with a calculator: {REPORT_URL}\n"
    return result


@mcp.tool(description=_words("price_prompt"), annotations=READ_ONLY)
def price_prompt(mode: str, input_tokens: int, output_tokens: int,
                 cached_share: float = 0.0) -> dict:
    if input_tokens < 0 or output_tokens < 0:
        raise ToolError("Token counts can't be negative.")
    if not 0.0 <= cached_share <= 1.0:
        raise ToolError("cached_share is a fraction of the input, from 0 to 1.")
    return _call(pricing.price_prompt, mode, input_tokens, output_tokens, cached_share)


@mcp.tool(description=_words("price_usage"), annotations=READ_ONLY)
def price_usage(report: str, months: float = 1.0, cached_share: float = 0.0,
                mode_overrides: dict[str, str] | None = None) -> dict:
    size = len(report.encode("utf-8"))
    if size > REPORT_MAX_BYTES:
        where = f" at {REPORT_URL}" if REPORT_URL else ""
        raise ToolError(
            f"That report is {size // 1000} KB, over the {REPORT_MAX_BYTES // 1000} KB this tool "
            f"takes.  Open the full report{where} and paste it into its calculator, which reads "
            "it in your browser.")
    if months <= 0:
        raise ToolError("months has to be more than zero.")
    if not 0.0 <= cached_share <= 1.0:
        raise ToolError("cached_share is a fraction of the input, from 0 to 1.")
    return _with_link(_call(pricing.price_usage, report, months, cached_share,
                            mode_overrides or {}))


@mcp.tool(description=_words("price_agent_loop"), annotations=READ_ONLY)
def price_agent_loop(pages: int, tokens_per_page: int, thinking_tokens: int = 0,
                     answer_tokens: int = 0, model: str | None = None) -> dict:
    if min(pages, tokens_per_page, thinking_tokens, answer_tokens) < 0:
        raise ToolError("Pages and token counts can't be negative.")
    return _call(pricing.price_agent_loop, pages, tokens_per_page, thinking_tokens,
                 answer_tokens, model)


@mcp.tool(description=_words("findings"), annotations=READ_ONLY)
def findings(topic: str | None = None) -> dict:
    return _call(pricing.findings, topic)


@mcp.tool(description=_words("report"), annotations=READ_ONLY)
def report(sections: list[str] | None = None) -> str:
    return _with_link(_call(pricing.report, sections))


@mcp.custom_route("/report/", methods=["GET"])
@mcp.custom_route("/report", methods=["GET"])
async def report_page(request: Request) -> Response:
    try:
        body = REPORT_PAGE.read_bytes()
    except OSError:
        return Response("The report page hasn't been built.\n", status_code=404,
                        media_type="text/plain")
    return Response(body, media_type="text/html; charset=utf-8", headers=PAGE_HEADERS)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "report_page": REPORT_PAGE.is_file()})


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8080)
