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

**Who asks.**  Each run makes one LibreChat user document in the testbench's
Mongo, with an address on the reserved .invalid TLD, no password and no
identity-provider link, so nobody can sign in as it.  The chat is reached
with a JWT minted inside the testbench container from that container's own
secret, so no credential leaves the container or is printed.  The address is
new each run (bench-<run>@testbench.invalid), so a run's spend rows are
exactly the rows with that end_user, apart from everyone else's.  At the end
the user, its chats and its messages are deleted (--keep leaves them).  The
spend rows stay: they are the result.

**Which modes.**  Instant, Thinking and Pro only.  The pricing and math modes
carry tool schemas and call tools, so their turns aren't comparable, and the
run refuses them.

**What it writes.**  bench/results/<run>.jsonl, one line per turn: the mode,
the question, the answer the person would see, and the turn's spend row
(tokens, cached, reasoning, dollars).  bench/results/<run>.md is the same as a
table, with what Edu would charge for the same messages.  Nothing in either
is secret; results/ is ignored by git.
"""
import argparse
import json
import pathlib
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
MODES = ["instant", "thinking", "pro"]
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
    """The next assistant message in the chat: what the person sees, never the thinking."""
    q = ("JSON.stringify(db.messages.find({conversationId:%s,isCreatedByUser:false},"
         "{text:1,content:1,messageId:1,error:1,_id:0}).sort({createdAt:1}).toArray()"
         ".map(function(m){return {messageId:m.messageId, error:!!m.error, text:"
         "(m.content||[]).filter(function(c){return c.type==='text'})"
         ".map(function(c){return (c.text && c.text.value) || c.text || ''})"
         ".join('\\n').trim() || m.text || ''};}))" % json.dumps(convo))
    deadline = time.time() + timeout
    while time.time() < deadline:
        msgs = json.loads(box.mongo_eval(q))
        if len(msgs) > after:
            return msgs[after]
        time.sleep(3)
    return {"messageId": None, "text": "", "error": True, "timed_out": timeout}


# ---- the meter -----------------------------------------------------------------

def rows(box: Box, email: str) -> list[dict]:
    q = ("SELECT coalesce(json_agg(r ORDER BY r.start), '[]') FROM ("
         "SELECT request_id, \"startTime\" AS start, model_group, model, prompt_tokens, "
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
    return {"request_id": row["request_id"], "model_group": row["model_group"],
            "input": row["prompt_tokens"],
            "cached": dig(u, "prompt_tokens_details.cached_tokens", "input_tokens_details.cached_tokens"),
            "output": row["completion_tokens"],
            "reasoning": dig(u, "completion_tokens_details.reasoning_tokens",
                             "output_tokens_details.reasoning_tokens"),
            "usd": float(row["spend"] or 0)}


# ---- the run ---------------------------------------------------------------------

def questions(path: str | None) -> list[str]:
    if not path:
        return QUESTIONS
    out = []
    for line in pathlib.Path(path).read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line)["prompt"] if line.startswith("{") else line)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--modes", default=",".join(MODES), help="comma-separated, from instant, thinking, pro")
    ap.add_argument("--questions", help="a file of questions: plain lines, or {\"id\", \"prompt\"} per line")
    ap.add_argument("--one-chat", action="store_true",
                    help="ask a mode's questions in one chat, as one person would; default is a fresh chat each")
    ap.add_argument("--timeout", type=int, default=300, help="seconds to wait for each answer")
    ap.add_argument("--keep", action="store_true", help="leave the user and its chats in the testbench's Mongo")
    ap.add_argument("--testbench", help="container name, if not found by its compose label")
    ap.add_argument("--testbench-mongo", help="container name, if not found by its compose label")
    ap.add_argument("--litellm-db", help="container name, if not found by its compose label")
    a = ap.parse_args()

    modes = [m.strip() for m in a.modes.split(",") if m.strip()]
    bad = [m for m in modes if m not in MODES]
    if bad:
        sys.exit(f"--modes takes only {', '.join(MODES)}; not {', '.join(bad)}")
    asks = questions(a.questions)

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
            convo = parent = None
            for i, text in enumerate(asks):
                if not a.one_chat:
                    convo = parent = None
                payload = dict(user=uid, endpoint=s["endpoint"], spec=mode, text=text,
                               conversationId=convo, parentMessageId=parent)
                started = say(box, **payload)
                tries = 0
                while (started.get("status") == 500 and HANDOFF in (started.get("body") or "")
                       and tries < 3):
                    tries += 1
                    time.sleep(20)
                    started = say(box, **payload)
                body = started.get("body") or ""
                if started.get("status") != 200 or "event: error" in body:
                    sys.exit(f"the chat refused the turn ({mode}, question {i + 1}, status "
                             f"{started.get('status')}):\n  {body.strip()[:400]}")
                convo = json.loads(body)["conversationId"]
                got = reply(box, convo, i if a.one_chat else 0, a.timeout)
                parent = got.get("messageId")
                turns.append({"mode": mode, "label": s["label"], "model": s["model"], "effort": s["effort"],
                              "q": i + 1, "question": text, "conversationId": convo,
                              "answer": got.get("text", ""), "error": got.get("error", False),
                              **({"timed_out": got["timed_out"]} if got.get("timed_out") else {}),
                              **({"handoff_retries": tries} if tries else {})})
                print(f"    {i + 1}. {text}  ->  {(got.get('text') or '(nothing)')[:90]!r}", flush=True)
                if a.one_chat and not parent:
                    break

        # The gateway writes spend rows in batches; wait for one per turn.
        print("  waiting for the spend rows ...", flush=True)
        deadline = time.time() + 180
        got_rows = rows(box, email)
        while len(got_rows) < len(turns) and time.time() < deadline:
            time.sleep(10)
            got_rows = rows(box, email)
    finally:
        if a.keep:
            print(f"  kept the user {uid} and its chats (--keep)")
        else:
            print(f"  deleted from the testbench's Mongo: {drop_user(box, uid)}")

    # No tools and no titles, so a turn is one model call, in order.  If the
    # counts disagree, the rows are written unpaired rather than guessed at.
    paired = len(got_rows) == len(turns)
    if paired:
        for t, r in zip(turns, got_rows):
            t["spend"] = meter(r)
    OUT.mkdir(exist_ok=True)
    with (OUT / f"{stamp}.jsonl").open("w") as f:
        for t in turns:
            f.write(json.dumps(t) + "\n")
        if not paired:
            for r in got_rows:
                f.write(json.dumps({"unpaired_spend": meter(r)}) + "\n")

    md = [f"# Testbench modes, run {stamp}", "",
          f"Asked as `{email}`; {'one chat per mode' if a.one_chat else 'a fresh chat per question'}.  "
          "Costs are the gateway's spend rows.", ""]
    if not paired:
        md += [f"**{len(got_rows)} spend rows for {len(turns)} turns, so they aren't paired.**  "
               "They're in the .jsonl as `unpaired_spend`.", ""]
    md += ["| Mode | # | Question | Input | Cached | Output | Reasoning | Cost | Answer |",
           "|---|---|---|---:|---:|---:|---:|---:|---|"]
    for t in turns:
        sp = t.get("spend") or {}
        ans = (t["answer"] or "(nothing)").replace("\n", " ").replace("|", "\\|")
        md.append(f"| {t['label']} | {t['q']} | {t['question']} | {sp.get('input', '')} | {sp.get('cached', '')} | "
                  f"{sp.get('output', '')} | {sp.get('reasoning', '')} | "
                  f"{'$%.6f' % sp['usd'] if sp else ''} | {ans[:160]} |")
    md += ["", "| Mode | Turns | Cost | Per turn | Edu for the same |", "|---|---:|---:|---:|---:|"]
    for mode in modes:
        ts = [t for t in turns if t["mode"] == mode]
        cost = sum((t.get("spend") or {}).get("usd", 0) for t in ts)
        e = edu.get(mode)
        md.append(f"| {by_name[mode]['label']} | {len(ts)} | ${cost:.4f} | ${cost / max(len(ts), 1):.6f} | "
                  f"{'$%.2f' % (e * len(ts)) if e is not None else 'n/a'} |")
    (OUT / f"{stamp}.md").write_text("\n".join(md) + "\n")
    print("\n" + "\n".join(md[-(len(modes) + 2):]))
    print(f"\n  -> {OUT / (stamp + '.md')}")
    return 0 if paired else 1


if __name__ == "__main__":
    sys.exit(main())
