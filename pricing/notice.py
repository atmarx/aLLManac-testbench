"""The testbench's privacy notice as a page: NOTICE.md's text between its two
rules, with the institution's name filled in, as plain HTML.

Only that text.  The preface above the first rule and the table below the
second say where each sentence comes from; they're for the people who keep
the notice, not for the person reading it.

The markdown is the little NOTICE.md uses: ### headings, "- " bullets,
paragraphs, **bold** and `code`.  Everything is escaped first, so nothing in
the file can become markup but those.  Standard library only.
"""
import html
import re

RULE = "---"
STYLE = ("body{font:16px/1.55 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;"
         "color:#1b1b1b;background:#fff}h1{font-size:1.5rem}h2,h3{font-size:1.15rem;margin-top:1.8rem}"
         "li{margin:.35rem 0}code{font-size:.92em}"
         "@media (prefers-color-scheme:dark){body{color:#e8e8e8;background:#161616}}")


def body_of(md):
    """The lines between the first two lines that are exactly '---'."""
    lines = md.splitlines()
    rules = [i for i, line in enumerate(lines) if line.strip() == RULE]
    if len(rules) < 2:
        raise ValueError("NOTICE.md has no text between two '---' rules")
    return lines[rules[0] + 1:rules[1]]


def _inline(text):
    t = html.escape(text, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)


def page(md, institution):
    out, para, items = [], [], []

    def flush():
        if para:
            out.append(f"<p>{_inline(' '.join(para))}</p>")
            para.clear()
        if items:
            out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>")
            items.clear()

    for line in body_of(md.replace("[INSTITUTION_NAME]", institution)):
        s = line.strip()
        if not s:
            flush()
        elif m := re.match(r"(#{1,6})\s+(.*)", s):
            flush()
            level = min(len(m.group(1)), 3) if out else 1
            out.append(f"<h{level}>{_inline(m.group(2))}</h{level}>")
        elif s.startswith("- "):
            if para:
                flush()
            items.append(s[2:])
        elif items and line.startswith("  "):
            items[-1] += " " + s
        else:
            if items:
                flush()
            para.append(s)
    flush()
    title = "The testbench's privacy notice"
    head = f"<h1>{html.escape(title)}</h1>" if not out or not out[0].startswith("<h1>") else ""
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{html.escape(title)}</title><style>{STYLE}</style></head><body>"
            f"{head}{''.join(out)}</body></html>\n")
