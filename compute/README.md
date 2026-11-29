# The compute service

One MCP tool, `run_python(intent, code)`, for the testbench's Math & graphs mode.  The model writes a short Python program; a sealed, throwaway worker runs it; what it printed comes back as text, and each matplotlib figure it left open comes back as a PNG image.

It exists because a vendor's own chat answers a physics prompt with graphs by writing Python and running it in the vendor's sandbox.  The testbench rents the same models; this is the sandbox.  It's experimental and in one mode only: everywhere else, "no code runs on our side" still holds.

## What a program can use

numpy, scipy, sympy (with mpmath) and matplotlib, at the versions pinned in `requirements.txt`.  Nothing else, and no pip: a new package is a change to that file and a rebuild.

**The tool's arguments are `intent` and `code`, in that order.**  `intent` is a few plain words on what the run does, for the person watching: LibreChat 0.8.8 shows the first argument named `intent` as the call's label, in place of "Ran run_python".  The server never runs or returns it, and a call without it still runs.

**A figure is drawn on a 768 × 480 px canvas and cropped to what's on it** (5.12 × 3.2 in at 150 dpi, `figure.autolayout` on).  The chat draws a tool's image at most 512 px wide and 45% of the window tall, so a 2D plot fills the width with text that reads at about 14 px, and a 3D box or an equal-aspect plot loses its empty margins instead of sitting in the middle of them.  It costs the model no more image tiles than matplotlib's own 640 × 480.  The scale comes from the crop, so a crop larger than the canvas (a legend placed outside it) still fits `COMPUTE_FIGURE_PX_MAX`; something drawn far off the axes makes the crop absurd, and that figure comes back uncropped instead.

**The house style is defaults only** (`STYLE` in `sandbox.py`): the Okabe-Ito colours, which stay distinct for colour-blind readers; a light grid; no top or right spine; 2 pt lines; frameless legends; and pale 3D panes.  Anything a program sets itself still wins.

Each call starts fresh.  No variables, files or imports carry over, so the model sends the whole program every time (the tool's description tells it so).  A call has a scratch directory for its own files, emptied when it ends.

## The limits

Every one is an environment variable; the defaults are below.

| Variable | Default | What happens past it |
|---|---|---|
| `COMPUTE_WORKER_CPU_SECONDS` | 30 | The worker gets SIGXCPU; the reader is told it used its computing time |
| `COMPUTE_WORKER_WALL_SECONDS` | 45 | The worker is killed; the reader is told it ran too long |
| `COMPUTE_WORKER_MEMORY_MIB` | 2048 | Address space; the program sees a `MemoryError` |
| `COMPUTE_FILE_MAX_BYTES` | 16 MiB | Any one file it writes; the program sees `File too large` |
| `COMPUTE_TEXT_MAX_BYTES` | 64 KiB | What it prints; the rest is cut, and the reader is told |
| `COMPUTE_FIGURES_MAX` | 6 | Figures past it are left out, and counted |
| `COMPUTE_FIGURE_PX_MAX` | 2000 | Either side; a larger figure is drawn at a lower resolution to fit |
| `COMPUTE_FIGURE_BYTES_MAX` | 1.5 MB | A figure over it is left out, and counted |
| `COMPUTE_CODE_MAX_BYTES` | 100 KB | The program is refused before a worker starts |
| `COMPUTE_WORKERS` | 2 | Programs running at once; a third waits 10 s, then is told the slots are busy |
| `COMPUTE_LANDLOCK_MIN_ABI` | 6 | Below it, nothing runs and `/health` is red |

## The walls

The input is code, so every wall assumes the worker is hostile.  The pattern is unithumb's (a fork server and a sealed worker per job); `sandbox.py` says why each piece is there.

1. **A fresh worker per call, forked warm.**  At start, before the MCP server has a thread, the server forks a *fork server*.  It imports the packages once and then forks one worker per call; it never runs a program itself.  Every process is non-dumpable from birth, so no process of the same user can read or write another's memory or ptrace it.  A call starts in tens of milliseconds.
2. **The worker fences itself, then seals itself, then reads the code.**  Fenced: the CPU, memory, file-size, open-file and core limits above.  Sealed:
   - **seccomp** refuses `socket`, `connect`, `execve`, `execveat`, `io_uring_setup`, `fork`, `vfork`, `ptrace`, `process_vm_readv`/`writev`, `pidfd_open` and `pidfd_getfd`.  It also refuses the wider kernel surface Docker's default profile refuses: `unshare` and `setns`, the mount calls, `bpf`, the keyring calls, `perf_event_open`, `userfaultfd`, modules, `kexec`, the clock setters and the rest of that list in `_KERNEL`.  So the worker's walls don't depend on the runtime's profile, and a container run `seccomp=unconfined` (or a pod without `RuntimeDefault`) keeps them; the tests pass both ways.  `clone` is allowed only to make a thread.  `clone3` answers ENOSYS, so glibc falls back to `clone`, whose flags seccomp can read.
   - **Landlock** grants read-only access to the interpreter, its packages, the shared libraries, the loader's cache and matplotlib's font cache.  It grants read-write access to that call's scratch directory, and nothing else: not `/proc`, not `/tmp`, not `/app`, not another worker's scratch.  From ABI 4, TCP bind and connect are refused as a second wall.  From ABI 6, signals are scoped to the worker's own domain, so it can't signal the fork server, the server, PID 1 or another worker.  **ABI 6 is the floor**, because without the signal scope a program could kill the fork server and take the service down.
3. **The server doesn't believe the worker.**  What the worker prints is read up to a cap, and the reply is rebuilt from values checked one by one:
   - the text and its length;
   - every figure is strict base64 of a PNG whose header gives sides within the cap;
   - the byte and count caps.
   
   A worker that writes its own answer is caught (a test does it), and anything out of shape gets "The program ended without a result this tool can return."  The server checks a figure's structure; it doesn't decode it.
4. **The container** holds no secrets, no credentials and no data, and needs no network but the chat's.

**What isn't walled:** a program can spend its full CPU, memory and wall-clock allowance, and two at once can fill the scratch tmpfs.  The tmpfs's own size is that cap.

## The service, for a box's compose

```yaml
  testbench-compute:
    profiles: ["testbench-compute"]
    build: ./testbench/compute
    init: true
    read_only: true
    tmpfs: ["/tmp:size=64m,mode=1777"]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    mem_limit: 5g            # 2 workers x 2 GiB, plus the server and the fork server
    memswap_limit: 5g
    pids_limit: 64
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5)"]
      interval: 15s
      timeout: 10s
      retries: 8
      start_period: 15s
    networks: [testbench-compute]
```

That is the block in the module's `compose.yml`, which also declares the `testbench-compute` network as `internal: true` and puts the chat on it.

The chat reaches it at `http://testbench-compute:8080/mcp`, with no trailing slash.  Its only peer is the testbench's chat: a network of its own with `internal: true` and those two members, as unithumb's is.  Docker's default seccomp profile allows the Landlock calls.  On k3s or another containerd runtime, set `seccompProfile: RuntimeDefault` in the pod's `securityContext` anyway: pods run Unconfined without it, and the outer wall should be stated, not assumed.

**The host needs Landlock** in its LSM list (`cat /sys/kernel/security/lsm`) at ABI 6 or later, which means Linux 6.12 or newer; Debian 13's and Rocky 10's 6.12 kernels have it.  `/health` reports the ABI either way: `{"status": "ok", "landlock": 6, "landlock_min": 6}`, or 503 with `"no-landlock"`.

## Opening a program in JupyterHub

Off unless a box turns it on: `TESTBENCH_KEEP_PROGRAMS=on`, `testbench-scripts` in `COMPOSE_PROFILES`, `TESTBENCH_JUPYTERHUB_URL`, and the two secrets in `env.snippet`.  Then every `run_python` program is kept for 7 days for the person it ran for, and the tool's answer ends with a link, `<hub>/hub/user-redirect/from-chat?id=<id>`, that opens it in that person's hub as a file.  The hub never runs it.

- **Who it's for** comes from `X-User-Email`, which the chat fills in (`{{LIBRECHAT_USER_EMAIL}}`, rendered only with the switch on), never from a tool argument.  Only the chat reaches this server, over the internal network, so the header is the chat's word.  No person, no link.
- **The store is its own container** (`store.py`, same image, `testbench-scripts`).  This server writes to it, the hub's `from-chat` service reads from it, and each has a secret that opens only its own side.  This server takes its secret, the store's address and the hub's out of its environment before the fork server starts, so no worker inherits any of them.
- **A read names the owner** (`X-Script-Owner`, a header so no access log records it), and the store answers only on a match.  A wrong owner, an unknown id and an expired one all get the same 404.  The id is 22 random URL-safe characters.
- **What the store keeps** is `{code, owner, slug, created}`, one file each, mode 600, swept hourly past 7 days and past `STORE_BYTES_MAX` (512 MB), oldest first.  It logs hourly counts, never an id, an owner or a line of code.
- **The link never gets in the way of the run.**  A store that's down, slow (3 s) or refusing means an answer without a link.  A program that fails or runs out of time still gets its link, since the hub has more time than a call.
- **What this changes for the reader:** a program can carry whatever the person pasted into it, and now it's kept a week.  A box with anyone but its operator on it says so in its privacy notice before the switch goes on.

`house.mplstyle` is the house style (`STYLE` in `sandbox.py`) as a matplotlib style file, for the hub's image, so a program opened there draws the figure the chat showed.  It's generated by `sandbox.mplstyle()`, and a test fails when the two drift.

## Tests

`tests/test_compute.py` runs real programs through the real sandbox, including every attack listed above.  On a kernel without Landlock, only the refusal and checking tests run.

    MPLCONFIGDIR=/tmp/mpl python -m pytest compute/tests

They also pass inside the image under the compose settings above.  Turning off Landlock or seccomp in `sandbox.py` makes the wall tests fail.
