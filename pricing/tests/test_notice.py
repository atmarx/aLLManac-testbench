"""The /privacy page: the text between NOTICE.md's rules, and nothing else."""
import importlib
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import notice  # noqa: E402

REPO_NOTICE = HERE.parent.parent / "NOTICE.md"
SAMPLE = """# Keepers' title

Preface for the people who keep it, naming [INSTITUTION_NAME].

---

The testbench belongs to [INSTITUTION_NAME].

### At a glance

- **Kept** until you delete them,
  and not backed up.
- Search uses `web_search` <script>alert(1)</script>

---

| Sentence | Rests on |
|---|---|
| secret table |  |
"""


def test_only_the_text_between_the_rules_is_served():
    page = notice.page(SAMPLE, "Example University")
    assert "The testbench belongs to Example University." in page
    assert "Preface" not in page and "Keepers" not in page and "secret table" not in page
    assert "[INSTITUTION_NAME]" not in page


def test_the_little_markdown_becomes_html_and_nothing_else_does():
    page = notice.page(SAMPLE, "Example University")
    assert "<h3>At a glance</h3>" in page
    assert "<li><strong>Kept</strong> until you delete them, and not backed up.</li>" in page
    assert "<code>web_search</code>" in page
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_a_notice_without_two_rules_is_refused():
    with pytest.raises(ValueError):
        notice.page("no rules here\n", "Example University")


@pytest.mark.skipif(not REPO_NOTICE.is_file(), reason="NOTICE.md isn't beside this checkout")
def test_the_repos_notice_builds_and_keeps_its_table_out():
    page = notice.page(REPO_NOTICE.read_text(encoding="utf-8"), "Example University")
    assert "Example University" in page and "[INSTITUTION_NAME]" not in page
    assert "|---" not in page and "Geordi" not in page


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("PRICING_NOTICE", str(REPO_NOTICE))
    monkeypatch.setenv("PRICING_INSTITUTION_NAME", "Example University")
    for m in ("server", "pricing", "notice"):
        sys.modules.pop(m, None)
    return importlib.import_module("server")


@pytest.mark.skipif(not REPO_NOTICE.is_file(), reason="NOTICE.md isn't beside this checkout")
def test_the_page_is_served_with_no_script_allowed(server):
    from starlette.testclient import TestClient
    with TestClient(server.mcp.http_app()) as c:
        for path in ("/privacy", "/privacy/"):
            r = c.get(path)
            assert r.status_code == 200 and "Example University" in r.text
            csp = r.headers["content-security-policy"]
            assert "default-src 'none'" in csp and "script-src" not in csp
        assert c.get("/health").json()["privacy_page"] is True
