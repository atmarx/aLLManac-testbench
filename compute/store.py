"""The script store: each run_python program, kept a week for the person it ran for.

The compute server saves every program here before it runs it, under a random
id, with the person it ran for, and the tool's answer links to it in the hub.
A JupyterHub service (never the person's own pod) reads it back by id for the
person signed in to the hub, and the hub writes it into their home as a file.
Nothing here runs a program.

It lives in its own container, not the compute server's, so the compute server
keeps its one internal network and gains no listener.  This container is on
that network, so the compute server can write, and on the box's default one,
so the edge can bring the hub in.

Two secrets, one for each side:
- STORE_WRITE_SECRET: the compute server's, to `PUT /script`.  It can't read.
- STORE_READ_SECRET: the hub service's, to `GET /script/<id>`.  It can't write.

A read names the owner it's asking for (`X-Script-Owner`), and the store
answers only when it matches the one the program was saved for.  A wrong owner,
an unknown id and an expired one all get the same 404.  The owner travels in a
header, never in the URL, so no access log on the way records it.

What a program holds is whatever the person pasted into it, so the store logs
counts, never an id, an owner or a line of code.

Standard library only.
"""

import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIR = os.environ.get("STORE_DIR", "/data")
PORT = int(os.environ.get("STORE_PORT", "8080"))
KEEP_SECONDS = int(os.environ.get("STORE_KEEP_DAYS", "7")) * 86400
BYTES_MAX = int(os.environ.get("STORE_BYTES_MAX", str(512 * 1024 * 1024)))
CODE_MAX = 100_000           # the compute server's own cap (sandbox.CODE_MAX)
BODY_MAX = CODE_MAX * 2 + 4096
SWEEP_SECONDS = 3600

ID_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
OWNER_RE = re.compile(r"^[^@\s/]{1,200}@[^@\s/]{1,200}$")
SLUG_RE = re.compile(r"^[a-z0-9-]{1,40}$")

_lock = threading.Lock()
_counts = {"stored": 0, "served": 0, "refused": 0}


def log(*parts):
    sys.stdout.write(" ".join(str(p) for p in parts) + "\n")
    sys.stdout.flush()


def secret(name):
    """A secret from the environment.  Under 32 characters is no secret, and
    that side is refused outright: unset never means open."""
    v = os.environ.get(name, "")
    return v if len(v) >= 32 else None


def owner_of(value):
    v = (value or "").strip().lower()
    return v if OWNER_RE.match(v) else None


def _path(sid):
    return os.path.join(DIR, sid + ".json")


def save(owner, code, slug):
    """Store one program; return its id."""
    sid = secrets.token_urlsafe(16)          # 22 characters
    rec = {"owner": owner, "code": code, "slug": slug, "created": int(time.time())}
    tmp = _path(sid) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, _path(sid))
    return sid


def load(sid, owner):
    """The record for `sid` if `owner` owns it and it hasn't expired; else None."""
    if not ID_RE.match(sid or ""):
        return None
    try:
        with open(_path(sid)) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if time.time() - rec.get("created", 0) > KEEP_SECONDS:
        return None
    if not hmac.compare_digest(rec.get("owner", "").encode(), owner.encode()):
        return None
    return rec


def sweep():
    """Expired programs out, then the oldest until the store fits BYTES_MAX."""
    now = time.time()
    files = []
    try:
        names = os.listdir(DIR)
    except OSError:
        return
    for name in names:
        p = os.path.join(DIR, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        # The file's own time stands in for `created`: it is written once.
        if (name.endswith(".tmp") and now - st.st_mtime > 60) or now - st.st_mtime > KEEP_SECONDS:
            _unlink(p)
        elif name.endswith(".json"):
            files.append((st.st_mtime, st.st_size, p))
    total = sum(s for _, s, _ in files)
    for _, size, p in sorted(files):
        if total <= BYTES_MAX:
            break
        _unlink(p)
        total -= size


def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass


def _count(what):
    with _lock:
        _counts[what] += 1


class Handler(BaseHTTPRequestHandler):
    server_version = "script-store"
    sys_version = ""

    def log_message(self, *args):           # no access log: a path holds an id
        pass

    def _send(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self, name):
        want = secret(name)
        got = self.headers.get("Authorization", "")
        if not want or not got.startswith("Bearer "):
            return False
        return hmac.compare_digest(got[7:].encode(), want.encode())

    def do_GET(self):
        if self.path == "/health":
            ok = os.access(DIR, os.W_OK)
            body = {"status": "ok" if ok else "no-dir", "write": bool(secret("STORE_WRITE_SECRET")),
                    "read": bool(secret("STORE_READ_SECRET")), "keep_days": KEEP_SECONDS // 86400}
            return self._send(200 if ok else 503, body)
        m = re.fullmatch(r"/script/([^/?]+)", self.path)
        if not m:
            return self._send(404)
        if not self._authorized("STORE_READ_SECRET"):
            _count("refused")
            return self._send(401)
        owner = owner_of(self.headers.get("X-Script-Owner"))
        rec = load(m.group(1), owner) if owner else None
        if not rec:
            _count("refused")
            return self._send(404)
        _count("served")
        self._send(200, {"code": rec["code"], "slug": rec["slug"], "created": rec["created"]})

    def do_PUT(self):
        if self.path != "/script":
            return self._send(404)
        if not self._authorized("STORE_WRITE_SECRET"):
            _count("refused")
            return self._send(401)
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if not 0 < n <= BODY_MAX:
            return self._send(413)
        try:
            body = json.loads(self.rfile.read(n))
            owner, code, slug = owner_of(body.get("owner")), body.get("code"), body.get("slug")
        except (ValueError, AttributeError):
            return self._send(400)
        if not owner or not isinstance(code, str) or len(code.encode()) > CODE_MAX \
                or not isinstance(slug, str) or not SLUG_RE.match(slug):
            return self._send(400)
        sid = save(owner, code, slug)
        _count("stored")
        self._send(201, {"id": sid})


def sweeper():
    while True:
        time.sleep(SWEEP_SECONDS)
        sweep()
        with _lock:
            log("store:", " ".join(f"{k}={v}" for k, v in _counts.items()), "in the last hour")
            for k in _counts:
                _counts[k] = 0


def main():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    sweep()
    for name in ("STORE_WRITE_SECRET", "STORE_READ_SECRET"):
        if not secret(name):
            log(f"store: {name} is unset or under 32 characters; that side refuses every call")
    threading.Thread(target=sweeper, daemon=True).start()
    log(f"store: keeping programs {KEEP_SECONDS // 86400} days in {DIR}, on {PORT}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
