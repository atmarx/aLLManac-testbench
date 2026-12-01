"""What a prompt, a usage report or an agent loop costs on ChatGPT Edu's credits and on the API.

The one Python copy of the benchmark report's math.  The report's in-browser calculator does the
same sums in JavaScript; test_pricing.py holds the two to the same answers.  Standard library only,
so the MCP server (server.py) can import it without adding anything to its image.

The measured numbers come from findings.json, written by the benchmark's report build.  Rates are
dated there.  Nothing here reads a file but that one, holds state between calls or writes anything.
"""
from __future__ import annotations

import json
import math
import pathlib
import re

FINDINGS = json.loads((pathlib.Path(__file__).resolve().parent / "findings.json").read_text())
# What search measured, from bench/search_findings.py; absent until a box has run it.
_SEARCH_FILE = pathlib.Path(__file__).resolve().parent / "search.json"
SEARCH = json.loads(_SEARCH_FILE.read_text()) if _SEARCH_FILE.is_file() else None

TIERS = ["instant", "mini", "thinking", "pro"]
NAMES = {"instant": "Instant", "mini": "Mini", "thinking": "Thinking", "pro": "Pro"}
MODEL_OF = {"instant": "sol", "mini": "sol", "thinking": "sol", "pro": "astra"}
CREDIT = FINDINGS["edu"]["usd_per_credit"]


def rates() -> dict:
    """USD per million tokens: i input, c cached input, o output.  A fresh copy, safe to change."""
    r = FINDINGS["rates"]["usd_per_million"]
    return {k: {"i": v["input"], "c": v["cached_input"], "o": v["output"]} for k, v in r.items()}


def tokens() -> dict:
    """Per-mode assumptions: average and worst input/output tokens, and Edu's price per prompt.

    Averages are measured; Mini (reasoning-mini) sits halfway between Instant and Thinking, since it
    reasons but less, and is free on Edu like Instant.  Worst case is a full 128,000-token context."""
    m = FINDINGS["measured"]["tokens_per_prompt"]
    edu = FINDINGS["edu"]["per_message_usd"]
    mid = lambda a, b: round((a + b) / 2)
    return {
        "instant": {"ai": m["instant"]["in"], "ao": m["instant"]["out"], "wi": 128000, "wo": 4000, "edu": edu["instant"]},
        "mini": {"ai": mid(m["instant"]["in"], m["thinking"]["in"]), "ao": mid(m["instant"]["out"], m["thinking"]["out"]),
                 "wi": 128000, "wo": 10000, "edu": edu["mini"]},
        "thinking": {"ai": m["thinking"]["in"], "ao": m["thinking"]["out"], "wi": 128000, "wo": 16000, "edu": edu["thinking"]},
        "pro": {"ai": m["pro"]["in"], "ao": m["pro"]["out"], "wi": 128000, "wo": 16000, "edu": edu["pro"]},
    }


def guess(model: str) -> str:
    """The mode a model name most likely is.  'unknown' is left out of every total."""
    m = model.lower()
    if re.search(r"\bpro\b|astra", m):
        return "pro"
    if re.search(r"mini|nano", m):
        return "mini"
    if re.search(r"think|reason|\bo[1-9]\b|o[1-9]-|deep", m):
        return "thinking"
    if re.search(r"instant|4o|auto|chat|sol|default|gpt", m):
        return "instant"
    return "unknown"


# ---- reading a report ----------------------------------------------------------------------

def split_line(line: str, d: str) -> list[str]:
    out, cur, q, i = [], "", False, 0
    while i < len(line):
        ch = line[i]
        if q:
            if ch == '"' and i + 1 < len(line) and line[i + 1] == '"':
                cur += '"'; i += 1
            elif ch == '"':
                q = False
            else:
                cur += ch
        elif ch == '"':
            q = True
        elif ch == d:
            out.append(cur); cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur)
    return [s.strip() for s in out]


def _dict(cell: str) -> dict:
    """A cell like {'gpt-5.6-instant': 9110, ...}, as ChatGPT's workspace report writes it."""
    out: dict = {}
    for k, v in re.findall(r"""['"]([^'"]+)['"]\s*:\s*(\d+)""", cell or ""):
        out[k] = out.get(k, 0) + int(v)
    return out


def _empty(shape=""):
    return {"rows": [], "skipped": 0, "tools": {}, "tools_by": {}, "shape": shape, "note": "", "days": 0, "bill": None}


def _bill(lines: list[str]) -> dict:
    """OpenAI's credit export: one row per person, day and usage type, already priced in credits.
    Chat rows counted in messages become prompts; token-billed rows are summed as they stand."""
    h = [x.strip().lower() for x in split_line(lines[0], ",")]
    ix = lambda k: h.index(k) if k in h else -1
    ti, ci, qi, ui, di = ix("usage_type"), ix("usage_credits"), ix("usage_quantity"), ix("usage_units"), ix("date_partition")
    ei = next((h.index(k) for k in ("email", "name", "account_user_id", "public_id") if k in h), -1)
    total = {"chat": 0.0, "tokens": 0.0, "other": 0.0}
    coders, by_key, days = set(), {}, set()
    for line in lines[1:]:
        c = split_line(line, ",")
        get = lambda i: c[i] if 0 <= i < len(c) else ""
        t = get(ti).strip()
        try:
            v = float(get(ci) or 0)
        except ValueError:
            v = 0.0
        try:
            q = float(get(qi) or 0)
        except ValueError:
            q = 0.0
        if get(di):
            days.add(get(di))
        if t.startswith("chat.") and (ui < 0 or "count" in get(ui)):
            who = get(ei) or "Unknown"
            by_key[(who, t)] = by_key.get((who, t), 0) + q
            total["chat"] += v
            continue
        k = "tokens" if t.startswith("api.") and "_text_" in t and "image" not in t else "other"
        total[k] += v
        if k == "tokens" and v:
            coders.add(get(ei))
    rows = [{"who": w, "model": m, "n": n} for (w, m), n in by_key.items() if n > 0]
    has_instant = any(re.search("instant", r["model"], re.I) for r in rows)
    usd = {k: v * CREDIT for k, v in total.items()}
    span = sorted(days)
    return {"rows": rows, "skipped": 0, "tools": {}, "tools_by": {}, "shape": "the credit bill, chat messages only",
            "days": len(span),
            "bill": {"chat_usd": usd["chat"], "token_usd": usd["tokens"], "token_people": len(coders),
                     "other_usd": usd["other"], "first_day": span[0] if span else None, "last_day": span[-1] if span else None,
                     "has_instant": has_instant},
            "note": ""}


def parse(text: str) -> dict:
    """Read any of the three shapes: the workspace message report (one row per person, models in a
    dictionary), OpenAI's credit bill, or simple person,model,count rows.  Tab, comma or semicolon."""
    lines = [l for l in re.split(r"\r?\n", text.lstrip("﻿")) if l.strip()]
    if not lines:
        return _empty()
    if "usage_type" in lines[0] and "usage_credits" in lines[0]:
        return _bill(lines)
    d = max(["\t", ",", ";"], key=lambda c: len(lines[0].split(c)))
    cells = [[s.strip() for s in l.split("\t")] if d == "\t" else split_line(l, d) for l in lines]
    head = [h.lower() for h in cells[0]]
    find = lambda rx: next((i for i, h in enumerate(head) if re.search(rx, h)), -1)
    out, tools, tools_by, skipped = [], {}, {}, 0
    im2m = find(r"model_to_messages|model.*messages")
    dict_row = any(re.match(r"""^\{\s*['"]""", x) for c in cells[1:] for x in c)
    if im2m >= 0 or (dict_row and any("model" in h for h in head)):
        im = im2m if im2m >= 0 else find("model")
        ie = find(r"mail|^user|person|name")
        it = find("tool_to_messages")
        for i, c in enumerate(cells[1:]):
            get = lambda j: c[j] if 0 <= j < len(c) else ""
            who = get(ie) if ie >= 0 and get(ie) else (c[0] if im != 0 and "@" in get(0) else f"Row {i + 1}")
            models = _dict(get(im))
            if not models:
                skipped += 1
                continue
            out += [{"who": who, "model": m, "n": n} for m, n in models.items()]
            if it >= 0:
                t = _dict(get(it))
                tools_by[who.lower()] = t
                for k, n in t.items():
                    tools[k] = tools.get(k, 0) + n
        res = _empty("one row per person, as the workspace report writes it")
        res.update(rows=out, skipped=skipped, tools=tools, tools_by=tools_by)
        return res
    ie, im, ic = 0, 1, 2
    third = (cells[0][2] if len(cells[0]) > 2 else "").replace(" ", "")
    if not re.match(r"^\d[\d,]*$", third) and any(re.search("mail|user|model|prompt|message|count", h) for h in head):
        ie, im, ic = find(r"mail|user|person|name"), find("model"), find(r"prompt|message|count|request|total|number|#")
        ie, im, ic = (ie if ie >= 0 else 0), (im if im >= 0 else 1), (ic if ic >= 0 else 2)
        cells = cells[1:]
    for c in cells:
        get = lambda j: c[j] if 0 <= j < len(c) else ""
        try:
            n = float(re.sub(r"[,\s]", "", get(ic)))
        except ValueError:
            n = float("nan")
        if not get(ie) or not get(im) or not math.isfinite(n) or n < 0:
            skipped += 1
            continue
        out.append({"who": get(ie), "model": get(im), "n": n})
    res = _empty("one row per person and model")
    res.update(rows=out, skipped=skipped)
    return res


# ---- pricing -------------------------------------------------------------------------------

def per_prompt(tier: str, which: str, cache: float, tok=None, rt=None) -> float:
    """API dollars for one prompt of a mode: which is 'avg' or 'worst', cache the cached share 0-1."""
    tok, rt = tok or tokens(), rt or rates()
    t, r = tok[tier], rt[MODEL_OF[tier]]
    inp, out = (t["ai"], t["ao"]) if which == "avg" else (t["wi"], t["wo"])
    return (inp * (1 - cache) * r["i"] + inp * cache * r["c"] + out * r["o"]) / 1e6


def price_prompt(mode: str, input_tokens: int | None = None, output_tokens: int | None = None, cached_share: float = 0.0) -> dict:
    """One prompt of one mode, Edu against the API.  Token counts default to the measured average."""
    mode = (mode or "").strip().lower()
    if mode not in TIERS:
        raise ValueError(f"There's no mode called {mode}.  The modes are instant, mini, thinking and pro.")
    tok = tokens()
    if input_tokens is not None:
        tok[mode]["ai"] = int(input_tokens)
    if output_tokens is not None:
        tok[mode]["ao"] = int(output_tokens)
    cache = min(max(float(cached_share), 0.0), 1.0)
    api = per_prompt(mode, "avg", cache, tok)
    edu = tok[mode]["edu"]
    r = rates()[MODEL_OF[mode]]
    res = {"mode": mode, "mode_name": NAMES[mode], "model": FINDINGS["rates"]["models"][MODEL_OF[mode]],
           "input_tokens": tok[mode]["ai"], "output_tokens": tok[mode]["ao"], "cached_share": cache,
           "api_usd": api, "edu_usd": edu, "edu_credits": FINDINGS["edu"]["per_message_credits"][mode], "usd_per_credit": CREDIT,
           "edu_multiple": (edu / api) if edu and api else None,
           # input tokens at which this one prompt costs what Edu charges
           "break_even_input_tokens": ((edu - tok[mode]["ao"] * r["o"] / 1e6) / (((1 - cache) * r["i"] + cache * r["c"]) / 1e6)) if edu else None,
           "rates_as_of": FINDINGS["rates"]["source"]}
    res["markdown"] = report(["prompt"], prompt=res)
    return res


def edu_price(usd: float, credits: float) -> str:
    """Edu's charge for a message, in its own unit and in dollars: never one without the other."""
    return f"{credits:g} credits ({money(usd)})" if usd else "free"


SCENARIOS = [("edu", "Edu credits"), ("a0", "API average, no cache"), ("a1", "API average, cached"),
             ("w0", "API worst case, no cache"), ("w1", "API worst case, cached")]


def price_usage(text: str, months: float | None = None, cached_share: float = 0.5, mode_overrides: dict | None = None,
                base_per_month: float = 0.0, tok: dict | None = None, rt: dict | None = None) -> dict:
    """Price a pasted usage report both ways.  months defaults to the bill's own span, else 12
    (the workspace report covers a year).  mode_overrides maps a model name to a mode or 'unknown'."""
    p = parse(text)
    tok, rt = tok or tokens(), rt or rates()
    cache = min(max(float(cached_share), 0.0), 1.0)
    if months is None:
        months = max(1, round(p["days"] / 30.4)) if p["bill"] and p["days"] else 12
    months = max(1, float(months))
    mapping = {}
    for r in p["rows"]:
        mapping.setdefault(r["model"], guess(r["model"]))
    for k, v in (mode_overrides or {}).items():
        mapping[k] = v
    zero = lambda: {k: 0.0 for k in TIERS}
    tier, people, left, models = zero(), {}, 0.0, {}
    for r in p["rows"]:
        models[r["model"]] = models.get(r["model"], 0) + r["n"]
        t = mapping.get(r["model"])
        if t not in TIERS:
            left += r["n"]
            continue
        tier[t] += r["n"]
        person = people.setdefault(r["who"].lower(), {"who": r["who"], **zero()})
        person[t] += r["n"]

    def cost(counts, s):
        if s == "edu":
            return sum(counts[k] * tok[k]["edu"] for k in TIERS)
        return sum(counts[k] * per_prompt(k, "avg" if s[0] == "a" else "worst", cache if s[1] == "1" else 0, tok, rt) for k in TIERS)

    base = base_per_month * months
    totals = {s: cost(tier, s) + (base if s == "edu" else 0) for s, _ in SCENARIOS}
    per_in = sum(tier[k] * ((1 - cache) * rt[MODEL_OF[k]]["i"] + cache * rt[MODEL_OF[k]]["c"]) / 1e6 for k in TIERS)
    out_cost = sum(tier[k] * tok[k]["ao"] * rt[MODEL_OF[k]]["o"] / 1e6 for k in TIERS)
    even = (totals["edu"] - out_cost) / per_in if per_in > 0 else None
    by_tier = {k: {"prompts": tier[k], **{s: cost({**zero(), k: tier[k]}, s) for s, _ in SCENARIOS}} for k in TIERS}
    plist = sorted(({**pp, "edu": cost(pp, "edu"), "a1": cost(pp, "a1"), "w1": cost(pp, "w1")} for pp in people.values()),
                   key=lambda x: (-x["edu"], -x["a1"]))
    all_edu = sum(x["edu"] for x in plist)
    top_n = max(1, math.ceil(len(plist) / 10)) if plist else 0
    dearer = [x for x in plist if x["a1"] > x["edu"]]
    free_only = tier["instant"] + tier["mini"]
    res = {
        "shape": p["shape"], "people": len(plist), "models": {m: {"prompts": n, "mode": mapping[m]} for m, n in sorted(models.items(), key=lambda x: -x[1])},
        "skipped_rows": p["skipped"], "left_out_prompts": left, "months": months, "cached_share": cache,
        "totals": totals, "per_month": {s: v / months for s, v in totals.items()},
        "by_mode": by_tier, "break_even_input_tokens": even,
        "free_on_edu_costs_on_api": cost({**zero(), "instant": tier["instant"], "mini": tier["mini"]}, "a1") if free_only else 0.0,
        "top_tenth_share_of_edu": (sum(x["edu"] for x in plist[:top_n]) / all_edu) if all_edu else None,
        "people_dearer_on_api_at_average": len(dearer), "of_them_free_only": sum(1 for x in dearer if x["edu"] == 0),
        "people_dearer_on_api_at_ceiling": sum(1 for x in plist if x["w1"] > x["edu"]),
        "top_people": [{k: x[k] for k in ("who", *TIERS, "edu", "a1", "w1")} for x in plist[:50]],
        "tools": dict(sorted(p["tools"].items(), key=lambda x: -x[1])),
        "bill": p["bill"],
        "assumptions": {"tokens": tok, "rates": rt, "rates_as_of": FINDINGS["rates"]["source"], "mini": FINDINGS["edu"]["mini"]},
    }
    res["markdown"] = report(["usage"], usage=res)
    return res


def price_agent_loop(pages: int, tokens_per_page: int, thinking_tokens: int | None = None, answer_tokens: int | None = None,
                     model: str | None = "astra") -> dict:
    """One prompt that reads `pages` search results one at a time, re-reading the conversation so far
    (cached) at each step, then thinks and answers.  Against the Edu message it replaces: Pro for
    Astra, Thinking for Sol.  With neither thinking_tokens nor answer_tokens given, the output is the
    measured average of that Edu mode's prompt, never zero."""
    m = (model or "astra").lower()
    model = "astra" if "astra" in m or m == "pro" else "sol" if "sol" in m or m == "thinking" else None
    if not model:
        raise ValueError("model must be sol or astra (gpt-6.2-sol or gpt-6.2-astra)")
    r = rates()[model]
    base = FINDINGS["agent_loop"]["base_tokens"]
    mode = "pro" if model == "astra" else "thinking"
    edu = FINDINGS["edu"]["per_message_usd"][mode]
    x, y = int(pages), int(tokens_per_page)
    fresh = base + x * y
    reread = x * base + y * x * (x - 1) / 2
    measured = thinking_tokens is None and answer_tokens is None
    out = tokens()[mode]["ao"] if measured else int(thinking_tokens or 0) + int(answer_tokens or 0)
    c = {"reading_new": fresh * r["i"] / 1e6, "rereading_cached": reread * r["c"] / 1e6, "thinking_and_answer": out * r["o"] / 1e6}
    total = sum(c.values())
    res = {"model": FINDINGS["rates"]["models"][model], "tokens": {"reading_new": fresh, "rereading_cached": reread, "thinking_and_answer": out},
            "usd": c, "total_usd": total, "edu_usd": edu, "edu_credits": FINDINGS["edu"]["per_message_credits"][mode],
            "edu_mode": NAMES[mode], "edu_is_cheaper": total >= edu,
            "output_is_measured_average": measured,
            "largest_context": fresh, "past_long_context_threshold": fresh > 272000,
            "note": "Above 272,000 tokens in one request, long-context rates apply; this does not price them."}
    res["markdown"] = report(["agent_loop"], loop=res)
    return res


LEVELS = {"average": "mean", "heavy": "p90", "worst": "max"}


def _turn_usd(t: dict, r: dict) -> float:
    """Dollars for a measured turn's tokens at rates r (i, c, w, o): input the cache neither
    read nor wrote at the input rate, cache reads and writes at theirs, output (reasoning
    included) at the output rate."""
    plain = max(t["input"] - t["cached"] - t["cache_write"], 0)
    return (plain * r["i"] + t["cached"] * r["c"] + t["cache_write"] * r["w"] + t["output"] * r["o"]) / 1e6


def _turn(mode: dict, part: str, stat: str) -> dict:
    g = mode.get(part) or mode.get("opening")
    return {k: g[k][stat] for k in ("calls", "searches", "pages", "input", "cached", "cache_write", "output",
                                    "reasoning", "new_input", "resent", "first_input")}


def price_search(people: int = 100, chats_per_person_month: float = 20, search_share: float = 0.25,
                 followups: float = 1.0, level: str = "average", instead: str = "instant",
                 model: str = "sol") -> dict:
    """What turning search on does to a month of chat: people x chats a month, a share of the chats
    in Search, each chat an opening question and some follow-ups.  Every number per turn is
    measured (search.json); the rest is multiplication."""
    if not SEARCH:
        raise ValueError("Search hasn't been measured on this box yet, so there's nothing to extrapolate from.")
    modes = SEARCH["modes"]
    if "search" not in modes:
        raise ValueError("The measurements have no Search turns.")
    instead = (instead or "instant").strip().lower()
    if instead not in modes or instead == "search":
        raise ValueError(f"instead must be a measured mode other than search: {', '.join(m for m in modes if m != 'search')}")
    level = (level or "average").strip().lower()
    if level not in LEVELS:
        raise ValueError("level must be average, heavy (a 90th-percentile turn) or worst (the costliest turn measured).")
    m = (model or "sol").strip().lower()
    model = "astra" if "astra" in m or m == "pro" else "sol" if "sol" in m else None
    if not model:
        raise ValueError("model must be sol or astra (gpt-6.2-sol or gpt-6.2-astra).")
    share = float(search_share)
    if not 0.0 <= share <= 1.0:
        raise ValueError("search_share is a fraction of the chats, from 0 to 1.")
    if people < 0 or chats_per_person_month < 0 or followups < 0:
        raise ValueError("People, chats and follow-ups can't be negative.")
    rr = FINDINGS["rates"]["usd_per_million"][model]
    r = {"i": rr["input"], "c": rr["cached_input"], "w": rr.get("cache_write", rr["input"]), "o": rr["output"]}
    stat = LEVELS[level]
    # The plain mode is always priced at its average: the question is what search adds.
    plain_open, plain_follow = _turn(modes[instead], "opening", "mean"), _turn(modes[instead], "followup", "mean")
    s_open, s_follow = _turn(modes["search"], "opening", stat), _turn(modes["search"], "followup", stat)
    keys = ("input", "cached", "cache_write", "output", "reasoning")

    def chat(o, f):
        t = {k: o[k] + followups * f[k] for k in keys}
        t["usd"] = _turn_usd(o, r) + followups * _turn_usd(f, r)
        return t

    plain_chat, search_chat = chat(plain_open, plain_follow), chat(s_open, s_follow)
    chats = people * chats_per_person_month
    without = {k: chats * plain_chat[k] for k in (*keys, "usd")}
    with_ = {k: chats * ((1 - share) * plain_chat[k] + share * search_chat[k]) for k in (*keys, "usd")}
    # The same search turn with no prompt cache: every input token at the input rate.
    nocache = {**s_open, "cached": 0, "cache_write": 0}
    res = {
        "people": people, "chats_per_person_month": chats_per_person_month, "chats_per_month": chats,
        "search_share": share, "followups_per_chat": followups, "level": level, "instead": instead,
        "model": FINDINGS["rates"]["models"][model], "rates_as_of": FINDINGS["rates"]["source"],
        "per_month": {"without_search": without, "with_search": with_},
        "token_multiple": (with_["input"] + with_["output"]) / max(without["input"] + without["output"], 1),
        "cost_multiple": with_["usd"] / without["usd"] if without["usd"] else None,
        "one_chat": {"plain": plain_chat, "search": search_chat},
        "search_turn": {**s_open, "usd": _turn_usd(s_open, r), "usd_without_cache": _turn_usd(nocache, r),
                        "resent_share": s_open["resent"] / max(s_open["input"], 1)},
        "search_followup": {**s_follow, "usd": _turn_usd(s_follow, r)},
        "plain_turn": {**plain_open, "usd": _turn_usd(plain_open, r)},
        "plain_followup": {**plain_follow, "usd": _turn_usd(plain_follow, r)},
        "measured": {"as_of": SEARCH["as_of"], "runs": SEARCH["runs"],
                     "search_turns": (modes["search"]["opening"] or {}).get("turns", 0)
                                     + ((modes["search"].get("followup") or {}).get("turns", 0)),
                     "where": SEARCH.get("where", ""),
                     "tokens_measured_on": modes["search"]["model_group"]},
    }
    res["markdown"] = report(["search"], search=res)
    return res


TOPICS = ["rates", "edu", "measured", "time_questions", "brisbane", "caching", "agent_loop"]
ALIASES = {"cache": "caching", "date": "time_questions", "time": "time_questions", "billing": "edu", "prices": "rates", "loop": "agent_loop"}


def findings(topic: str = "all") -> dict:
    """The benchmark's measured findings, dated.  topic: one of TOPICS, or 'all'; none lists the topics."""
    if topic in (None, ""):
        return {"as_of": FINDINGS["as_of"], "topics": TOPICS}
    if topic == "all":
        return FINDINGS
    topic = ALIASES.get(topic, topic)
    if topic not in FINDINGS:
        raise ValueError(f"topic must be one of {', '.join(TOPICS)}, or all")
    return {"as_of": FINDINGS["as_of"], topic: FINDINGS[topic]}


# ---- the report, as markdown ---------------------------------------------------------------

def money(v: float) -> str:
    if v == 0:
        return "$0"
    if v >= 100:
        return f"${v:,.0f}"
    if v >= 0.1:
        return f"${v:,.2f}"
    if v >= 0.01:
        return f"${v:.3f}"
    return f"${v:.4f}"


def _table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(map(str, r)) + " |" for r in rows])


SECTIONS = ["per_question", "time_and_date", "brisbane", "caching", "edu_billing", "usage", "agent_loop", "search"]


def report(sections: list[str] | None = None, usage: dict | None = None, loop: dict | None = None,
           prompt: dict | None = None, search: dict | None = None) -> str:
    """Parts of the benchmark report as markdown.  usage is a price_usage() result, loop a
    price_agent_loop() result, prompt a price_prompt() result; each section that needs one is
    skipped without it."""
    sections = sections or [s for s in SECTIONS if s not in ("usage", "agent_loop", "search")]
    F, out = FINDINGS, []
    meas, modes = F["measured"], F["modes"]
    for s in sections:
        if s == "prompt" and prompt:
            P = prompt
            cached = f", {round(P['cached_share'] * 100)}% of the input cached" if P["cached_share"] else ""
            line = (f"Edu charges {P['edu_multiple']:.1f}x what the API does for this prompt." if P["edu_multiple"]
                    else "Edu doesn't charge for this mode; the API does.")
            out.append(f"## One {P['mode_name']} prompt\n\n" + _table(["", "ChatGPT Edu", f"API ({P['model']})"], [
                ["Price", edu_price(P["edu_usd"], P["edu_credits"]), money(P["api_usd"])],
                ["Tokens", "billed by the message", f"{P['input_tokens']:,} in, {P['output_tokens']:,} out{cached}"]])
                + f"\n\n{line}  One credit is ${P['usd_per_credit']:.2f}.")
        elif s == "per_question":
            rows = [[modes[m]["name"], modes[m]["model"], edu_price(F["edu"]["per_message_usd"][m], F["edu"]["per_message_credits"][m]),
                     money(meas["api_cost_per_prompt"][m]["average"]), money(meas["api_cost_per_prompt"][m]["max"]),
                     f"about {meas['edu_multiple'][m]}x" if meas["edu_multiple"][m] else "n/a"] for m in modes]
            out.append("## What one question costs\n\n" + _table(["Mode", "API model", "Edu", "API average", "API most", "Edu over API"], rows)
                       + f"\n\nAPI figures are {meas['what']}.  {F['rates']['source']}.")
        elif s == "time_and_date":
            tq = F["time_questions"]
            rows = [[modes[m]["name"], *(f"{tq['api_cost'][m][c] * 100:.2f}c, {tq['correct'][m][c]}" for c in ("bare", "system", "system+date")),
                     money(tq["edu_cost"][m]) if tq["edu_cost"][m] else "free"] for m in modes]
            out.append("## Does the system prompt change the answer?\n\n" + _table(["Mode", "No system prompt", "System prompt", "System prompt + date", "Edu, four questions"], rows)
                       + "\n\n" + tq["lesson"])
        elif s == "brisbane":
            out.append("## Sydney is on summer time.  Brisbane is not.\n\n" + F["brisbane"]["finding"])
        elif s == "caching":
            c = F["caching"]
            out.append("## The repeated question\n\n" + "  ".join([c["finding"], c["date_not_datetime"], c["coding_in_the_field"]]))
        elif s == "edu_billing":
            e = F["edu"]
            out.append("## How Edu bills\n\n" + _table(["Mode", "Credits a message", "Dollars"], [[NAMES[k], e["per_message_credits"][k], money(e["per_message_usd"][k])] for k in TIERS])
                       + f"\n\nOne credit is ${e['usd_per_credit']:.2f}.  {e['token_billing']}  {e['voice']}  {e['mini'][0].upper() + e['mini'][1:]}")
        elif s == "usage" and usage:
            u, span = usage, ("for the month" if usage["months"] == 1 else "over the year" if usage["months"] == 12 else f"over {usage['months']:g} months")
            t = u["totals"]
            head = f"## Your usage, priced both ways\n\n{money(t['edu'])} on Edu {span}, against {money(t['a1'])} on the API at the measured average with {round(u['cached_share'] * 100)}% cached.  "
            if u["break_even_input_tokens"] and u["break_even_input_tokens"] > 0:
                head += f"The API would cost as much as Edu only if the average prompt carried about {u['break_even_input_tokens']:,.0f} tokens of input.  "
            head += f"The ceiling, every prompt with a full 128,000-token context, is {money(t['w1'])}."
            rows = [[NAMES[k], f"{u['by_mode'][k]['prompts']:,.0f}", *(money(u["by_mode"][k][s2]) for s2, _ in SCENARIOS)] for k in TIERS]
            rows.append(["**Total**", f"{sum(u['by_mode'][k]['prompts'] for k in TIERS):,.0f}", *(f"**{money(t[s2])}**" for s2, _ in SCENARIOS)])
            notes = []
            if u["bill"]:
                b = u["bill"]
                notes.append(f"Read from the credit bill ({b['first_day']} to {b['last_day']}).  Chat on the bill: {money(b['chat_usd'])}.  "
                             f"Coding and other token use, {money(b['token_usd'])} from {b['token_people']} people, is billed at the API's list price already and is not in these totals.")
                if not b["has_instant"]:
                    notes.append("This bill lists no Instant prompts, so the API side is missing them and is too low; the workspace message report has them.")
            if u["left_out_prompts"]:
                notes.append(f"{u['left_out_prompts']:,.0f} prompts were left out: their model could not be placed.")
            out.append(head + "\n\n" + _table(["Mode", "Prompts", *(l for _, l in SCENARIOS)], rows) + ("\n\n" + "  ".join(notes) if notes else ""))
        elif s == "search" and search:
            S, pm = search, search["per_month"]
            st, pt, sf, pf = S["search_turn"], S["plain_turn"], S["search_followup"], S["plain_followup"]
            name = NAMES.get(S["instead"], S["instead"].title())
            lvl = {"average": "an average", "heavy": "a 90th-percentile", "worst": "the costliest measured"}[S["level"]]
            head = (f"## What search adds\n\n{S['people']:,} people, {S['chats_per_person_month']:g} chats each a month, "
                    f"{round(S['search_share'] * 100)}% of them in Search, {S['followups_per_chat']:g} follow-up"
                    f"{'' if S['followups_per_chat'] == 1 else 's'} a chat, against {name} for everything.  "
                    f"Search turns are {lvl} measured turn; {name} is its average.")
            rows = [["Without search", f"{pm['without_search']['input']:,.0f}", f"{pm['without_search']['output']:,.0f}", money(pm["without_search"]["usd"])],
                    ["With search", f"{pm['with_search']['input']:,.0f}", f"{pm['with_search']['output']:,.0f}", money(pm["with_search"]["usd"])]]
            mult = (f"Search multiplies the month's tokens by {S['token_multiple']:.1f} and its cost by {S['cost_multiple']:.1f}."
                    if S["cost_multiple"] else "")
            turn = _table(["One turn", f"{name}", "Search"], [
                ["Model calls", f"{pt['calls']:.1f}", f"{st['calls']:.1f}"],
                ["Searches, pages read", "0, 0", f"{st['searches']:.1f}, {st['pages']:.1f}"],
                ["Input tokens", f"{pt['input']:,.0f}", f"{st['input']:,.0f}"],
                ["of which sent again within the turn", f"{pt['resent']:,.0f}", f"{st['resent']:,.0f} ({st['resent_share'] * 100:.0f}%)"],
                ["of which read from the cache", f"{pt['cached']:,.0f}", f"{st['cached']:,.0f}"],
                ["Output tokens (reasoning included)", f"{pt['output']:,.0f}", f"{st['output']:,.0f}"],
                ["Cost", money(pt["usd"]), money(st["usd"])],
                ["A follow-up in the same chat", f"{pf['input']:,.0f} in, {money(pf['usd'])}", f"{sf['input']:,.0f} in, {money(sf['usd'])}"]])
            how = (f"**How it grows.**  A search turn is a loop: the model asks for a search, reads what comes back, and asks again, "
                   f"{st['calls']:.0f} model calls in {lvl} turn.  "
                   f"Every call sends the whole turn so far again, so the input grows with the square of the steps: "
                   f"{st['resent_share'] * 100:.0f}% of a search turn's input is text it already sent.  "
                   f"The prompt cache reads most of that back at a twentieth of the price; without it, the same turn would cost "
                   f"{money(st['usd_without_cache'])}.  What the turn found stays in the chat, so each follow-up carries it again.  "
                   "Searches themselves cost nothing per call here (the box runs its own search engine); the tokens are the bill.")
            M = S["measured"]
            basis = (f"Measured {M['as_of']} on {M['search_turns']} Search turns ({M['tokens_measured_on']}) through the testbench's chat, "
                     f"priced at {S['model']} rates ({S['rates_as_of']}).  How many steps a turn takes depends on what the search engine "
                     "returns, so a box with better results may take fewer.")
            out.append(head + "\n\n" + _table(["A month", "Input tokens", "Output tokens", "Cost"], rows) + "\n\n" + mult
                       + "\n\n" + turn + "\n\n" + how + "\n\n" + basis)
        elif s == "agent_loop" and loop:
            L = loop
            out.append("## One prompt that reads the web\n\n" + _table(["Part", "Tokens", "Cost"], [
                ["Reading each page the first time", f"{L['tokens']['reading_new']:,.0f}", money(L["usd"]["reading_new"])],
                ["Re-reading earlier pages (cached)", f"{L['tokens']['rereading_cached']:,.0f}", money(L["usd"]["rereading_cached"])],
                ["Thinking and answer" + (f" (a measured {L['edu_mode']} average)" if L["output_is_measured_average"] else ""),
                 f"{L['tokens']['thinking_and_answer']:,.0f}", money(L["usd"]["thinking_and_answer"])],
                ["**Total**", "", f"**{money(L['total_usd'])}**"]])
                + f"\n\nOn {L['model']}, against {edu_price(L['edu_usd'], L['edu_credits'])} for the Edu {L['edu_mode']} message.  "
                + ("At this size the Edu prompt is the better buy." if L["edu_is_cheaper"] else f"Edu costs {L['edu_usd'] / max(L['total_usd'], 1e-9):.1f}x as much."))
    return "\n\n".join(out)


# Reader-facing tool descriptions, for server.py.  Plain words: the model shows these to people.
DESCRIPTIONS = {
    "price_prompt": "What one prompt costs on ChatGPT Edu and on the API, for a mode (instant, mini, thinking or pro).  Token counts default to what our benchmark measured; give your own to price a longer prompt.  cached_share is the part of the input the API reads from its cache, 0 to 1.  Edu's price is in credits and in dollars; show the markdown table as it is.",
    "price_usage": "Price a usage report both ways: Edu credits against the API, at the measured average and at a worst case, with and without caching.  Paste the report's text: the workspace message report (one row per person, with model_to_messages), OpenAI's credit bill, or rows of person, model and prompt count.  For a file over 200 KB, use the calculator page instead; it reads the file in the browser.",
    "price_agent_loop": "What a single prompt costs when it reads several web pages before answering: each page is new input, everything before it is re-read from the cache, then the model thinks and answers.  Compares it with the Edu message it replaces (Pro for astra, Thinking for sol).  Leave thinking_tokens and answer_tokens out unless you know them: the tool then uses the measured average for that mode.",
    "price_search": "Use when someone asks what web search adds to the cost of chat, or why an answer that searches costs more.  It scales this testbench's own measured Search turns up to a month: people (100 by default), chats_per_person_month (20), search_share, the share of chats that use Search (0.25), and followups, the questions asked after the first in a chat (1).  It gives tokens and dollars with and without search, and where the extra goes: more model calls, the search results and pages, and the earlier text each call sends again.  level is average (the default), heavy (every search turn at the 90th percentile) or worst (the costliest turn measured).  instead is the mode those chats would use without search (instant by default).  model is sol (the default) or astra.  The measurements are a few dozen turns on one box, so call the result an estimate and say what it was measured from.  Show the markdown as it is.",
    "findings": "The benchmark's measured findings, with their dates: rates, how Edu bills, cost per question, the time-and-date questions, Brisbane, and caching.",
    "report": "Parts of the benchmark report as markdown tables, ready to show: per_question, time_and_date, brisbane, caching, edu_billing, and (given a pasted report or loop sizes) usage and agent_loop.",
}
