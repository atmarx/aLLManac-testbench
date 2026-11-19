"""The wrapper, against a stand-in pricing module.

What's tested here is server.py's own part: arguments refused in words, the
size cap, a ValueError shown as it stands and anything else masked, the link,
the hosted page and its headers.  The math is pricing.py's, and so are its
tests.  When the real pricing.py is beside this file, set PRICING_REAL=1 to
run these against it instead.
"""

import asyncio
import importlib
import json
import os
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

TOOLS = ["price_prompt", "price_usage", "price_agent_loop", "findings", "report"]


def stand_in():
    m = types.ModuleType("pricing")
    m.DESCRIPTIONS = {t: f"Words for {t}." for t in TOOLS}

    def price_prompt(mode, i, o, c):
        if mode not in ("instant", "mini", "thinking", "pro"):
            raise ValueError(f"There's no mode called {mode}.")
        return {"mode": mode, "api_usd": (i * (1 - c) * 2 + i * c * 0.1 + o * 10) / 1e6}

    def price_usage(report, months, c, overrides):
        if "boom" in report:
            raise RuntimeError("secret internals /etc/whatever")
        return {"people": report.count("\n"), "months": months, "overrides": overrides}

    m.price_prompt = price_prompt
    m.price_usage = price_usage
    m.price_agent_loop = lambda p, t, th, a, model: {"usd": p * t / 1e6, "model": model}
    m.findings = lambda topic: {"topics": ["date", "cache"]} if topic is None else {"topic": topic}
    m.report = lambda sections: "| a | b |\n|---|---|\n| 1 | 2 |\n"
    return m


@pytest.fixture
def server(monkeypatch, tmp_path):
    if not os.environ.get("PRICING_REAL"):
        monkeypatch.setitem(sys.modules, "pricing", stand_in())
    page = tmp_path / "report.html"
    page.write_text("<html><body>the page</body></html>")
    monkeypatch.setenv("PRICING_REPORT_PAGE", str(page))
    monkeypatch.setenv("PRICING_REPORT_URL", "https://testbench.example.edu/pricing/report/")
    monkeypatch.setenv("PRICING_REPORT_MAX_BYTES", "1000")
    sys.modules.pop("server", None)
    return importlib.import_module("server")


def call(server, name, **args):
    from fastmcp import Client

    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args, raise_on_error=False)
    return asyncio.run(go())


def text(result):
    return "".join(getattr(b, "text", "") for b in result.content)


def test_every_tool_is_listed_read_only_with_its_words(server):
    from fastmcp import Client

    async def go():
        async with Client(server.mcp) as c:
            return await c.list_tools()
    tools = {t.name: t for t in asyncio.run(go())}
    assert sorted(tools) == sorted(TOOLS)
    for name, t in tools.items():
        assert t.description == server.pricing.DESCRIPTIONS[name]
        assert t.annotations.readOnlyHint is True
        assert t.annotations.openWorldHint is False


def test_a_missing_description_stops_the_server(monkeypatch):
    m = stand_in()
    del m.DESCRIPTIONS["findings"]
    monkeypatch.setitem(sys.modules, "pricing", m)
    sys.modules.pop("server", None)
    with pytest.raises(RuntimeError, match="findings"):
        importlib.import_module("server")


def test_a_prompt_is_priced(server):
    r = call(server, "price_prompt", mode="thinking", input_tokens=1000, output_tokens=100)
    assert not r.is_error
    assert json.loads(text(r))["mode"] == "thinking"


@pytest.mark.parametrize("args, words", [
    ({"input_tokens": -1, "output_tokens": 1}, "negative"),
    ({"input_tokens": 1, "output_tokens": 1, "cached_share": 1.5}, "from 0 to 1"),
])
def test_bad_prompt_arguments_are_refused_in_words(server, args, words):
    r = call(server, "price_prompt", mode="pro", **args)
    assert r.is_error and words in text(r)


def test_a_value_error_reaches_the_reader_as_written(server):
    r = call(server, "price_prompt", mode="turbo", input_tokens=1, output_tokens=1)
    assert r.is_error and "There's no mode called turbo." in text(r)


def test_anything_else_is_masked(server):
    r = call(server, "price_usage", report="a\nboom\n")
    assert r.is_error
    assert "/etc/whatever" not in text(r) and "secret" not in text(r)


def test_a_report_over_the_cap_is_sent_to_the_page(server):
    r = call(server, "price_usage", report="x" * 1001)
    assert r.is_error
    assert "over the 1 KB" in text(r)
    assert "https://testbench.example.edu/pricing/report/" in text(r)


def test_a_report_under_the_cap_is_priced_and_linked(server):
    r = call(server, "price_usage", report="a,b,3\nc,d,4\n", months=3, mode_overrides={"m": "pro"})
    body = json.loads(text(r))
    assert body["people"] == 2 and body["months"] == 3 and body["overrides"] == {"m": "pro"}
    assert body["full_report"] == "https://testbench.example.edu/pricing/report/"


def test_months_must_be_positive(server):
    r = call(server, "price_usage", report="a", months=0)
    assert r.is_error and "more than zero" in text(r)


def test_the_markdown_report_ends_with_the_link(server):
    r = call(server, "report")
    assert text(r).startswith("| a | b |")
    assert text(r).rstrip().endswith("https://testbench.example.edu/pricing/report/")


def test_no_link_when_no_address_is_set(server, monkeypatch):
    monkeypatch.setattr(server, "REPORT_URL", "")
    assert "full report" not in text(call(server, "report"))
    assert "full_report" not in json.loads(text(call(server, "price_usage", report="a\n")))


def test_findings_lists_topics_and_answers_one(server):
    assert "topics" in json.loads(text(call(server, "findings")))
    assert json.loads(text(call(server, "findings", topic="cache")))["topic"] == "cache"


def test_agent_loop(server):
    r = call(server, "price_agent_loop", pages=10, tokens_per_page=1000, model="gpt-6.2-sol")
    assert json.loads(text(r))["model"] == "gpt-6.2-sol"
    assert call(server, "price_agent_loop", pages=-1, tokens_per_page=1).is_error


def _get(server, path):
    from starlette.testclient import TestClient
    with TestClient(server.mcp.http_app()) as c:
        return c.get(path, follow_redirects=False)


@pytest.mark.parametrize("path", ["/report/", "/report"])
def test_the_page_is_served_and_cannot_send_anything(server, path):
    r = _get(server, path)
    assert r.status_code == 200 and "the page" in r.text
    csp = r.headers["content-security-policy"]
    assert "connect-src 'none'" in csp and "form-action 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"


def test_no_page_is_a_404_in_words(server, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "REPORT_PAGE", tmp_path / "missing.html")
    r = _get(server, "/report/")
    assert r.status_code == 404 and "hasn't been built" in r.text


def test_health(server):
    r = _get(server, "/health")
    assert r.status_code == 200 and r.json()["report_page"] is True
