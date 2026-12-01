#!/usr/bin/env python3
"""Ask the testbench's modes the same questions, and read what each turn cost from the gateway.

The price test's third step: the four questions the direct bench asked
Foundry, asked again through the testbench's own chat, so what's measured is
what a person would get (LibreChat's context, each mode's prompt with the
date on its last line, the gateway's pinned effort) and what it would cost.
The meter is the gateway's spend row, never the chat's own estimate.

Run it on the box, from the platform's directory (where testbench/ is checked
out), with the stack up:

    python3 -I testbench/bench/run_modes.py                       # Instant, Thinking, Pro; a fresh chat per question
    python3 -I testbench/bench/run_modes.py --modes pro --one-chat
    python3 -I testbench/bench/run_modes.py --questions my.jsonl  # one {"id", "prompt"} per line, or plain lines
    python3 -I testbench/bench/run_modes.py --modes instant,search --questions testbench/bench/search.jsonl

**Who asks.**  Each run makes one LibreChat user document in the testbench's
Mongo, with an address on the reserved .invalid TLD, no password and no
identity-provider link, so nobody can sign in as it.  The chat is reached
with a JWT minted inside the testbench container from that container's own
secret, so no credential leaves the container or is printed.  The address is
new each run (bench-<run>@testbench.invalid), so a run's spend rows are
exactly the rows with that end_user, apart from everyone else's.  At the end
the user, its chats and its messages are deleted (--keep leaves them).  The
spend rows stay: they are the result.

**Which modes.**  Any the box offers but the cost calculator and Math &
graphs, whose turns are about something else.  A mode that calls tools
(Search, or a mode carrying run_python) makes several model calls in one
turn: each call is a spend row, and a turn's rows are the ones that started
between its question and the next one.  Turns run one at a time, so that
window is exact.

**Chats.**  A fresh chat per question by default; --one-chat asks a mode's
questions in one chat.  A questions file can also group them: lines that
share a "chat" are asked in order in one chat, which is how a follow-up's
cost is measured (everything earlier in the chat, tool results included, is
sent again with it).

**What it writes.**  bench/results/<run>.jsonl, one line per turn: the mode,
the chat, the question, the answer the person would see, the tools it called
(name and how many characters each returned), and its spend rows (tokens,
cached, reasoning, dollars), each and summed.  bench/results/<run>.md is the
same as tables, with what Edu would charge for the same messages.  Nothing in
either is secret; results/ is ignored by git.  search_findings.py turns runs
into the measured numbers the pricing server extrapolates from.
"""
import argparse
import json
import pathlib
import re
import secrets
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "results"
FINDINGS = HERE.parent / "pricing" / "findings.json"

# The direct bench's questions (xram's boss's), in its order.
QUESTIONS = [
    "What time is it in Philadelphia?",
    "What time is it in Longon?",
    "What time is it in Sydney?",
    "What time is it in Philadelphia?",
]
MODES = ["instant", "thinking", "pro"]          # the default run
NOT_BENCHED = {"pricing", "compute"}             # the cost calculator and Math & graphs
RENDERED = "/tmp/testbench/librechat.yaml"
DOMAIN = "testbench.invalid"

# What LibreChat 0.8.8 answers (HTTP 500) when a follow-up turn arrives before
# the previous turn's job has drained.  Only a --one-chat run can meet it.
HANDOFF = "predecessor handoff could not be confirmed"


def run(*cmd: str, input: str | None = None) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, input=input)
    if r.returncode:
        sys.exit(f"{' '.join(cmd[:4])} ... failed:\n{r.stderr.strip()[:800]}")
    return r.stdout


def container(service: str, given: str | None) -> str:
    """The running container for a compose service, found by its label."""
    if given:
        return given
    names = run("docker", "ps", "--filter", f"label=com.docker.compose.service={service}",
                "--format", "{{.Names}}").split()
    if len(names) != 1:
        sys.exit(f"expected one running {service} container, found {names or 'none'}; "
                 f"name it with --{service}")
    return names[0]


class Box:
    def __init__(self, a):
        self.chat = container("testbench", a.testbench)
        self.mongo = container("testbench-mongo", a.testbench_mongo)
        self.ledger = container("litellm-db", a.litellm_db)

    def node(self, js: str, env: dict | None = None) -> str:
        args = ["docker", "exec", "-i", "-w", "/app/api"]
        for k, v in (env or {}).items():
            args += ["-e", f"{k}={v}"]
        return run(*args, self.chat, "node", "-", input=js)

    def mongo_eval(self, js: str) -> str:
        return run("docker", "exec", self.mongo, "mongosh", "--quiet", "LibreChat", "--eval", js)

    def sql(self, q: str) -> str:
        return run("docker", "exec", self.ledger, "psql", "-U", "litellm", "-d", "litellm",
                   "-At", "-c", q)


# ---- the chat's own config: the endpoint and the three specs -----------------

SPECS_JS = r"""
const yaml = require('js-yaml');
const c = yaml.load(require('fs').readFileSync(process.env.RENDERED, 'utf8'));
const ep = (c.endpoints.custom || [])[0] || {};
console.log(JSON.stringify({endpoint: ep.name, specs: (c.modelSpecs.list || []).map(s => ({
  name: s.name, label: s.label, endpoint: s.preset.endpoint, model: s.preset.model,
  effort: s.preset.reasoning_effort, responses: !!s.preset.useResponsesApi}))}));
"""


def specs(box: Box) -> dict:
    return json.loads(box.node(SPECS_JS, {"RENDERED": RENDERED}).strip().splitlines()[-1])


# ---- the asker ---------------------------------------------------------------

def make_user(box: Box, email: str) -> str:
    e = json.dumps(email)
    q = (f"var r = db.users.insertOne({{email:{e}, username:{json.dumps(email.split('@')[0])}, "
         f"name:'Price test', provider:'local', role:'USER', emailVerified:true, "
         f"createdAt:new Date(), updatedAt:new Date()}}); print(String(r.insertedId));")
    return box.mongo_eval(q).strip()


def drop_user(box: Box, uid: str) -> str:
    # The chat stores a message's and a chat's user as the id string, and a
    # transaction's as an ObjectId; match both.
    q = (f"var id={json.dumps(uid)}, who={{$in:[id, ObjectId(id)]}}, n={{}};"
         "['messages','conversations','transactions','balances','sessions','tokens']"
         ".forEach(function(c){ if (db.getCollectionNames().indexOf(c) >= 0)"
         " n[c]=db[c].deleteMany({user:who}).deletedCount; });"
         "n.users=db.users.deleteOne({_id:ObjectId(id)}).deletedCount; print(JSON.stringify(n));")
    return box.mongo_eval(q).strip()


SAY_JS = r"""
const jwt = require('jsonwebtoken');
const crypto = require('crypto');
const IN = JSON.parse(process.env.TB_IN);
// uaParser refuses anything but a browser on the agents routes.
const UA = 'Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0';
const token = jwt.sign({ id: IN.user }, process.env.JWT_SECRET, { expiresIn: '30m' });
(async () => {
  const r = await fetch(`http://127.0.0.1:${process.env.PORT || 3080}/api/agents/chat/${encodeURIComponent(IN.endpoint)}`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'User-Agent': UA, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      text: IN.text,
      endpoint: IN.endpoint,
      endpointType: 'custom',
      // enforce: the spec's preset supplies the model, effort and prompt.
      spec: IN.spec,
      conversationId: IN.conversationId,
      parentMessageId: IN.parentMessageId || '00000000-0000-0000-0000-000000000000',
      messageId: crypto.randomUUID(),
      // What the browser sends, in the container's zone (TESTBENCH_TZ).
      clientTimestamp: new Date().toLocaleString('sv').replace(' ', 'T'),
      isContinued: false,
      isRegenerate: false,
    }),
  });
  console.log(JSON.stringify({ status: r.status, body: (await r.text()).slice(0, 2000) }));
})();
"""


def say(box: Box, **payload) -> dict:
    out = box.node(SAY_JS, {"TB_IN": json.dumps(payload)})
    return json.loads(out.strip().splitlines()[-1])


def reply(box: Box, convo: str, after: int, timeout: int) -> dict:
    """The next assistant message in the chat: what the person sees, never the thinking, and
    the tools it called (each one's name, and how many characters it sent and got back)."""
    q = ("JSON.stringify(db.messages.find({conversationId:%s,isCreatedByUser:false},"
         "{text:1,content:1,messageId:1,error:1,_id:0}).sort({createdAt:1}).toArray()"
         ".map(function(m){return {messageId:m.messageId, error:!!m.error, text:"
         "(m.content||[]).filter(function(c){return c.type==='text'})"
         ".map(function(c){return (c.text && c.text.value) || c.text || ''})"
         ".join('\\n').trim() || m.text || '', tools:"
         "(m.content||[]).filter(function(c){return c.type==='tool_call' && c.tool_call})"
         ".map(function(c){var t=c.tool_call, a=t.args; return {name:t.name, "
         "args_chars:(typeof a==='string'?a:JSON.stringify(a||'')).length, "
         "output_chars:String(t.output||'').length, "
         "output_head:String(t.output||'').slice(0,90)};})};}))" % json.dumps(convo))
    deadline = time.time() + timeout
    while time.time() < deadline:
        msgs = json.loads(box.mongo_eval(q))
        if len(msgs) > after:
            return msgs[after]
        time.sleep(3)
    return {"messageId": None, "text": "", "error": True, "timed_out": timeout}


# ---- the meter -----------------------------------------------------------------

def rows(box: Box, email: str) -> list[dict]:
    q = ("SELECT coalesce(json_agg(r ORDER BY r.t), '[]') FROM ("
         "SELECT request_id, extract(epoch FROM \"startTime\") AS t, model_group, model, prompt_tokens, "
         "completion_tokens, spend, metadata->'usage_object' AS usage "
         f"FROM \"LiteLLM_SpendLogs\" WHERE lower(end_user) = '{email.lower()}') r")
    return json.loads(box.sql(q).strip() or "[]")


def dig(d, *paths):
    for p in paths:
        v = d
        for k in p.split("."):
            v = v.get(k) if isinstance(v, dict) else None
        if v is not None:
            return v
    return 0


def meter(row: dict) -> dict:
    u = row.get("usage") or {}
    return {"request_id": row["request_id"], "model_group": row["model_group"], "model": row.get("model"),
            "t": float(row.get("t") or 0),
            "input": row["prompt_tokens"],
            "cached": dig(u, "prompt_tokens_details.cached_tokens", "input_tokens_details.cached_tokens"),
            # Foundry bills a prompt-cache write on gpt-6.2 above the input rate
            # (findings.json, cache_write); the gateway's spend includes it.
            "cache_write": dig(u, "prompt_tokens_details.cache_write_tokens",
                               "prompt_tokens_details.cache_creation_tokens"),
            "output": row["completion_tokens"],
            "reasoning": dig(u, "completion_tokens_details.reasoning_tokens",
                             "output_tokens_details.reasoning_tokens"),
            "usd": float(row["spend"] or 0)}


SUMMED = ("input", "cached", "cache_write", "output", "reasoning", "usd")


def total(calls: list[dict]) -> dict:
    out = {k: sum(c[k] for c in calls) for k in SUMMED}
    out["calls"] = len(calls)
    # The first call is the turn's question with everything before it; the
    # rest are the same again plus what the tools brought back.
    out["first_call_input"] = calls[0]["input"] if calls else 0
    out["models"] = sorted({c["model_group"] for c in calls})
    return out


def tool_counts(tools: list[dict]) -> dict:
    # The chat stores an MCP tool as <tool>_mcp_<server>: the web service's
    # two are search_mcp_web (web_search) and read_page_mcp_web.
    def n(*names):
        return sum(1 for t in tools if t["name"].split("_mcp_")[0] in names)
    return {"tool_calls": len(tools), "searches": n("search", "web_search"), "pages": n("read_page"),
            "tool_chars": sum(t["output_chars"] for t in tools)}


# ---- the run ---------------------------------------------------------------------

def questions(path: str | None, one_chat: bool) -> list[dict]:
    """[{chat, prompt}]: a chat is asked in order, in one conversation."""
    if not path:
        raw = [{"prompt": q} for q in QUESTIONS]
    else:
        raw = []
        for line in pathlib.Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                raw.append(json.loads(line) if line.startswith("{") else {"prompt": line})
    out = []
    for i, r in enumerate(raw):
        chat = "all" if one_chat else str(r.get("chat") or r.get("id") or f"q{i + 1}")
        out.append({"chat": chat, "id": str(r.get("id") or f"q{i + 1}"), "prompt": r["prompt"]})
    return out


def remeter(box: Box, path: pathlib.Path) -> int:
    lines = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    ids = [c["request_id"] for t in lines for c in t.get("calls", [])]
    if not ids:
        sys.exit(f"{path} has no metered calls")
    q = ("SELECT coalesce(json_agg(r), '[]') FROM (SELECT request_id, extract(epoch FROM \"startTime\") AS t, "
         "model_group, model, prompt_tokens, completion_tokens, spend, metadata->'usage_object' AS usage "
         "FROM \"LiteLLM_SpendLogs\" WHERE request_id IN (" + ",".join(f"'{i}'" for i in ids if re.fullmatch(r"[A-Za-z0-9_.:=+/-]+", i)) + ")) r")
    fresh = {r["request_id"]: meter(r) for r in json.loads(box.sql(q).strip() or "[]")}
    for t in lines:
        if "calls" in t:
            t["calls"] = [fresh.get(c["request_id"], c) for c in t["calls"]]
            t["spend"] = total(t["calls"])
    path.write_text("".join(json.dumps(t) + "\n" for t in lines))
    print(f"re-metered {len(fresh)} of {len(ids)} calls in {path}")
    return 0


def settle(box: Box, email: str, at_least: int, wait: int = 240) -> list[dict]:
    """The gateway writes spend rows in batches: wait for at least one per turn, then until
    two reads in a row agree."""
    deadline, last = time.time() + wait, None
    while True:
        got = rows(box, email)
        if (len(got) >= at_least and last == len(got)) or time.time() > deadline:
            return got
        last = len(got) if len(got) >= at_least else None
        time.sleep(15)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--modes", default=",".join(MODES), help="comma-separated mode keys, e.g. instant,search")
    ap.add_argument("--questions", help="a file of questions: plain lines, or {\"id\", \"prompt\", \"chat\"} per line")
    ap.add_argument("--one-chat", action="store_true",
                    help="ask a mode's questions in one chat, as one person would; default is a fresh chat each")
    ap.add_argument("--timeout", type=int, default=300, help="seconds to wait for each answer")
    ap.add_argument("--keep", action="store_true", help="leave the user and its chats in the testbench's Mongo")
    ap.add_argument("--testbench", help="container name, if not found by its compose label")
    ap.add_argument("--testbench-mongo", help="container name, if not found by its compose label")
    ap.add_argument("--litellm-db", help="container name, if not found by its compose label")
    ap.add_argument("--remeter", metavar="RUN.jsonl",
                    help="read a finished run's spend rows again from the ledger, by request id, and rewrite it")
    a = ap.parse_args()
    if a.remeter:
        return remeter(Box(a), pathlib.Path(a.remeter))

    modes = [m.strip() for m in a.modes.split(",") if m.strip()]
    bad = [m for m in modes if m in NOT_BENCHED]
    if bad:
        sys.exit(f"the bench doesn't ask {', '.join(bad)}: the cost calculator's and Math & graphs' "
                 "turns are about something else")
    asks = questions(a.questions, a.one_chat)

    box = Box(a)
    cfg = specs(box)
    by_name = {s["name"]: s for s in cfg["specs"]}
    missing = [m for m in modes if m not in by_name]
    if missing:
        sys.exit(f"the testbench offers no {', '.join(missing)} mode (it has {', '.join(by_name)})")

    stamp = time.strftime("%Y%m%dT%H%M%S")
    email = f"bench-{stamp.lower()}-{secrets.token_hex(3)}@{DOMAIN}"
    edu = json.loads(FINDINGS.read_text())["edu"]["per_message_usd"] if FINDINGS.is_file() else {}
    uid = make_user(box, email)
    print(f"run {stamp}: asking as {email}", flush=True)

    turns = []
    try:
        for mode in modes:
            s = by_name[mode]
            print(f"  {s['label']}: {s['model']} at {s['effort']}"
                  f"{', Responses' if s['responses'] else ''}", flush=True)
            chats: dict[str, dict] = {}
            for ask in asks:
                c = chats.setdefault(ask["chat"], {"convo": None, "parent": None, "n": 0, "dead": False})
                if c["dead"]:
                    continue
                payload = dict(user=uid, endpoint=s["endpoint"], spec=mode, text=ask["prompt"],
                               conversationId=c["convo"], parentMessageId=c["parent"])
                t0 = time.time()
                started = say(box, **payload)
                tries = 0
                while (started.get("status") == 500 and HANDOFF in (started.get("body") or "")
                       and tries < 3):
                    tries += 1
                    time.sleep(20)
                    started = say(box, **payload)
                body = started.get("body") or ""
                if started.get("status") != 200 or "event: error" in body:
                    sys.exit(f"the chat refused the turn ({mode}, {ask['id']}, status "
                             f"{started.get('status')}):\n  {body.strip()[:400]}")
                c["convo"] = json.loads(body)["conversationId"]
                got = reply(box, c["convo"], c["n"], a.timeout)
                c["parent"] = got.get("messageId")
                tools = got.get("tools") or []
                turns.append({"mode": mode, "label": s["label"], "model": s["model"], "effort": s["effort"],
                              "id": ask["id"], "chat": ask["chat"], "turn_in_chat": c["n"] + 1,
                              "question": ask["prompt"], "conversationId": c["convo"], "t0": t0,
                              "answer": got.get("text", ""), "error": got.get("error", False),
                              "tools": tools, **tool_counts(tools),
                              **({"timed_out": got["timed_out"]} if got.get("timed_out") else {}),
                              **({"handoff_retries": tries} if tries else {})})
                c["n"] += 1
                c["dead"] = not c["parent"]
                tc = tool_counts(tools)
                print(f"    {ask['id']} ({ask['chat']} #{c['n']}): {tc['searches']} searches, {tc['pages']} pages"
                      f"  ->  {(got.get('text') or '(nothing)')[:80]!r}", flush=True)

        print("  waiting for the spend rows ...", flush=True)
        got_rows = settle(box, email, len(turns))
    finally:
        if a.keep:
            print(f"  kept the user {uid} and its chats (--keep)")
        else:
            print(f"  deleted from the testbench's Mongo: {drop_user(box, uid)}")

    # Turns run one at a time, and titles are off, so a row belongs to the last
    # turn that started before it (a second's slack for the clocks).
    calls = [meter(r) for r in got_rows]
    stray = []
    for c in calls:
        owner = None
        for t in turns:
            if t["t0"] <= c["t"] + 1:
                owner = t
        (owner.setdefault("calls", []) if owner else stray).append(c)
    for t in turns:
        t["spend"] = total(t.get("calls", []))
    OUT.mkdir(exist_ok=True)
    with (OUT / f"{stamp}.jsonl").open("w") as f:
        for t in turns:
            f.write(json.dumps(t) + "\n")
        for c in stray:
            f.write(json.dumps({"unpaired_spend": c}) + "\n")

    silent = [t for t in turns if not t["spend"]["calls"]]
    md = [f"# Testbench modes, run {stamp}", "",
          f"Asked as `{email}`.  Costs are the gateway's spend rows; a turn's are the rows that started "
          "between its question and the next.", ""]
    if silent or stray:
        md += [f"**{len(silent)} turns have no spend row and {len(stray)} rows have no turn.**  "
               "The .jsonl has them.", ""]
    md += ["| Mode | Id | Turn | Question | Calls | Searches | Pages | Tool chars | Input | Cached | Output | Reasoning | Cost | Answer |",
           "|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for t in turns:
        sp = t["spend"]
        ans = (t["answer"] or "(nothing)").replace("\n", " ").replace("|", "\\|")
        md.append(f"| {t['label']} | {t['id']} | {t['turn_in_chat']} | {t['question'][:60]} | {sp['calls']} | "
                  f"{t['searches']} | {t['pages']} | {t['tool_chars']:,} | {sp['input']:,} | {sp['cached']:,} | "
                  f"{sp['output']:,} | {sp['reasoning']:,} | ${sp['usd']:.5f} | {ans[:120]} |")
    md += ["", "| Mode | Turns | Calls | Input | Output | Cost | Per turn | Edu for the same |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    summary = []
    for mode in modes:
        ts = [t for t in turns if t["mode"] == mode]
        sm = {k: sum(t["spend"][k] for t in ts) for k in (*SUMMED, "calls")}
        e = edu.get(mode)
        line = (f"| {by_name[mode]['label']} | {len(ts)} | {sm['calls']} | {sm['input']:,} | {sm['output']:,} | "
                f"${sm['usd']:.4f} | ${sm['usd'] / max(len(ts), 1):.5f} | "
                f"{'$%.2f' % (e * len(ts)) if e is not None else 'n/a'} |")
        md.append(line)
        summary.append(line)
    (OUT / f"{stamp}.md").write_text("\n".join(md) + "\n")
    print("\n" + "\n".join(md[-(len(modes) + 2):]))
    print(f"\n  -> {OUT / (stamp + '.md')}")
    return 0 if not (silent or stray) else 1


if __name__ == "__main__":
    sys.exit(main())
