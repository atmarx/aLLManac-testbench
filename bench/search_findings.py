#!/usr/bin/env python3
"""Turn bench runs into the measured numbers the pricing server extrapolates search from.

    python3 -I bench/search_findings.py --where "<the box, its search engines>" bench/results/<run>.jsonl ... > pricing/search.json

Reads run_modes.py's .jsonl files and, for each mode, summarizes its turns in
two groups: a chat's opening question, and a follow-up in the same chat (which
carries everything before it, tool results included).  Each group gets the
mean, median, 90th percentile and most of every measure below, per turn:

- calls: model calls in the turn (one, unless it called tools)
- searches, pages: web_search and read_page calls
- input, cached, cache_write, output, reasoning: the gateway's token counts,
  summed over the turn's calls
- usd: the gateway's dollars for the turn
- new_input: the last call's input, which is everything the turn brought in
  once (the question, the prompt, the history, the tool results)
- resent: input minus new_input, the same text sent again on each later call
  of the turn; the part that grows with the square of the steps
- first_input: the first call's input, the turn before any tool ran

Nothing here prices anything: pricing.price_search does that, at the rates in
findings.json, so a rate change doesn't need a new run.
"""
import json
import statistics
import sys
import time

MEASURES = ("calls", "searches", "pages", "tool_chars", "input", "cached", "cache_write", "output",
            "reasoning", "usd", "new_input", "resent", "first_input")


def tool_counts(tools):
    base = [t["name"].split("_mcp_")[0] for t in tools]
    return {"searches": sum(b in ("search", "web_search") for b in base),
            "pages": sum(b == "read_page" for b in base),
            "tool_chars": sum(t.get("output_chars", 0) for t in tools)}


def measure(turn):
    calls = sorted(turn.get("calls") or [], key=lambda c: c["t"])
    if not calls:
        return None
    m = {k: sum(c.get(k, 0) for c in calls) for k in ("input", "cached", "cache_write", "output", "reasoning", "usd")}
    m.update(tool_counts(turn.get("tools") or []))
    m["calls"] = len(calls)
    m["first_input"] = calls[0]["input"]
    m["new_input"] = calls[-1]["input"]
    m["resent"] = m["input"] - m["new_input"]
    return m


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def summarize(ms):
    out = {"turns": len(ms)}
    for k in MEASURES:
        xs = [m[k] for m in ms]
        out[k] = {"mean": statistics.fmean(xs), "p50": pct(xs, 0.5), "p90": pct(xs, 0.9), "max": max(xs)}
    return out


def main(paths, where=""):
    turns, runs = [], []
    for p in paths:
        for line in open(p):
            d = json.loads(line)
            if "mode" in d:
                turns.append(d)
        runs.append(p.rsplit("/", 1)[-1].removesuffix(".jsonl"))
    modes = {}
    for t in turns:
        m = measure(t)
        if m is None:
            continue
        g = modes.setdefault(t["mode"], {"label": t["label"], "model_group": t["model"], "effort": t["effort"],
                                         "opening": [], "followup": []})
        g["opening" if t.get("turn_in_chat", 1) == 1 else "followup"].append(m)
    out = {
        "as_of": time.strftime("%Y-%m-%d"),
        "runs": runs,
        "where": where,
        "what": ("Turns asked through the testbench's chat by bench/run_modes.py, metered by the gateway's spend "
                 "rows.  A follow-up is a later question in the same chat."),
        "modes": {k: {"label": v["label"], "model_group": v["model_group"], "effort": v["effort"],
                      "opening": summarize(v["opening"]) if v["opening"] else None,
                      "followup": summarize(v["followup"]) if v["followup"] else None}
                  for k, v in modes.items()},
        "by_question": [{"mode": t["mode"], "id": t.get("id"), "turn_in_chat": t.get("turn_in_chat", 1),
                         "question": t["question"], **(measure(t) or {})} for t in turns],
    }
    json.dump(out, sys.stdout, indent=1)
    print()


if __name__ == "__main__":
    args, where = sys.argv[1:], ""
    if args[:1] == ["--where"] and len(args) > 1:
        where, args = args[1], args[2:]
    if not args:
        sys.exit(__doc__.split("\n\n")[1])
    main(args, where)
