"""The wrapper, against the real pricing.py.

What's tested here is server.py's own part: pricing's defaults left alone,
arguments refused in words, the size cap, a ValueError shown as it stands and
anything else masked, the report's usage and loop sections, the link, and the
hosted page and its headers.  The math itself is test_pricing.py's.
"""

import asyncio
import importlib
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

TOOLS = ["price_prompt", "price_usage", "price_agent_loop", "price_search", "findings", "report"]
LINK = "https://testbench.example.edu/pricing/report/"
# Two people, in the simple person,model,count shape.
ROWS = "email,model,count\na@example.edu,gpt-6.2-thinking,40\nb@example.edu,gpt-6.2-instant,100\n"


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("PRICING_REPORT_URL", LINK)
    monkeypatch.setenv("PRICING_REPORT_PUBLIC", "on")
    monkeypatch.setenv("PRICING_REPORT_MAX_BYTES", "1000")
    monkeypatch.delenv("PRICING_REPORT_PAGE", raising=False)
    for m in ("server", "pricing"):
        sys.modules.pop(m, None)
    return importlib.import_module("server")


def call(server, name, **args):
    from fastmcp import Client

    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(name, args, raise_on_error=False)
    return asyncio.run(go())


def text(result):
    return "".join(getattr(b, "text", "") for b in result.content)


def body(result):
    assert not result.is_error, text(result)
    return json.loads(text(result))


def test_every_tool_is_listed_read_only_with_pricings_words(server):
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
    for m in ("server", "pricing"):
        sys.modules.pop(m, None)
    pricing = importlib.import_module("pricing")
    monkeypatch.delitem(pricing.DESCRIPTIONS, "findings")
    with pytest.raises(RuntimeError, match="findings"):
        importlib.import_module("server")
    sys.modules.pop("server", None)


def test_a_prompt_with_no_counts_is_priced_at_pricings_measured_average(server):
    got = body(call(server, "price_prompt", mode="thinking"))
    assert got == json.loads(json.dumps(server.pricing.price_prompt("thinking")))


def test_a_prompt_with_counts_is_priced_with_them(server):
    got = body(call(server, "price_prompt", mode="pro", input_tokens=5000, output_tokens=800))
    assert got["input_tokens"] == 5000 and got["output_tokens"] == 800


@pytest.mark.parametrize("args, words", [
    ({"input_tokens": -1}, "negative"),
    ({"cached_share": 1.5}, "from 0 to 1"),
])
def test_bad_prompt_arguments_are_refused_in_words(server, args, words):
    r = call(server, "price_prompt", mode="pro", **args)
    assert r.is_error and words in text(r)


def test_a_value_error_reaches_the_reader_as_written(server):
    r = call(server, "price_prompt", mode="turbo")
    assert r.is_error and "There's no mode called turbo." in text(r)


def test_anything_else_is_masked(server, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("internals at /etc/whatever")
    monkeypatch.setattr(server.pricing, "price_usage", boom)
    r = call(server, "price_usage", report=ROWS)
    assert r.is_error and "/etc/whatever" not in text(r)


def test_a_report_over_the_cap_is_sent_to_the_page(server):
    r = call(server, "price_usage", report="x" * 1001)
    assert r.is_error and "over the 1 KB" in text(r) and LINK in text(r)


def test_a_usage_report_keeps_pricings_defaults_and_carries_the_link(server):
    got = body(call(server, "price_usage", report=ROWS))
    want = json.loads(json.dumps(server.pricing.price_usage(ROWS)))
    assert got.pop("full_report") == LINK
    assert got == want
    assert got["people"] == 2 and got["months"] == 12 and got["cached_share"] == 0.5


def test_a_usage_report_takes_the_readers_choices(server):
    got = body(call(server, "price_usage", report=ROWS, months=3, cached_share=0,
                    mode_overrides={"gpt-6.2-instant": "pro"}))
    assert got["months"] == 3 and got["cached_share"] == 0
    assert got["models"]["gpt-6.2-instant"]["mode"] == "pro"


def test_months_must_be_positive(server):
    r = call(server, "price_usage", report=ROWS, months=0)
    assert r.is_error and "more than zero" in text(r)


def test_an_agent_loop_defaults_to_pricings_model(server):
    got = body(call(server, "price_agent_loop", pages=5, tokens_per_page=3000))
    assert got["model"] == server.pricing.FINDINGS["rates"]["models"]["astra"]
    assert call(server, "price_agent_loop", pages=-1, tokens_per_page=1).is_error
    r = call(server, "price_agent_loop", pages=1, tokens_per_page=1, model="luna")
    assert r.is_error and "must be sol or astra" in text(r)


def test_a_loop_size_left_out_takes_pricings_default(server, monkeypatch):
    seen = {}

    def spy(pages, tokens_per_page, **kw):
        seen.update(kw)
        return {"ok": True}
    monkeypatch.setattr(server.pricing, "price_agent_loop", spy)
    body(call(server, "price_agent_loop", pages=5, tokens_per_page=3000))
    assert seen == {}
    body(call(server, "price_agent_loop", pages=5, tokens_per_page=3000, thinking_tokens=900,
              answer_tokens=0, model="sol"))
    assert seen == {"thinking_tokens": 900, "answer_tokens": 0, "model": "sol"}


def test_search_passes_only_what_was_given_and_refuses_in_words(server, monkeypatch):
    seen = {}

    def spy(people, chats, share, followups, **kw):
        seen.update(kw, args=(people, chats, share, followups))
        return {"ok": True}
    monkeypatch.setattr(server.pricing, "price_search", spy)
    body(call(server, "price_search"))
    assert seen == {"args": (100, 20, 0.25, 1.0)}
    body(call(server, "price_search", people=40, search_share=0.5, level="heavy"))
    assert seen["level"] == "heavy" and seen["args"][0] == 40


def test_search_answers_from_the_measured_turns(server):
    if server.pricing.SEARCH is None:
        pytest.skip("no search.json")
    got = body(call(server, "price_search", search_share=0.5))
    assert got["per_month"]["with_search"]["usd"] > got["per_month"]["without_search"]["usd"]
    assert "## What search adds" in got["markdown"]
    r = call(server, "price_search", search_share=2)
    assert r.is_error and "fraction of the chats" in text(r)


def test_findings_list_their_topics_by_default_and_answer_one(server):
    assert body(call(server, "findings"))["topics"] == server.pricing.TOPICS
    assert body(call(server, "findings", topic="all")) == json.loads(json.dumps(server.pricing.FINDINGS))
    assert "caching" in body(call(server, "findings", topic="caching"))
    assert call(server, "findings", topic="weather").is_error


def test_the_report_by_default_is_pricings_with_the_link(server):
    got = text(call(server, "report"))
    assert got.startswith(server.pricing.report().rstrip())
    assert got.rstrip().endswith(LINK)


def test_the_report_builds_its_usage_and_loop_sections_from_their_inputs(server):
    got = text(call(server, "report", sections=["usage", "agent_loop"], usage_report=ROWS,
                    loop_pages=5, loop_tokens_per_page=3000))
    usage = server.pricing.price_usage(ROWS)
    loop = server.pricing.price_agent_loop(5, 3000)
    assert got.startswith(server.pricing.report(["usage", "agent_loop"], usage, loop).rstrip())


def test_the_report_refuses_what_it_cant_build(server):
    r = call(server, "report", sections=["weather"])
    assert r.is_error and "no section called weather" in text(r)
    r = call(server, "report", sections=["agent_loop"], loop_pages=3)
    assert r.is_error and "both loop_pages and loop_tokens_per_page" in text(r)
    r = call(server, "report", sections=["usage"], usage_report="x" * 1001)
    assert r.is_error and "over the 1 KB" in text(r)


def test_no_link_when_no_address_is_set(server, monkeypatch):
    monkeypatch.setattr(server, "REPORT_URL", "")
    assert "full report" not in text(call(server, "report"))
    assert "full_report" not in body(call(server, "price_usage", report=ROWS))


def _get(server, path):
    from starlette.testclient import TestClient
    with TestClient(server.mcp.http_app()) as c:
        return c.get(path, follow_redirects=False)


@pytest.mark.parametrize("path", ["/report/", "/report"])
def test_the_page_is_served_and_cannot_send_anything(server, path):
    r = _get(server, path)
    assert r.status_code == 200 and r.content == (HERE / "report.html").read_bytes()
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


def test_no_link_while_the_page_is_unpublished(monkeypatch):
    # The switch the edge reads: off, the page is a 404, so the tools mustn't
    # send anyone there, whatever the URL says.
    monkeypatch.setenv("PRICING_REPORT_URL", LINK)
    for value in ("off", "", "yes"):
        monkeypatch.setenv("PRICING_REPORT_PUBLIC", value)
        for m in ("server", "pricing"):
            sys.modules.pop(m, None)
        assert importlib.import_module("server").REPORT_URL == ""
    monkeypatch.delenv("PRICING_REPORT_PUBLIC")
    for m in ("server", "pricing"):
        sys.modules.pop(m, None)
    assert importlib.import_module("server").REPORT_URL == ""
