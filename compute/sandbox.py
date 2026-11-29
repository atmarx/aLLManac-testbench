"""Run a piece of Python in a throwaway worker that can compute and draw, and nothing else.

The pattern is unithumb's (an image service built the same way): a fork
server, started before the MCP server has a thread, forks one worker per
call.  The worker fences itself (memory, CPU, file size), seals itself
(seccomp and Landlock), and only then reads the code it is given.  The
difference from unithumb is that the input here is code: a worker taken over
is not an exploit, it is the normal case, and every wall below assumes the
code is hostile.

What a sealed worker can do:
  - compute, with the packages the fork server imported before forking
    (numpy, scipy, sympy, matplotlib), and import their other modules, which
    are on a read-only path;
  - read and write files in its own scratch directory, each file capped;
  - start threads.
What it can't:
  - open a socket, connect, or exec anything (seccomp);
  - fork, or reach into another process: ptrace, process_vm_*, pidfd_getfd,
    /proc/<pid>/mem (seccomp, non-dumpable, and Landlock's ptrace rule);
  - signal a process outside itself (Landlock ABI 6 scoping);
  - read or write any path but the read-only list and its scratch (Landlock);
  - outlive its CPU or wall clock, or grow past its memory.

The server doesn't believe the worker: what comes back is checked field by
field and the reply is built from the checked values (server.py, `checked`).
"""

import base64
import binascii
import ctypes
import json
import os
import platform
import resource
import selectors
import shutil
import signal
import socket
import struct
import sys
import tempfile
import threading
import time

# ---------------------------------------------------------------- the limits
# Every number is an environment variable, so a box can tune one without a
# rebuild.  The defaults were measured on the pinned image (compute/README.md).


def _int(name, default):
    return int(os.environ.get(name, str(default)))


CODE_MAX = _int("COMPUTE_CODE_MAX_BYTES", 100_000)        # the code itself
MEMORY_MIB = _int("COMPUTE_WORKER_MEMORY_MIB", 2048)       # address space
CPU_SECONDS = _int("COMPUTE_WORKER_CPU_SECONDS", 30)
WALL_SECONDS = _int("COMPUTE_WORKER_WALL_SECONDS", 45)
FILE_MAX = _int("COMPUTE_FILE_MAX_BYTES", 16 * 1024 * 1024)  # any one file it writes
TEXT_MAX = _int("COMPUTE_TEXT_MAX_BYTES", 64 * 1024)       # what it prints
FIGURES_MAX = _int("COMPUTE_FIGURES_MAX", 6)
FIGURE_PX_MAX = _int("COMPUTE_FIGURE_PX_MAX", 2000)        # either side
FIGURE_BYTES_MAX = _int("COMPUTE_FIGURE_BYTES_MAX", 1_500_000)
# The worker's whole answer: the text plus every figure as base64, with room.
OUT_CAP = TEXT_MAX * 2 + FIGURES_MAX * (FIGURE_BYTES_MAX * 4 // 3 + 8) + 4096
ERR_TAIL = 8192
LANDLOCK_MIN = _int("COMPUTE_LANDLOCK_MIN_ABI", 6)
SCRATCH_ROOT = os.environ.get("COMPUTE_SCRATCH", os.path.join(tempfile.gettempdir(), "compute"))

# What the fork server imports before it forks, so a worker starts warm and
# never needs these files again.  Anything else they import later is read from
# the read-only list.
PRELOAD = ["numpy", "scipy", "scipy.optimize", "scipy.integrate", "scipy.stats",
           "scipy.linalg", "scipy.special", "scipy.signal", "scipy.interpolate",
           "scipy.fft", "sympy", "matplotlib", "matplotlib.pyplot", "PIL.PngImagePlugin"]


# ---------------------------------------------------------------- the fence
def _limit(which, value):
    """Hard and soft together, so the worker can't raise it."""
    resource.setrlimit(which, (value, value))


def fence():
    _limit(resource.RLIMIT_AS, MEMORY_MIB * 1024 * 1024)
    # Soft then hard two seconds later: the soft limit sends SIGXCPU, which
    # says why; at equal limits the kernel's SIGKILL comes with it and says nothing.
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS + 2))
    _limit(resource.RLIMIT_FSIZE, FILE_MAX)
    _limit(resource.RLIMIT_NOFILE, 64)
    _limit(resource.RLIMIT_CORE, 0)


# ---------------------------------------------------------------- seccomp
# By hand, as unithumb does: the slim image has no libseccomp binding and the
# filter is a few dozen instructions.  Numbers from asm/unistd_64.h (x86_64)
# and asm-generic/unistd.h (aarch64).  An architecture not listed gets no seal,
# and a worker that can't seal never reads the code.
_ARCH = {
    "x86_64": (0xC000003E, {"socket": 41, "connect": 42, "execve": 59,
                            "execveat": 322, "io_uring_setup": 425,
                            "ptrace": 101, "process_vm_readv": 310,
                            "process_vm_writev": 311, "pidfd_open": 434,
                            "pidfd_getfd": 438, "fork": 57, "vfork": 58},
               56, 435),
    "aarch64": (0xC00000B7, {"socket": 198, "connect": 203, "execve": 221,
                             "execveat": 281, "io_uring_setup": 425,
                             "ptrace": 117, "process_vm_readv": 270,
                             "process_vm_writev": 271, "pidfd_open": 434,
                             "pidfd_getfd": 438},
                220, 435),
}
# The kernel's wider surface, denied here as well as by the runtime's own
# profile: Docker's default blocks these, but a pod that runs Unconfined (or
# a debugging seccomp=unconfined) would leave the worker's filter to stand
# alone.  Namespaces first: clone can't make one (it passes only threads),
# but unshare and setns are calls of their own.
_KERNEL = {
    "x86_64": {"unshare": 272, "setns": 308, "bpf": 321, "keyctl": 250, "add_key": 248,
               "request_key": 249, "perf_event_open": 298, "userfaultfd": 323,
               "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161,
               "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431,
               "fsmount": 432, "fspick": 433, "mount_setattr": 442,
               "name_to_handle_at": 303, "open_by_handle_at": 304, "fanotify_init": 300,
               "kexec_load": 246, "kexec_file_load": 320, "init_module": 175,
               "finit_module": 313, "delete_module": 176, "reboot": 169, "swapon": 167,
               "swapoff": 168, "acct": 163, "quotactl": 179, "quotactl_fd": 443,
               "lookup_dcookie": 212, "syslog": 103, "vhangup": 153, "settimeofday": 164,
               "clock_settime": 227, "adjtimex": 159, "clock_adjtime": 305,
               "sethostname": 170, "setdomainname": 171, "process_madvise": 440,
               "kcmp": 312, "iopl": 172, "ioperm": 173},
    "aarch64": {"unshare": 97, "setns": 268, "bpf": 280, "keyctl": 219, "add_key": 217,
                "request_key": 218, "perf_event_open": 241, "userfaultfd": 282,
                "mount": 40, "umount2": 39, "pivot_root": 41, "chroot": 51,
                "open_tree": 428, "move_mount": 429, "fsopen": 430, "fsconfig": 431,
                "fsmount": 432, "fspick": 433, "mount_setattr": 442,
                "name_to_handle_at": 264, "open_by_handle_at": 265, "fanotify_init": 262,
                "kexec_load": 104, "kexec_file_load": 294, "init_module": 105,
                "finit_module": 273, "delete_module": 106, "reboot": 142, "swapon": 224,
                "swapoff": 225, "acct": 89, "quotactl": 60, "quotactl_fd": 443,
                "lookup_dcookie": 18, "syslog": 116, "vhangup": 58, "settimeofday": 170,
                "clock_settime": 112, "adjtimex": 171, "clock_adjtime": 266,
                "sethostname": 161, "setdomainname": 162, "process_madvise": 440,
                "kcmp": 272},
}
_X32 = 0x40000000
_LD_ABS, _JEQ, _JGE, _JSET, _RET = 0x20, 0x15, 0x35, 0x45, 0x06
_ALLOW, _ERRNO, _KILL = 0x7FFF0000, 0x00050000, 0x80000000
_EPERM, _ENOSYS = 1, 38
_CLONE_THREAD = 0x00010000
_NR, _AUDIT_ARCH, _ARG0 = 0, 4, 16
_PR_SET_NO_NEW_PRIVS, _PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 38, 22, 2
_PR_SET_DUMPABLE = 4


def _filter(machine):
    """Wrong architecture is killed; the listed calls (and _KERNEL's) get EPERM; clone3 gets
    ENOSYS (its flags are in a struct seccomp can't read, and glibc then
    falls back to clone); clone is allowed only for a thread."""
    audit, calls, clone, clone3 = _ARCH[machine]
    calls = {**calls, **_KERNEL[machine]}
    prog = []

    def op(code, k=0, jt=None, jf=None):
        prog.append([code, jt, jf, k])

    op(_LD_ABS, _AUDIT_ARCH)
    op(_JEQ, audit, jt="arch-ok", jf="kill")
    label = {"arch-ok": len(prog)}
    op(_LD_ABS, _NR)
    if machine == "x86_64":
        op(_JGE, _X32, jt="deny")
    for nr in calls.values():
        op(_JEQ, nr, jt="deny")
    op(_JEQ, clone3, jt="enosys")
    op(_JEQ, clone, jt="clone")
    label["allow"] = len(prog);    op(_RET, _ALLOW)
    label["deny"] = len(prog);     op(_RET, _ERRNO | _EPERM)
    label["enosys"] = len(prog);   op(_RET, _ERRNO | _ENOSYS)
    label["kill"] = len(prog);     op(_RET, _KILL)
    label["clone"] = len(prog);    op(_LD_ABS, _ARG0)
    op(_JSET, _CLONE_THREAD, jt="thread", jf="no-child")
    label["thread"] = len(prog);   op(_RET, _ALLOW)
    label["no-child"] = len(prog); op(_RET, _ERRNO | _EPERM)

    out = []
    for i, (code, jt, jf, k) in enumerate(prog):
        def rel(name):
            if name is None:
                return 0
            off = label[name] - (i + 1)
            assert 0 <= off < 256, (name, off)
            return off
        out.append(struct.pack("=HBBI", code, rel(jt), rel(jf), k))
    return b"".join(out)


# ---------------------------------------------------------------- Landlock
# Same numbers on both architectures; rights from linux/landlock.h.
_LANDLOCK_CREATE, _LANDLOCK_ADD_RULE, _LANDLOCK_RESTRICT = 444, 445, 446
_LANDLOCK_VERSION = 1
_RULE_PATH_BENEATH = 1
_FS = {"execute": 1 << 0, "write_file": 1 << 1, "read_file": 1 << 2, "read_dir": 1 << 3,
       "remove_dir": 1 << 4, "remove_file": 1 << 5, "make_dir": 1 << 7, "make_reg": 1 << 8,
       "truncate": 1 << 14}
_O_PATH = getattr(os, "O_PATH", 0o10000000)


def _handled(abi):
    """(fs, net, scoped, struct size): every right the ABI knows, so none is
    left ungoverned.  1: the thirteen from EXECUTE to MAKE_SYM; 2 REFER;
    3 TRUNCATE; 4 TCP bind and connect; 5 IOCTL_DEV; 6 signal and abstract
    unix socket scopes.  A later ABI is held to 6's list."""
    fs = (1 << 13) - 1
    if abi >= 2:
        fs |= 1 << 13
    if abi >= 3:
        fs |= 1 << 14
    if abi >= 5:
        fs |= 1 << 15
    net = 0b11 if abi >= 4 else 0
    scoped = 0b11 if abi >= 6 else 0
    size = 24 if abi >= 6 else 16 if abi >= 4 else 8
    return fs, net, scoped, size


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def landlock_abi():
    """The kernel's Landlock ABI, or 0.  Only asks: creates and confines nothing."""
    L = ctypes.c_long
    abi = _libc().syscall(L(_LANDLOCK_CREATE), None, L(0), L(_LANDLOCK_VERSION))
    return abi if abi > 0 else 0


def read_paths():
    """What a worker may read: the interpreter and its packages (for imports
    the fork server didn't make), the shared libraries they load, and the
    loader's cache.  Read and execute only; /proc, /tmp, /app and the rest of
    the container are not on it."""
    import site
    import sysconfig
    paths = {sys.prefix, sys.base_prefix, sys.exec_prefix, sysconfig.get_paths()["stdlib"],
             *site.getsitepackages(), "/usr/lib", "/usr/local/lib", "/lib", "/lib64",
             "/usr/share/zoneinfo", "/etc/ld.so.cache", "/etc/localtime"}
    mpl = os.environ.get("MPLCONFIGDIR")
    if mpl:
        paths.add(mpl)
    return sorted(p for p in paths if p and os.path.exists(p))


def landlock(readable, writable):
    """Put this process in a Landlock domain that grants read beneath
    `readable`, read and write beneath `writable`, and nothing else."""
    libc = _libc()
    L = ctypes.c_long
    abi = landlock_abi()
    if abi < LANDLOCK_MIN:
        raise OSError(0, f"Landlock ABI {abi}, need {LANDLOCK_MIN}")
    fs, net, scoped, size = _handled(abi)
    attr = (ctypes.c_uint64 * 3)(fs, net, scoped)
    fd = libc.syscall(L(_LANDLOCK_CREATE), ctypes.byref(attr), L(size), L(0))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    read = _FS["execute"] | _FS["read_file"] | _FS["read_dir"]
    write = read | _FS["write_file"] | _FS["remove_dir"] | _FS["remove_file"] \
        | _FS["make_dir"] | _FS["make_reg"] | (_FS["truncate"] if abi >= 3 else 0)
    file_only = _FS["execute"] | _FS["read_file"] | _FS["write_file"] \
        | (_FS["truncate"] if abi >= 3 else 0)
    try:
        for path, rights in [*((p, read) for p in readable), (writable, write)]:
            pfd = os.open(path, _O_PATH | os.O_CLOEXEC)
            try:
                if not os.path.isdir(path):
                    rights &= file_only        # a file takes only file rights
                # struct landlock_path_beneath_attr is packed: u64 then s32.
                rule = struct.pack("=Qi", rights & fs, pfd)
                buf = ctypes.create_string_buffer(rule, len(rule))
                if libc.syscall(L(_LANDLOCK_ADD_RULE), L(fd), L(_RULE_PATH_BENEATH),
                                buf, L(0)) != 0:
                    raise OSError(ctypes.get_errno(), f"landlock_add_rule {path}")
            finally:
                os.close(pfd)
        if libc.syscall(L(_LANDLOCK_RESTRICT), L(fd), L(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)
    return abi


def _prctl():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p,
                           ctypes.c_ulong, ctypes.c_ulong]
    return libc.prctl


def nodump():
    """No other process of this user may read or write this one's memory or
    ptrace it.  Raises if the kernel says no."""
    if _prctl()(_PR_SET_DUMPABLE, 0, None, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_DUMPABLE")


def seal(readable, writable):
    """seccomp, Landlock and non-dumpable, for the rest of this process.
    Raises if any of them can't be had, so a worker that can't seal never
    reads the code."""
    nodump()
    machine = platform.machine()
    if machine not in _ARCH:
        raise OSError(f"no seal for {machine}")
    code = _filter(machine)
    buf = ctypes.create_string_buffer(code, len(code))

    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    prog = Prog(len(code) // 8, ctypes.cast(buf, ctypes.c_void_p))
    prctl = _prctl()
    if prctl(_PR_SET_NO_NEW_PRIVS, 1, None, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
    landlock(readable, writable)
    if prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(prog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_SECCOMP")


# ---------------------------------------------------------------- the worker
class _Capped:
    """sys.stdout and sys.stderr for the code: keeps the first TEXT_MAX
    characters and counts the rest."""

    def __init__(self):
        self.parts, self.size, self.cut = [], 0, False

    def write(self, s):
        s = str(s)
        room = TEXT_MAX - self.size
        if room <= 0:
            self.cut = self.cut or bool(s)
            return len(s)
        if len(s) > room:
            s, self.cut = s[:room], True
        self.parts.append(s)
        self.size += len(s)
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False

    def text(self):
        return "".join(self.parts)


# The chat draws a tool's image at most 512 px wide and 45% of the window tall.
# A default figure of 5.12 x 3.2 in at 150 dpi is 768 x 480 px: it fills that
# width in any window 712 px tall or more, 10 pt text lands near 14 px, and it's
# the same two image tiles to the model as matplotlib's own 640 x 480.
FIGURE_INCHES = (5.12, 3.2)
FIGURE_DPI = 150.0
FIGURE_PAD = 0.08     # inches kept around the cropped figure

# The house style (Zoe's, 2026-11-28): defaults only, so whatever a program sets
# itself still wins.  Okabe-Ito's colours, which stay apart for colour-blind
# readers.  The crop to the drawn area is in _figures, not here, because it
# can grow a figure as well as shrink it and the sides have to stay capped.
STYLE = {
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.alpha": 0.3, "axes.axisbelow": True,
    "lines.linewidth": 2.0, "legend.frameon": False,
    "axes.titlesize": "large", "axes.titleweight": "bold",   # DejaVu has no semibold: a warning in every run
    "axes3d.xaxis.panecolor": (0.97, 0.97, 0.98, 1.0),
    "axes3d.yaxis.panecolor": (0.97, 0.97, 0.98, 1.0),
    "axes3d.zaxis.panecolor": (0.97, 0.97, 0.98, 1.0),
}
STYLE_COLOURS = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9"]


def mplstyle():
    """The house style as a matplotlib style file, for JupyterHub's image, so
    a program opened from the chat draws the figure the chat showed.  The
    size and autolayout come with it; the crop and the resolution are this
    server's own and stay here.  compute/house.mplstyle is this, written out,
    and a test holds the two together."""
    from matplotlib.colors import to_hex

    def val(v):
        if isinstance(v, bool):
            return str(v)
        if isinstance(v, tuple):
            return to_hex(v, keep_alpha=True).lstrip("#")
        return str(v)
    lines = ["# GENERATED from STYLE in compute/sandbox.py (sandbox.mplstyle()): the",
             "# chat's house style, for a hub that opens the chat's programs.",
             f"figure.figsize: {FIGURE_INCHES[0]}, {FIGURE_INCHES[1]}",
             "figure.autolayout: True"]
    lines += [f"{k}: {val(v)}" for k, v in STYLE.items()]
    cols = ", ".join(repr(c.lstrip("#")) for c in STYLE_COLOURS)
    lines.append(f"axes.prop_cycle: cycler('color', [{cols}])")
    return "\n".join(lines) + "\n"


def _figures(plt):
    """Every open figure as PNG, cropped to what's drawn and scaled down so
    the crop fits FIGURE_PX_MAX.  The crop can be larger than the canvas (a
    legend placed outside it), so the scale comes from the crop, and a PNG
    that still comes out over the cap is left out rather than sent."""
    import io
    out, dropped = [], 0
    for n in plt.get_fignums():
        if len(out) >= FIGURES_MAX:
            dropped += 1
            continue
        fig = plt.figure(n)
        fig.canvas.draw()                      # the layout runs here
        box = fig.get_tightbbox(fig.canvas.get_renderer())
        w, h = box.width + 2 * FIGURE_PAD, box.height + 2 * FIGURE_PAD
        cw, ch = fig.get_size_inches()
        # Something drawn far off the axes (a stray label) makes the crop
        # huge and the plot a speck in it: send the canvas as drawn instead.
        crop = w <= 1.5 * cw and h <= 1.5 * ch
        if not crop:
            w, h = cw, ch
        dpi = min(FIGURE_DPI, (FIGURE_PX_MAX - 2) / max(w, h, 0.01))
        bio = io.BytesIO()
        fig.savefig(bio, format="png", dpi=dpi, bbox_inches="tight" if crop else None,
                    pad_inches=FIGURE_PAD)
        data = bio.getvalue()
        sides = struct.unpack(">II", data[16:24]) if len(data) >= 24 else (0, 0)
        if len(data) > FIGURE_BYTES_MAX or max(sides) > FIGURE_PX_MAX:
            dropped += 1
            continue
        out.append(base64.b64encode(data).decode("ascii"))
    plt.close("all")
    return out, dropped


def _say(obj):
    """The worker's one answer, on fd 1, then out."""
    data = json.dumps(obj, separators=(",", ":")).encode()
    while data:
        data = data[os.write(1, data):]


def work(scratch):
    """The worker, in the forked child: fence, seal, then read the code and run it."""
    import traceback
    os.chdir(scratch)
    fence()
    seal(read_paths(), scratch)
    code = os.read(0, CODE_MAX + 1)
    while True:                        # a pipe hands it over in pieces
        more = os.read(0, CODE_MAX + 1 - len(code)) if len(code) <= CODE_MAX else b""
        if not more:
            break
        code += more
    if len(code) > CODE_MAX:
        _say({"refused": "too-long"})
        return
    import matplotlib.pyplot as plt
    cap = _Capped()
    sys.stdout = sys.stderr = cap
    error = None
    try:
        compiled = compile(code.decode("utf-8", "replace"), "<code>", "exec")
        exec(compiled, {"__name__": "__main__", "__builtins__": __builtins__})
    except SystemExit:
        pass
    except BaseException as e:          # noqa: BLE001, it's the code's error, shown as such
        tb = e.__traceback__
        while tb is not None and tb.tb_frame.f_code.co_filename != "<code>":
            tb = tb.tb_next
        error = "".join(traceback.format_exception(type(e), e, tb))[-TEXT_MAX:]
    sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    try:
        figures, dropped = _figures(plt)
    except BaseException as e:          # noqa: BLE001
        figures, dropped = [], 0
        error = (error or "") + f"\nThe figures couldn't be drawn: {type(e).__name__}: {e}"
    _say({"text": cap.text(), "cut": cap.cut, "error": error,
          "figures": figures, "dropped": dropped})


# ---------------------------------------------------------------- the fork server
# As unithumb: on the CONTROL socket (server -> fork server), one message per
# worker carrying four descriptors: its stdin, stdout and stderr, and its own
# REQUEST socket.  On a request socket: "P<pid>" once forked or "E" if it
# couldn't, then "X<wait status>" once it ended; "K" from the server kills it.
SPAWN_WAIT = 10.0


def _killgroup(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _forked(fds, scratch):
    """The child: its own process group, its three pipes on 0-2 and nothing
    else open, then the work.  Never returns."""
    try:
        os.setpgid(0, 0)
        for target, fd in enumerate(fds):
            os.dup2(fd, target)
        os.closerange(3, os.sysconf("SC_OPEN_MAX"))
        work(scratch)
        os._exit(0)
    except BaseException as e:          # noqa: BLE001, a worker that can't seal says so and stops
        try:
            os.write(2, f"compute worker: {type(e).__name__}: {e}\n".encode())
        except OSError:
            pass
        os._exit(1)


def _preload():
    """Import the packages once, in the fork server, before any worker.  One
    thread each for the maths libraries, so the fork server stays a single
    thread (fork copies whatever lock another thread held)."""
    import importlib
    for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[k] = "1"
    import matplotlib
    matplotlib.use("Agg")
    matplotlib.rcParams["figure.figsize"] = FIGURE_INCHES
    matplotlib.rcParams["figure.autolayout"] = True    # labels inside a figure that small
    from cycler import cycler
    matplotlib.rcParams.update(STYLE)
    matplotlib.rcParams["axes.prop_cycle"] = cycler(color=STYLE_COLOURS)
    for name in PRELOAD:
        importlib.import_module(name)
    tasks = len(os.listdir("/proc/self/task"))
    if tasks != 1:
        raise RuntimeError(f"the fork server has {tasks} threads after its imports")


def _serve(ctrl):
    nodump()
    os.makedirs(SCRATCH_ROOT, mode=0o700, exist_ok=True)
    _preload()
    sel = selectors.DefaultSelector()
    sel.register(ctrl, selectors.EVENT_READ, None)
    kids = {}                   # pid -> [request socket or None, pidfd, scratch]

    def end(pid):
        req, pidfd, scratch = kids.pop(pid)
        _killgroup(pid)
        _, status = os.waitpid(pid, 0)
        sel.unregister(pidfd)
        os.close(pidfd)
        shutil.rmtree(scratch, ignore_errors=True)
        if req is not None:
            try:
                req.send(b"X%d" % status)
            except OSError:
                pass
            sel.unregister(req)
            req.close()

    def start(fds):
        if len(fds) != 4:
            for fd in fds:
                os.close(fd)
            return
        req = socket.socket(fileno=fds[3])
        try:
            scratch = tempfile.mkdtemp(dir=SCRATCH_ROOT)
            pid = os.fork()
        except OSError:
            for fd in fds[:3]:
                os.close(fd)
            try:
                req.send(b"E")
            except OSError:
                pass
            req.close()
            return
        if pid == 0:
            _forked(fds[:3], scratch)           # never returns
        try:
            os.setpgid(pid, pid)
        except OSError:
            pass
        for fd in fds[:3]:
            os.close(fd)
        pidfd = os.pidfd_open(pid)
        kids[pid] = [req, pidfd, scratch]
        sel.register(pidfd, selectors.EVENT_READ, ("ended", pid))
        sel.register(req, selectors.EVENT_READ, ("asked", pid))
        try:
            req.send(b"P%d" % pid)
        except OSError:
            _killgroup(pid)

    while True:
        for key, _ in sel.select():
            if key.data is None:
                try:
                    msg, fds, _, _ = socket.recv_fds(ctrl, 16, 4)
                except OSError:
                    msg, fds = b"", []
                if not msg:                     # the server is gone: so are we
                    for pid in list(kids):
                        _killgroup(pid)
                    os._exit(0)
                start(fds)
                continue
            what, pid = key.data
            if pid not in kids:
                continue
            if what == "ended":
                end(pid)
            else:
                req = kids[pid][0]
                try:
                    said = req.recv(16)
                except OSError:
                    said = b""
                _killgroup(pid)
                if not said:
                    sel.unregister(req)
                    req.close()
                    kids[pid][0] = None


class ForkServer:
    def __init__(self, pid, ctrl):
        self.pid = pid
        self._ctrl = ctrl
        self._lock = threading.Lock()

    @classmethod
    def start(cls):
        """Fork the fork server.  Call after `nodump()`, with one thread:
        before the MCP server, before anything."""
        if threading.active_count() != 1:
            raise RuntimeError("the fork server must start before any thread")
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        pid = os.fork()
        if pid == 0:
            try:
                ours.close()
                _serve(theirs)
            except BaseException as e:      # noqa: BLE001
                os.write(2, f"compute fork server: {type(e).__name__}: {e}\n".encode())
            finally:
                os._exit(1)
        theirs.close()
        return cls(pid, ours)

    def spawn(self):
        r_in, w_in = os.pipe()
        r_out, w_out = os.pipe()
        r_err, w_err = os.pipe()
        mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            with self._lock:
                socket.send_fds(self._ctrl, [b"W"], [r_in, w_out, w_err, theirs.fileno()])
        except OSError:
            for fd in (w_in, r_out, r_err):
                os.close(fd)
            mine.close()
            raise
        finally:
            for fd in (r_in, w_out, w_err):
                os.close(fd)
            theirs.close()
        mine.settimeout(SPAWN_WAIT)
        try:
            said = mine.recv(32)
        except OSError:
            said = b""
        if not said.startswith(b"P"):
            for fd in (w_in, r_out, r_err):
                os.close(fd)
            mine.close()
            raise OSError("the fork server started no worker")
        return Worker(int(said[1:]), mine, w_in, r_out, r_err)


class Worker:
    def __init__(self, pid, sock, w_in, r_out, r_err):
        self.pid = pid
        self.returncode = None
        self._sock = sock
        self.stdin = w_in
        self.stdout = r_out
        self.stderr = r_err

    def kill(self):
        if self.returncode is None:
            try:
                self._sock.send(b"K")
            except OSError:
                pass

    def wait(self, timeout=None):
        """The worker's wait status (the fork server reaps it), or None on timeout."""
        if self.returncode is not None:
            return self.returncode
        self._sock.settimeout(timeout)
        try:
            said = self._sock.recv(32)
        except TimeoutError:
            return None
        except OSError:
            said = b""
        self.returncode = int(said[1:]) if said.startswith(b"X") else signal.SIGKILL
        self._sock.close()
        return self.returncode

    def close(self):
        for fd in (self.stdin, self.stdout, self.stderr):
            try:
                os.close(fd)
            except OSError:
                pass


class TooMuch(Exception):
    pass


class TooSlow(Exception):
    pass


def run(forks, code: bytes):
    """Hand `code` to a fresh worker and collect what it says.

    Returns (stdout bytes, stderr tail, wait status).  Raises TooMuch past
    OUT_CAP and TooSlow past the wall clock, after killing the worker.  Both
    pipes are read as they fill, against their caps, so a worker can't fill
    this process's memory or deadlock it."""
    w = forks.spawn()
    try:
        try:
            view = memoryview(code)
            while view:
                view = view[os.write(w.stdin, view[:65536]):]
        except BrokenPipeError:
            pass
        os.close(w.stdin)
        w.stdin = -1
        out, err = bytearray(), bytearray()
        sel = selectors.DefaultSelector()
        for fd in (w.stdout, w.stderr):
            os.set_blocking(fd, False)
            sel.register(fd, selectors.EVENT_READ)
        end = time.monotonic() + WALL_SECONDS
        try:
            while sel.get_map():
                left = end - time.monotonic()
                if left <= 0:
                    raise TooSlow()
                for key, _ in sel.select(left):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fd)
                    elif key.fd == w.stdout:
                        out += chunk
                        if len(out) > OUT_CAP:
                            raise TooMuch()
                    else:
                        err += chunk
                        del err[:-ERR_TAIL]
        finally:
            sel.close()
        status = w.wait(timeout=max(0.5, end - time.monotonic()))
        if status is None:
            raise TooSlow()
        return bytes(out), bytes(err), status
    except BaseException:
        w.kill()
        w.wait(timeout=5)
        raise
    finally:
        w.close()


# ---------------------------------------------------------------- checking the answer
PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _png(b64):
    """The bytes of one figure, if they're a PNG within the caps; else None."""
    if not isinstance(b64, str) or len(b64) > FIGURE_BYTES_MAX * 4 // 3 + 8:
        return None
    try:
        data = binascii.a2b_base64(b64, strict_mode=True)
    except (binascii.Error, ValueError):
        return None
    if len(data) > FIGURE_BYTES_MAX or len(data) < 33 or not data.startswith(PNG_SIG):
        return None
    length, kind, w, h = struct.unpack(">I4sII", data[8:24])
    if length != 13 or kind != b"IHDR" or not (0 < w <= FIGURE_PX_MAX and 0 < h <= FIGURE_PX_MAX):
        return None
    return data


def checked(raw: bytes):
    """The worker's answer, rebuilt from values checked one by one.  None if
    any of it is out of shape: a worker that said something else gets no
    say at all."""
    try:
        got = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(got, dict):
        return None
    if set(got) == {"refused"}:
        return {"refused": got["refused"]} if got["refused"] == "too-long" else None
    if set(got) != {"text", "cut", "error", "figures", "dropped"}:
        return None
    text, cut, error, figures, dropped = (got[k] for k in ("text", "cut", "error", "figures", "dropped"))
    if not isinstance(text, str) or len(text) > TEXT_MAX or not isinstance(cut, bool):
        return None
    if error is not None and (not isinstance(error, str) or len(error) > TEXT_MAX + 200):
        return None
    if not isinstance(figures, list) or len(figures) > FIGURES_MAX:
        return None
    if not isinstance(dropped, int) or isinstance(dropped, bool) or not 0 <= dropped <= 10_000:
        return None
    pngs = [_png(f) for f in figures]
    if any(p is None for p in pngs):
        return None
    return {"text": text, "cut": cut, "error": error, "figures": pngs, "dropped": dropped}
