"""The testbench's compute service: one tool, run_python, for the maths-and-graphs mode.

The model writes Python; a sealed, throwaway worker runs it (sandbox.py); what
it printed comes back as text, and each figure it left open as a PNG.  The
packages are fixed (requirements.txt), there is no pip, no network, and
nothing a call does outlives it.

On a box that keeps programs for the hub (COMPUTE_STORE_URL, COMPUTE_HUB_URL
and COMPUTE_STORE_SECRET all set), this process, never a worker, saves each
program to the script store (store.py) for the person the chat names, and the
answer carries a link that opens it in JupyterHub.  The secret is taken out of
the environment before the fork server exists, so no worker inherits it.

Order matters at start: this process makes itself non-dumpable, asks the
kernel's Landlock ABI, and forks the fork server while it still has one
thread.  Only then does it import fastmcp and listen.  A kernel without
Landlock (or below COMPUTE_LANDLOCK_MIN_ABI) reads red: /health answers 503
and every call is refused, rather than a green container that can't run code.
"""

import json
import os
import re
import signal
import sys
import threading
import urllib.request

import sandbox

FORKS = None
LANDLOCK = 0
STORE = None      # {"url", "secret", "hub"} on a box that keeps programs; set in start()
SLUG_MAX = 40
STORE_DAYS = 7    # the store's own STORE_KEEP_DAYS; the answer says it
SLOTS = threading.BoundedSemaphore(int(os.environ.get("COMPUTE_WORKERS", "2")))
BUSY_WAIT = 10.0

DESCRIPTION = (
    "Runs a short Python program and returns what it printed, plus every matplotlib figure "
    "it left open, as an image.  numpy, scipy, sympy and matplotlib are installed; nothing "
    "else can be installed, and there is no network.  Each call starts fresh: no variables, "
    "files or imports carry over from an earlier call, so send the whole program each time.  "
    f"A call stops after {sandbox.CPU_SECONDS} seconds of computing or {sandbox.WALL_SECONDS} "
    f"seconds in all, and has {sandbox.MEMORY_MIB} MB of memory.  Print the numbers you want "
    "to report; draw with matplotlib and don't call savefig or show, the figures are "
    f"collected for you (up to {sandbox.FIGURES_MAX}).  With each figure, also print the "
    "numbers it shows (axis ranges, extremes, roots, crossings): you see a figure only in "
    "the turn that drew it, and on later turns the printed text is all you have of it."
)

# First in the schema, because the chat reads the first argument named intent
# as the call's label.  A call without it still runs.
INTENT = ("A few plain words, for the person watching, on what this run does, "
          "such as \"Plotting the ball's path\" or \"Solving for the landing time\".")


def _reason(status):
    """Words for a worker that ended without an answer."""
    code = os.waitstatus_to_exitcode(status)
    if code == -signal.SIGXCPU:
        return (f"The program used its {sandbox.CPU_SECONDS} seconds of computing time "
                "and was stopped.")
    return "The program ended without a result this tool can return."


def execute(code: str):
    """Run `code`; return the checked answer, or raise ValueError with words for the reader."""
    if LANDLOCK < sandbox.LANDLOCK_MIN or FORKS is None:
        raise ValueError("This tool can't run code on this server: its sandbox isn't available.")
    data = code.encode("utf-8")
    if len(data) > sandbox.CODE_MAX:
        raise ValueError(f"The program is {len(data) // 1000} KB; this tool takes up to "
                         f"{sandbox.CODE_MAX // 1000} KB.")
    if not SLOTS.acquire(timeout=BUSY_WAIT):
        raise ValueError("Every slot is busy running someone's program.  Try again in a moment.")
    try:
        out, _err, status = sandbox.run(FORKS, data)
    except sandbox.TooSlow:
        raise ValueError(f"The program ran past {sandbox.WALL_SECONDS} seconds and was stopped.") from None
    except sandbox.TooMuch:
        raise ValueError("The program's output was too large to return.") from None
    except OSError:
        raise ValueError("Every slot is busy running someone's program.  Try again in a moment.") from None
    finally:
        SLOTS.release()
    answer = sandbox.checked(out) if out else None
    if answer is None:
        raise ValueError(_reason(status))
    if "refused" in answer:
        raise ValueError(f"The program is too long; this tool takes up to {sandbox.CODE_MAX // 1000} KB.")
    return answer


def store_config():
    """The script store's settings, taken out of the environment: None unless
    all three are set.  Called before the fork server starts."""
    url = os.environ.pop("COMPUTE_STORE_URL", "").strip().rstrip("/")
    key = os.environ.pop("COMPUTE_STORE_SECRET", "").strip()
    hub = os.environ.pop("COMPUTE_HUB_URL", "").strip().rstrip("/")
    if not (url and key and hub):
        return None
    if len(key) < 32 or not re.match(r"^https?://", url) or not re.match(r"^https?://", hub):
        sys.stderr.write("compute: the script store is set up wrong (a secret under 32 "
                         "characters, or an address that isn't http(s)); keeping nothing\n")
        return None
    return {"url": url, "secret": key, "hub": hub}


def slug(intent):
    """A file name's worth of the intent: "Plotting the ball's path" ->
    "plotting-the-balls-path"."""
    s = re.sub(r"[^a-z0-9]+", "-", (intent or "").lower().replace("'", "")).strip("-")
    return s[:SLUG_MAX].rstrip("-") or "program"


def keep(code, intent, owner):
    """Save the program for `owner`; the hub link, or None.  Never in the way
    of the run: a store that's down or slow means no link, not no answer."""
    if not STORE or not owner or len(code.encode("utf-8")) > sandbox.CODE_MAX:
        return None
    body = json.dumps({"owner": owner, "code": code, "slug": slug(intent)}).encode()
    req = urllib.request.Request(STORE["url"] + "/script", data=body, method="PUT", headers={
        "Authorization": "Bearer " + STORE["secret"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            sid = json.load(r).get("id", "")
    except Exception:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{22}", sid or ""):
        return None
    return f"{STORE['hub']}/hub/user-redirect/from-chat?id={sid}"


def link_words(link):
    return (f"[Saved for {STORE_DAYS} days.  This link opens the program in the person's "
            f"JupyterHub as a file, without running it: {link}]")



def words(answer):
    """The text block the reader's model gets."""
    parts = [answer["text"].rstrip("\n") or "(The program printed nothing.)"]
    if answer["cut"]:
        parts.append(f"[Output cut at {sandbox.TEXT_MAX // 1024} KB.]")
    if answer["error"]:
        parts.append("The program stopped with an error:\n" + answer["error"].rstrip("\n"))
    if answer["figures"]:
        n = len(answer["figures"])
        parts.append(f"[{n} figure{'s' if n != 1 else ''} attached.]")
    if answer["dropped"]:
        parts.append(f"[{answer['dropped']} more figure{'s' if answer['dropped'] != 1 else ''} "
                     f"left out: over {sandbox.FIGURES_MAX}, or too large.]")
    return "\n\n".join(parts)


def owner_of(value):
    """The person the chat says it's asking for (X-User-Email), or None.
    Only the chat reaches this server (an internal network), so the header is
    the chat's word; it is never taken from a tool argument."""
    v = (value or "").strip().lower()
    return v if re.fullmatch(r"[^@\s/]{1,200}@[^@\s/]{1,200}", v) else None


def headers():
    """The request's headers (a function, so a test can stand in for the chat)."""
    from fastmcp.server.dependencies import get_http_headers
    return get_http_headers()


def build():
    """The MCP server.  Imported here, after the fork server exists."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.tools.tool import ToolResult
    from mcp.types import ImageContent, TextContent
    import base64
    from typing import Annotated
    from pydantic import Field
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    mcp = FastMCP("testbench-compute", mask_error_details=True)

    @mcp.tool(description=DESCRIPTION, annotations={
        "readOnlyHint": True, "destructiveHint": False, "idempotentHint": False,
        "openWorldHint": False})
    def run_python(
        intent: Annotated[str, Field(description=INTENT)] = "",
        *,
        code: Annotated[str, Field(description="The whole Python program to run.")],
    ) -> ToolResult:
        # intent is for the person watching: the chat shows it as the call's
        # label in place of "Ran run_python".  It's never run or returned; on
        # a box that keeps programs it names the saved file.
        link = keep(code, intent, owner_of(headers().get("x-user-email"))) if STORE else None
        try:
            answer = execute(code)
        except ValueError as e:
            raise ToolError(str(e) + ("\n\n" + link_words(link) if link else "")) from None
        text = words(answer) + ("\n\n" + link_words(link) if link else "")
        content = [TextContent(type="text", text=text)]
        content += [ImageContent(type="image", mimeType="image/png",
                                 data=base64.b64encode(p).decode("ascii"))
                    for p in answer["figures"]]
        return ToolResult(content=content)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        ok = LANDLOCK >= sandbox.LANDLOCK_MIN and FORKS is not None
        body = {"status": "ok" if ok else "no-landlock", "landlock": LANDLOCK,
                "landlock_min": sandbox.LANDLOCK_MIN}
        return JSONResponse(body, status_code=200 if ok else 503)

    return mcp


def watch_forks(pid):
    """A server whose fork server is gone can't run anything: exit, and let
    the container restart whole."""
    os.waitpid(pid, 0)
    sys.stderr.write("compute: the fork server ended; exiting\n")
    os._exit(70)


def start():
    global FORKS, LANDLOCK, STORE
    sandbox.nodump()
    STORE = store_config()      # before the fork server: no worker inherits the secret
    LANDLOCK = sandbox.landlock_abi()
    if LANDLOCK >= sandbox.LANDLOCK_MIN:
        FORKS = sandbox.ForkServer.start()
        threading.Thread(target=watch_forks, args=(FORKS.pid,), daemon=True).start()
    sys.stderr.write(f"compute: Landlock ABI {LANDLOCK} (need {sandbox.LANDLOCK_MIN})"
                     f"{'' if FORKS else '; no fork server, every call is refused'}"
                     f"{'; keeping programs for the hub' if STORE else ''}\n")
    return build()


if __name__ == "__main__":
    start().run(transport="http", host="0.0.0.0", port=8080)
