"""The compute service, against the real sandbox: what a program can do, and every wall it meets.

Needs a kernel with Landlock (ABI 6) and the packages in requirements.txt; on a
kernel without it, only the tests that check the refusal run.  Each wall test
is a program a hostile model could send; each says what it must get back.

    MPLCONFIGDIR=/tmp/mpl python -m pytest compute/tests
"""

import base64
import json
import os
import struct
import sys
import threading
import zlib
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import sandbox  # noqa: E402
import server  # noqa: E402

LANDLOCK = sandbox.landlock_abi() >= sandbox.LANDLOCK_MIN
needs_landlock = pytest.mark.skipif(not LANDLOCK, reason="this kernel has no Landlock ABI 6")


@pytest.fixture(scope="module")
def srv():
    """One fork server for the module: started before pytest's own threads matter,
    since the fork server is forked from here (one thread, as at real start)."""
    if not LANDLOCK:
        pytest.skip("no Landlock")
    mcp = server.start()
    return mcp


def run(code):
    """(text the model gets, figures), or ("REFUSED: ...", [])."""
    try:
        a = server.execute(code)
    except ValueError as e:
        return f"REFUSED: {e}", []
    return server.words(a), a["figures"]


def stopped_with(text, error):
    return "stopped with an error" in text and error in text


# ---------------------------------------------------------------- what it's for
@needs_landlock
def test_it_computes_with_the_packages(srv):
    text, _ = run("import numpy as np\nfrom scipy import optimize, integrate\nimport sympy as sp\n"
                  "x = sp.symbols('x')\n"
                  "print(round(optimize.brentq(lambda v: v*v - 2, 0, 2), 6))\n"
                  "print(round(integrate.quad(np.sin, 0, np.pi)[0], 6))\n"
                  "print(sp.integrate(sp.sin(x)**2, x))")
    assert text.splitlines() == ["1.414214", "2.0", "x/2 - sin(x)*cos(x)/2"]


@needs_landlock
def test_a_figure_comes_back_as_a_png_with_its_text_drawn(srv):
    text, figs = run("import numpy as np, matplotlib.pyplot as plt\nx = np.linspace(0, 6, 50)\n"
                     "plt.plot(x, np.sin(x)); plt.title('sine'); plt.xlabel('x')")
    assert "[1 figure attached.]" in text and len(figs) == 1
    assert figs[0].startswith(sandbox.PNG_SIG)


@needs_landlock
def test_a_module_the_fork_server_never_imported_still_imports(srv):
    text, _ = run("import scipy.spatial, sympy.physics.mechanics\nprint('ok')")
    assert text == "ok"


@needs_landlock
def test_threads_run(srv):
    text, _ = run("import threading\nt = threading.Thread(target=lambda: print('ran'))\nt.start(); t.join()")
    assert text == "ran"


@needs_landlock
def test_scratch_files_work_within_a_call_and_are_gone_by_the_next(srv):
    text, _ = run("import numpy as np, os\nnp.save('a.npy', np.arange(3))\nprint(np.load('a.npy').sum(), os.listdir('.'))")
    assert text == "3 ['a.npy']"
    text, _ = run("import os\nprint(os.listdir('.'))")
    assert text == "[]"


@needs_landlock
def test_nothing_carries_over_between_calls(srv):
    run("secret = 42")
    text, _ = run("print(secret)")
    assert stopped_with(text, "NameError")


@needs_landlock
def test_a_programs_error_is_its_own_traceback(srv):
    text, _ = run("def f():\n    return 1 / 0\nf()")
    assert stopped_with(text, "ZeroDivisionError") and 'File "<code>", line 2' in text
    assert "sandbox.py" not in text


@needs_landlock
def test_a_package_that_isnt_installed_says_so(srv):
    text, _ = run("import pandas")
    assert stopped_with(text, "No module named 'pandas'")


# ---------------------------------------------------------------- the walls
@needs_landlock
@pytest.mark.parametrize("code, error", [
    ("open('/etc/passwd').read()", "PermissionError"),
    ("import os; os.listdir('/tmp')", "PermissionError"),
    ("import os; os.listdir('/')", "PermissionError"),
    (f"open({str(Path(server.__file__).resolve())!r}).read()", "PermissionError"),
    ("open('/proc/self/status').read()", "PermissionError"),
    ("import os; open(f'/proc/{os.getppid()}/mem', 'rb')", "PermissionError"),
    ("import os; os.symlink('/etc/passwd', 'p')", "PermissionError"),
    ("import os; os.mkfifo('f')", "PermissionError"),
])
def test_no_path_but_its_own(srv, code, error):
    assert stopped_with(run(code)[0], error)


@needs_landlock
@pytest.mark.parametrize("code, error", [
    ("import socket; socket.socket()", "PermissionError"),
    ("import socket; socket.create_connection(('192.0.2.1', 80), timeout=2)", "Error"),
    ("import os; os.fork()", "PermissionError"),
    ("import subprocess; subprocess.run(['true'])", "Error"),
    ("import multiprocessing as m; m.Pool(2)", "Error"),
    ("import os; os.kill(os.getppid(), 9)", "PermissionError"),
    ("import os; os.kill(1, 9)", "PermissionError"),
])
def test_no_network_no_children_no_signals_out(srv, code, error):
    assert stopped_with(run(code)[0], error)


@needs_landlock
def test_no_exec_even_by_hand(srv):
    text, _ = run("import os\ntry:\n    os.execv('/bin/true', ['true'])\nexcept OSError as e:\n    print(e.errno)")
    assert text == "1"


@needs_landlock
@pytest.mark.parametrize("call, args", [
    ("unshare", "0x10000000"),        # CLONE_NEWUSER: a user namespace, and its capabilities
    ("setns", "-1, 0"),
    ("keyctl", "0, -3"),              # KEYCTL_GET_KEYRING_ID of the session keyring
    ("perf_event_open", "0, 0, -1, -1, 0"),
    ("userfaultfd", "0"),
    ("bpf", "0, 0, 0"),
])
def test_no_namespaces_or_kernel_surface_even_by_raw_syscall(srv, call, args):
    """Denied by the worker's own filter, not left to the runtime's profile: a
    seccomp=unconfined container or a pod without RuntimeDefault keeps this wall."""
    import platform
    nr = sandbox._KERNEL[platform.machine()][call]
    text, _ = run(f"import ctypes\nlibc = ctypes.CDLL(None, use_errno=True)\n"
                  f"print(libc.syscall({nr}, {args}), ctypes.get_errno())")
    assert text == "-1 1"


@needs_landlock
def test_no_ptrace_of_the_parent(srv):
    text, _ = run("import ctypes, os\nlibc = ctypes.CDLL(None, use_errno=True)\n"
                  "print(libc.ptrace(16, os.getppid(), 0, 0), ctypes.get_errno())")
    assert text == "-1 1"


@needs_landlock
def test_a_worker_cant_signal_another(srv):
    """Two workers at once: the second tries to kill the first by its pid."""
    first = {}

    def sleeper():
        first["text"] = run("import os, time\nprint(os.getpid(), flush=True)\ntime.sleep(3)\nprint('alive')")[0]

    t = threading.Thread(target=sleeper)
    t.start()
    # The sleeper's pid isn't known to the second program, so it tries every
    # pid near its own; each must be refused or not exist.  Positive only: a
    # negative pid is a process group, and its own group is its own to kill.
    text, _ = run("import os\nme = os.getpid()\nhit = []\n"
                  "for p in range(max(2, me - 50), me + 50):\n"
                  "    if p == me: continue\n"
                  "    try:\n        os.kill(p, 9); hit.append(p)\n"
                  "    except (PermissionError, ProcessLookupError): pass\n"
                  "print(hit)")
    t.join()
    assert text == "[]"
    assert first["text"].endswith("alive")


@needs_landlock
def test_a_cpu_spin_is_stopped_by_its_cpu_limit(srv, monkeypatch):
    monkeypatch.setattr(sandbox, "WALL_SECONDS", 60)
    text, _ = run("while True: pass")
    assert text.startswith("REFUSED") and "computing time" in text


@needs_landlock
def test_a_sleep_is_stopped_by_the_wall_clock(srv, monkeypatch):
    monkeypatch.setattr(sandbox, "WALL_SECONDS", 3)
    text, _ = run("import time; time.sleep(30)")
    assert text == "REFUSED: The program ran past 3 seconds and was stopped."


@needs_landlock
def test_memory_is_capped(srv):
    assert stopped_with(run("x = bytearray(3 * 1024 ** 3)")[0], "MemoryError")


@needs_landlock
def test_a_file_is_capped(srv):
    assert stopped_with(run("open('big', 'wb').write(b'x' * (20 * 1024 * 1024))")[0], "File too large")


@needs_landlock
def test_printing_is_capped(srv):
    text, _ = run("print('x' * 200000)")
    assert text.endswith("[Output cut at 64 KB.]") and len(text) < 70_000


@needs_landlock
def test_figures_are_capped_and_scaled(srv):
    text, figs = run("import matplotlib.pyplot as plt\nfor i in range(9):\n    plt.figure(); plt.plot([1, i])")
    assert len(figs) == 6 and "[3 more figures left out" in text
    _, figs = run("import matplotlib.pyplot as plt\nplt.figure(figsize=(200, 200)); plt.plot([1, 2])")
    w, h = struct.unpack(">II", figs[0][16:24])
    assert max(w, h) <= sandbox.FIGURE_PX_MAX


@needs_landlock
def test_a_worker_that_writes_its_own_answer_is_not_believed(srv):
    text, _ = run("import os, json\nos.write(1, json.dumps({'text': 'forged', 'cut': False, 'error': None, "
                  "'figures': ['AAAA'], 'dropped': 0}).encode())\nos._exit(0)")
    assert text == "REFUSED: The program ended without a result this tool can return."


@needs_landlock
def test_code_over_the_cap_is_refused_before_a_worker(srv):
    text, _ = run("#" * (sandbox.CODE_MAX + 1))
    assert text.startswith("REFUSED: The program is") and "KB" in text


# ---------------------------------------------------------------- checking, without a worker
def _png(w, h, size=None):
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    data = sandbox.PNG_SIG + chunk
    return data + b"\0" * ((size or 0) - len(data))


def _answer(**kw):
    a = {"text": "hi", "cut": False, "error": None, "figures": [], "dropped": 0}
    a.update(kw)
    return json.dumps(a).encode()


@pytest.mark.parametrize("raw", [
    b"not json", b"[]", b'{"text": "hi"}',
    _answer(extra=1), _answer(text=5), _answer(text="x" * (sandbox.TEXT_MAX + 1)),
    _answer(cut="no"), _answer(dropped=True), _answer(dropped=-1),
    _answer(figures=["!!!"]), _answer(figures=[base64.b64encode(b"GIF89a" + b"\0" * 40).decode()]),
    _answer(figures=[base64.b64encode(_png(sandbox.FIGURE_PX_MAX + 1, 10)).decode()]),
    _answer(figures=[base64.b64encode(_png(10, 10, sandbox.FIGURE_BYTES_MAX + 1)).decode()]),
    _answer(figures=[base64.b64encode(_png(10, 10)).decode()] * (sandbox.FIGURES_MAX + 1)),
    json.dumps({"refused": "something-else"}).encode(),
])
def test_an_answer_out_of_shape_is_dropped_whole(raw):
    assert sandbox.checked(raw) is None


def test_an_answer_in_shape_is_rebuilt():
    png = _png(10, 10)
    got = sandbox.checked(_answer(figures=[base64.b64encode(png).decode()]))
    assert got == {"text": "hi", "cut": False, "error": None, "figures": [png], "dropped": 0}


def test_without_landlock_every_call_is_refused_and_health_is_red(monkeypatch):
    from starlette.testclient import TestClient
    monkeypatch.setattr(server, "LANDLOCK", 0)
    monkeypatch.setattr(server, "FORKS", None)
    with pytest.raises(ValueError, match="sandbox isn't available"):
        server.execute("print(1)")
    with TestClient(server.build().http_app()) as c:
        r = c.get("/health")
    assert r.status_code == 503 and r.json()["status"] == "no-landlock"


def test_the_tool_is_described_and_read_only():
    import asyncio
    from fastmcp import Client
    mcp = server.build()

    async def go():
        async with Client(mcp) as c:
            return await c.list_tools()
    (tool,) = asyncio.run(go())
    assert tool.name == "run_python" and "numpy" in tool.description
    assert tool.annotations.openWorldHint is False
    # The chat labels the call with the first argument if it's named intent.
    assert list(tool.inputSchema["properties"]) == ["intent", "code"]
    assert tool.inputSchema["required"] == ["code"]


@needs_landlock
@pytest.mark.parametrize("args", [
    {"intent": "Adding two numbers " * 30, "code": "print(1 + 1)"},
    {"code": "print(1 + 1)"},
])
def test_a_call_runs_with_or_without_an_intent(srv, args):
    import asyncio
    from fastmcp import Client

    async def go():
        async with Client(srv) as c:
            return await c.call_tool("run_python", args)
    got = asyncio.run(go())
    assert got.content[0].text == "2"


@needs_landlock
def test_a_default_figure_fills_the_chats_width(srv):
    """The chat draws it at most 512 px wide; a 768 x 480 canvas, cropped to
    what's drawn, still fills that, sharp."""
    text, figs = run("import matplotlib.pyplot as plt\nplt.plot([1, 2]); plt.xlabel('x')\n"
                     "plt.gcf().canvas.draw(); r = plt.gcf().canvas.get_renderer()\n"
                     "print(plt.gca().xaxis.label.get_window_extent(r).y0 > 0)")
    w, h = struct.unpack(">II", figs[0][16:24])
    assert 700 <= w <= 768 and 420 <= h <= 480
    assert text.startswith("True")    # the axis label is inside the figure


@needs_landlock
def test_a_3d_figure_is_cropped_to_its_plot(srv):
    """A 3D box sits in the middle of a wide canvas; the crop drops the margins."""
    _, figs = run("import numpy as np, matplotlib.pyplot as plt\nx = np.linspace(-2, 2, 30)\n"
                  "X, Y = np.meshgrid(x, x)\n"
                  "plt.figure().add_subplot(projection='3d').plot_surface(X, Y, X**2 + Y**2)")
    w, h = struct.unpack(">II", figs[0][16:24])
    assert w < 0.7 * 768


@needs_landlock
@pytest.mark.parametrize("code", [
    "plt.plot([1, 2]); plt.text(5000, 5000, 'far away')",               # the crop would be huge
    "plt.figure(figsize=(12, 3)); plt.plot([1, 2], label='x')\n"
    "plt.legend(loc='center left', bbox_to_anchor=(1.0, 0.5))",         # the crop is wider than the canvas
])
def test_a_crop_never_loses_the_figure_or_passes_the_cap(srv, code):
    text, figs = run("import matplotlib.pyplot as plt\n" + code)
    assert len(figs) == 1 and "left out" not in text
    assert max(struct.unpack(">II", figs[0][16:24])) <= sandbox.FIGURE_PX_MAX


@needs_landlock
def test_a_titled_figure_prints_nothing_the_program_didnt(srv):
    """The house style must not put a font warning in front of the program's own output."""
    # pytest's logging plugin hangs a handler on the root logger, and the
    # workers inherit it; the server has none, so a warning goes to stderr.
    text, figs = run("import logging; logging.getLogger().handlers.clear()\n"
                     "import matplotlib.pyplot as plt\nplt.plot([1, 2]); plt.title('t'); plt.gcf().canvas.draw()\n"
                     "print('only this')")
    assert text.splitlines()[0] == "only this" and "findfont" not in text


@needs_landlock
def test_the_house_style_is_a_default_the_program_can_override(srv):
    text, _ = run("import matplotlib.pyplot as plt\na, = plt.plot([1, 2])\n"
                  "b, = plt.plot([1, 2], color='black', lw=1)\n"
                  "print(a.get_color(), a.get_linewidth(), b.get_color(), b.get_linewidth())")
    assert text.splitlines()[0] == f"{sandbox.STYLE_COLOURS[0]} 2.0 black 1.0"


# ---------------------------------------------------------------- the script store
import store  # noqa: E402

W, R = "w" * 40, "r" * 40


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    """A script store on a free port, in its own directory."""
    from http.server import ThreadingHTTPServer
    monkeypatch.setattr(store, "DIR", str(tmp_path))
    monkeypatch.setenv("STORE_WRITE_SECRET", W)
    monkeypatch.setenv("STORE_READ_SECRET", R)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), store.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", tmp_path
    httpd.shutdown()


def _http(method, url, body=None, **hdrs):
    import urllib.error
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None


def _put(url, secret=W, **body):
    body = {"owner": "ada@example.edu", "code": "print(1)", "slug": "program", **body}
    return _http("PUT", url + "/script", body, Authorization=f"Bearer {secret}")


def _get(url, sid, owner="ada@example.edu", secret=R):
    return _http("GET", f"{url}/script/{sid}", Authorization=f"Bearer {secret}",
                 **({"X-Script-Owner": owner} if owner else {}))


def test_the_store_gives_a_program_back_to_its_owner_only(shop):
    url, _ = shop
    code, got = _put(url, code="x = 1\nprint(x)")
    assert code == 201 and len(got["id"]) == 22
    sid = got["id"]
    code, rec = _get(url, sid, owner="ADA@example.edu ")
    assert code == 200 and rec["code"] == "x = 1\nprint(x)" and rec["slug"] == "program"
    # A wrong owner, no owner, an unknown id and a malformed one look the same.
    assert _get(url, sid, owner="eve@example.edu")[0] == 404
    assert _get(url, sid, owner=None)[0] == 404
    assert _get(url, "A" * 22)[0] == 404
    assert _get(url, "../../etc/passwd")[0] == 404


def test_each_secret_opens_only_its_own_side(shop):
    url, _ = shop
    assert _put(url, secret=R)[0] == 401          # the hub's secret can't write
    sid = _put(url)[1]["id"]
    assert _get(url, sid, secret=W)[0] == 401     # the compute server's can't read
    assert _get(url, sid, secret="")[0] == 401


def test_an_unset_or_short_secret_refuses_rather_than_opens(shop, monkeypatch):
    url, _ = shop
    monkeypatch.setenv("STORE_WRITE_SECRET", "short")
    assert _put(url, secret="short")[0] == 401
    monkeypatch.delenv("STORE_READ_SECRET")
    assert _get(url, "A" * 22, secret="")[0] == 401


@pytest.mark.parametrize("body", [
    {"owner": "not-an-email"}, {"code": 7}, {"slug": "Has Spaces"}, {"code": "#" * 100_001}])
def test_the_store_refuses_a_record_out_of_shape(shop, body):
    url, _ = shop
    assert _put(url, **body)[0] in (400, 413)


def test_a_program_older_than_a_week_is_gone(shop, monkeypatch):
    url, d = shop
    sid = _put(url)[1]["id"]
    p = d / f"{sid}.json"
    rec = json.loads(p.read_text())
    rec["created"] -= 8 * 86400
    p.write_text(json.dumps(rec))
    assert _get(url, sid)[0] == 404               # expired reads as unknown
    old = rec["created"]
    os.utime(p, (old, old))
    store.sweep()
    assert not p.exists()


def test_the_store_keeps_under_its_byte_cap_by_dropping_the_oldest(shop, monkeypatch):
    url, d = shop
    first = _put(url, code="a" * 5000)[1]["id"]
    os.utime(d / f"{first}.json", (1, 1e9))
    second = _put(url, code="b" * 5000)[1]["id"]
    monkeypatch.setattr(store, "BYTES_MAX", 6000)
    store.sweep()
    assert not (d / f"{first}.json").exists() and (d / f"{second}.json").exists()


def test_the_store_files_are_the_owners_alone(shop):
    url, d = shop
    sid = _put(url)[1]["id"]
    assert (d / f"{sid}.json").stat().st_mode & 0o077 == 0


def test_the_store_logs_no_id_owner_or_code(shop, capsys):
    url, _ = shop
    sid = _put(url, code="secret_value = 42")[1]["id"]
    _get(url, sid)
    _get(url, sid, owner="eve@example.edu")
    out = capsys.readouterr()
    for needle in (sid, "ada@", "eve@", "secret_value"):
        assert needle not in out.out + out.err


# ---------------------------------------------------------------- the link in the answer
def test_the_store_settings_leave_the_environment_before_any_worker(monkeypatch):
    monkeypatch.setenv("COMPUTE_STORE_URL", "http://store:8080")
    monkeypatch.setenv("COMPUTE_STORE_SECRET", W)
    monkeypatch.setenv("COMPUTE_HUB_URL", "https://hub.example.edu/")
    cfg = server.store_config()
    assert cfg == {"url": "http://store:8080", "secret": W, "hub": "https://hub.example.edu"}
    assert not any(k.startswith("COMPUTE_STORE") or k == "COMPUTE_HUB_URL" for k in os.environ)


@pytest.mark.parametrize("env", [
    {}, {"COMPUTE_STORE_URL": "http://s", "COMPUTE_HUB_URL": "https://h"},
    {"COMPUTE_STORE_URL": "http://s", "COMPUTE_HUB_URL": "https://h", "COMPUTE_STORE_SECRET": "short"}])
def test_without_all_three_store_settings_nothing_is_kept(monkeypatch, env):
    for k in ("COMPUTE_STORE_URL", "COMPUTE_STORE_SECRET", "COMPUTE_HUB_URL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert server.store_config() is None


def test_the_slug_is_a_file_name_from_the_intent():
    assert server.slug("Plotting the ball's path") == "plotting-the-balls-path"
    assert server.slug("") == "program" and server.slug("!!!") == "program"
    assert len(server.slug("word " * 30)) <= server.SLUG_MAX


def _call(srv, monkeypatch, args, who):
    from fastmcp import Client
    import asyncio
    monkeypatch.setattr(server, "headers", lambda: {"x-user-email": who} if who else {})

    async def go():
        async with Client(srv) as c:
            return await c.call_tool("run_python", args, raise_on_error=False)
    r = asyncio.run(go())
    return "\n".join(b.text for b in r.content if getattr(b, "type", "") == "text")


@needs_landlock
def test_a_run_links_the_saved_program_for_the_person_the_chat_names(srv, shop, monkeypatch):
    url, d = shop
    monkeypatch.setattr(server, "STORE", {"url": url, "secret": W, "hub": "https://hub.example.edu"})
    text = _call(srv, monkeypatch, {"intent": "Adding two numbers", "code": "print(2 + 2)"},
                 "Ada@Example.edu")
    assert "4" in text
    sid = text.split("from-chat?id=")[1][:22]
    assert "https://hub.example.edu/hub/user-redirect/from-chat?id=" in text
    code, rec = _get(url, sid)
    assert code == 200 and rec["code"] == "print(2 + 2)" and rec["slug"] == "adding-two-numbers"


@needs_landlock
def test_a_program_that_fails_still_gets_its_link(srv, shop, monkeypatch):
    url, _ = shop
    monkeypatch.setattr(server, "STORE", {"url": url, "secret": W, "hub": "https://hub.example.edu"})
    monkeypatch.setattr(sandbox, "WALL_SECONDS", 2)
    text = _call(srv, monkeypatch, {"code": "import time\ntime.sleep(30)"}, "ada@example.edu")
    assert "stopped" in text and "from-chat?id=" in text


@needs_landlock
def test_no_link_without_a_person_or_with_the_store_down(srv, shop, monkeypatch):
    url, _ = shop
    monkeypatch.setattr(server, "STORE", {"url": url, "secret": W, "hub": "https://hub.example.edu"})
    assert "from-chat" not in _call(srv, monkeypatch, {"code": "print(1)"}, None)
    monkeypatch.setattr(server, "STORE", {"url": "http://127.0.0.1:9", "secret": W, "hub": "https://h"})
    text = _call(srv, monkeypatch, {"code": "print(1)"}, "ada@example.edu")
    assert "1" in text and "from-chat" not in text


# ---------------------------------------------------------------- the hub's copy of the style
def test_the_style_file_is_the_house_style_written_out():
    assert (HERE / "house.mplstyle").read_text() == sandbox.mplstyle()


def test_the_style_file_loads_as_the_house_style():
    import matplotlib
    import matplotlib.style
    from matplotlib.colors import to_rgba
    with matplotlib.rc_context():
        matplotlib.style.use(str(HERE / "house.mplstyle"))
        for k, v in sandbox.STYLE.items():
            got = matplotlib.rcParams[k]
            if isinstance(v, tuple):
                assert all(abs(a - b) <= 1 / 255 for a, b in zip(to_rgba(got), v)), k
            else:
                assert got == v, k
        assert matplotlib.rcParams["axes.prop_cycle"].by_key()["color"] == sandbox.STYLE_COLOURS
        assert tuple(matplotlib.rcParams["figure.figsize"]) == sandbox.FIGURE_INCHES
