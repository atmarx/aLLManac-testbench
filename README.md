# Testbench

A second LibreChat that sits beside a staff portal's own chat and offers three modes: **Instant**, **Thinking** and **Pro**.  A box can switch on three more, each with tools of its own: **Cost calculator**, **Math & graphs** and **Search**.  It exists to answer one question with real traffic: what does a ChatGPT-style experience cost, and how good is it, when we run it ourselves on API models behind our own gateway?

It is a module, like Et Al: its own repository, checked out at `testbench/` beside the platform, pulled into a box by a compose `include:` behind the `testbench` profile, with its own public host.  Its math and search modes mount errands from the Errands package (`errands/`, its own repository), the chat tools any deployment can mount; the cost calculator is its own.  It shares nothing with the box's chat but the network: its own Mongo, its own sign-in client, its own gateway key.

## The three modes

| Mode | Model (default) | Effort | API | Prompt |
|---|---|---|---|---|
| Instant | `gpt-6.2-sol` | low | Chat Completions | `base.txt` + `instant.txt` |
| Thinking | `gpt-6.2-sol` | high | Chat Completions | `base.txt` + `thinking.txt` |
| Pro | `gpt-6.2-astra` | high | Responses | `base.txt` + `pro.txt` |

Every value in that table is a line in the box's `.env` (`env.snippet`), so a box at home can point the modes at a local model and a box at work at the Foundry deployments without a change here.

**The effort column is a wish unless the gateway pins it.**  LibreChat 0.8.8 sends a spec's `reasoning_effort` only for model names it takes for a reasoning model (`^o\d` or `gpt-5`), on Chat Completions and Responses alike, and drops it in silence for any other.  `gpt-6.2-*` is neither.  So a box gives each mode a gateway model name of its own that carries the effort (the Lounge's are `testbench-instant`, `testbench-thinking` and `testbench-pro`), and the `*_MODEL` lines name those.  The `*_EFFORT` lines change nothing on such a name.  They stay as the record of what each mode is meant to be.  Read `reasoning_tokens` in the gateway's spend rows to check.

The picker shows those three, plus the two optional modes below when a box turns them on, and nothing else.  A person can't pick a bare model, change a mode's effort, or see or edit its system prompt: the specs are enforced, the parameters panel is off, and LibreChat strips a spec's prompt before it reaches the browser.  There are no agents, no uploads, no memory and no sharing.  LibreChat's own web search stays off; the open web comes only through the search mode's tools (below).  The three modes have no tools unless a box gives them the math mode's (`TESTBENCH_COMPUTE_MODES`, below) or drawing (`TESTBENCH_DRAW_MODES`, below).  Temporary chats work as LibreChat's default allows.

## The pricing mode

Optional, and off unless `TESTBENCH_PRICING_MODEL` is set.  It adds a fourth mode, **Cost calculator**, whose turns carry the five tools of the pricing service (`pricing/`, its own README): price a prompt, price a pasted usage report or credit bill, price an agent loop, read the measured findings, and build the cost report.  Its prompt is `prompts/pricing.txt` alone, not the kit's base.

- **Only that mode carries the tools.**  Tool schemas ride every turn (about 900 tokens for these five), and the three benchmark modes must keep the token counts they were measured at.  The server is pinned to the mode's spec (`mcpServers`) and hidden from the chat's server menu (`chatMenu: false`), so nobody can add it to another mode.
- **Two switches it needs, both set only when the mode is on.**  LibreChat 0.8.8 drops an MCP tool from the turn unless the person holds MCP *use* (`interface.mcpServers.use`) and the agents endpoint has the `tools` capability.  Create, share and public stay off, and so does the agent builder.
- **The service is `testbench-pricing`,** built from `pricing/`, on the compose network only, at `http://testbench-pricing:8080/mcp` (no trailing slash: a slash gets a 307 LibreChat won't follow).  It holds no secrets and makes no model calls.  The chat waits for it to be healthy, because LibreChat connects to a declared server once, at boot.
- **The calculator page** is served by the same container at `/report/`, and it's public only with `TESTBENCH_REPORT_PUBLIC=on`.  `caddy/testbench.caddy` reads that switch: on, it routes `/report` and `/report/` to the service and nothing else of it (never `/mcp`), with no sign-in; off, it answers 404 there.  The pricing service reads the same switch and links to the page only while it's on, at `https://<TESTBENCH_HOST>/report/` unless `TESTBENCH_PRICING_REPORT_URL` names another address.  The page is read-only: a GET of one static file baked into the image, and its own CSP (`connect-src 'none'`, `form-action 'none'`) means a bill pasted into its calculator never leaves the browser.  To flip it, change the line in `.env`, then `compose up -d` (it recreates the edge and the service with the new value) and reload the edge.

## The math mode

Optional, and off unless both switches are on: `errands-compute` in `COMPOSE_PROFILES` (the service) and `TESTBENCH_COMPUTE_MODEL` (the mode).  It adds **Math & graphs**, whose turns carry one tool, `run_python`, from the compute errand (the Errands package's `compute/`, its own README).  Errands is its own repository, checked out at `errands/` beside this one; its README says how a deployment mounts an errand, and this testbench is its worked example.  The model writes a short program; a sealed worker runs it; what it printed and each matplotlib figure come back, and the chat draws the figures under the tool call.  Its prompt is the errand's `prompts/compute.txt` alone (mounted at `/errands-prompts`).

- **The host needs Landlock at ABI 6** (Linux 6.12 or newer).  The service's `/health` says what it found, and below 6 it is red and runs nothing.  That is why the service has a profile of its own: a box without it leaves the profile off and keeps the other modes.  The chat's `depends_on` for it is `required: false`.
- **Its network is its own.**  `errands-compute` is `internal: true`, and the chats that mount it are its only other members, so the service reaches nothing and nothing but those chats reach it.  No port is published, and the edge has no route to it.
- **The server's key is `python`,** which is what the chat prints on the tool line ("in python"); 0.8.8 shows the key, never the server's `title`.  It is pinned to the mode and hidden from the menu (`chatMenu: false`), like the pricing server, and gets a 90 s `timeout`: unset, LibreChat passes none and the MCP SDK's 60 s applies, which a 10 s wait for a slot plus the worker's 45 s would nearly fill.
- **A figure is a file.**  The chat saves each one under the person's account and shows it again from there.  The file's row carries no conversation, so deleting the chat leaves the figure: it stays in the person's Files panel (which lists figures even with uploads off) until they delete it there.  The stored name carries the server's key.  The model sees a figure only in the turn that drew it; later turns get the printed text.
- **How a figure looks** is set in two places: the server's defaults (size, crop and house style, in Errands' `compute/README.md`) and the prompt's FIGURES section (one plot a figure, surfaces, 3D legends, titles).
- **A file is the person's to make.**  Asked for an SVG, a PDF, a higher resolution or the code, the mode ends its answer with the whole program and the one `savefig` line that writes the file, and says where it runs: the JupyterHub named in `ERRANDS_JUPYTERHUB_URL`, or, with that empty, anywhere Python has the four packages.  The server returns PNGs only.  An SVG can carry script and would be served from the chat's own address, and a program hidden in a PNG's metadata would travel unseen with whatever data was pasted into it.
- **The benchmark modes can carry it too.**  `TESTBENCH_COMPUTE_MODES` takes any of `instant`, `thinking` and `pro`.  A mode named there pins the same server and gets the tool's prompt sections after its own overlay (the errand's `prompts/with-python.txt`, then `prompts/run-python.txt`, the file the math mode's prompt takes in as well).  It is off by default for the reason the pricing tools ride only their own mode: the schema and the sections are about 1,900 tokens on every turn, and a benchmark mode that carries them is no longer the mode that was measured.  Turn it on where the box is for use, and leave it off where the box is for comparison.  Not yet run on a box: `run_python` under the Responses API (Pro), and whether Instant at low effort writes programs that run.
- **Memory:** `ERRANDS_COMPUTE_WORKERS` (2) programs at once, each up to 2 GiB, in `ERRANDS_COMPUTE_MEM` (5g).  Raise both together.

## Drawing a picture

Optional, and off unless `TESTBENCH_DRAW_MODES` names a benchmark mode (any of `instant`, `thinking`, `pro`) and `errands-images` is in `COMPOSE_PROFILES`.  A mode named there carries the images errand's one tool, `draw`, and gets the errand's `prompts/draw.txt` after its own overlay (and after the run_python sections, if it carries those too).  There is no drawing mode of its own: a person asks for a picture in the mode they're in, as they would elsewhere.

- **Through the gateway.**  The service calls the box's gateway with its own key and the person's email as `user`, so each picture is a ledger row under them.  Its gateway lines and how to mint the key are in the errand's `images/README.md`.
- **Generate only, one picture a call,** square, wide or tall, and a per-person ceiling an hour.  No editing, and no picture goes in.
- **The picture is a file.**  The chat saves it with the person's files as well as showing it, and deleting the chat doesn't delete it.  `NOTICE.md` has to say so before a box turns this on.
- **Cost:** MAI-Image-2.7-Flash is about a cent a picture and 2.7 about 3.5 cents (Azure's retail price, 2026-11).  The tool's schema and the prompt sections ride every turn of a mode that carries it.

## The search mode

Optional, and off unless both switches are on: `errands-web` in `COMPOSE_PROFILES` (the web service, its egress proxy and a SearXNG) and `TESTBENCH_SEARCH_MODEL` (the mode).  It adds **Search**, whose turns carry the web errand's tools (the Errands package's `web/`, its own README): `web_search`, which returns results with ids, `read_page`, which reads a result by its id, and `weather`, which gets a forecast by ZIP code.  `TESTBENCH_SEARCH_TOOLS` picks which of the three the mode offers (the server's `X-Errands-Tools` header).  Its prompt is the errand's `prompts/search.txt` alone.

- **`read_page` never takes an address,** only the id of a result this person's own search returned, so text in a turn can't send the conversation out in a URL it makes up.  A typed address is searched for first.
- **The image wall comes first.**  Page text in a turn can get an answer to write an image address that carries the chat out, so the host must send `img-src 'self' data: blob:` (`import no_remote_images` in `caddy/testbench.caddy`, and in a box's own copy of it) before the mode is turned on.  The platform's `egress-check` reads it on `TESTBENCH_HOST`.
- **Its network is its own.**  `errands-web` is internal: the web service reaches the search engine directly and the open web only through the proxy, which opens public addresses on 443 and nothing else.  The chats that mount it are the only other members.
- **The search words go to outside engines** from the box's address, with no name.  The server key is `web` (the tool line says "in web"), it is pinned to the mode, hidden from the menu, and told who's asking (`X-User-Email`), only so that one person's result ids don't open for another.

### The step ceiling

A turn that calls tools gets at most **40 steps** (`endpoints.agents.recursionLimit` in the render, `TESTBENCH_STEP_LIMIT` to change it).  A step is one model call or one round of tool calls, so 40 is about 20 model calls.  The longest Search turn measured so far, a two-vendor price comparison, took 17.  It's a ceiling for a turn that's looping, not a budget: the prompts keep the average down (`pricing/search.json` has the measured turns).

**When it fires, the person sees the turn marked unfinished, with a Continue button, and no final answer.**  LibreChat stops the run where it is and never gives the model a last call to write one: what's on screen is the tool calls and any text before them.  The chat's log has `Tool call limit reached; ending the turn as incomplete`.  Seeing that often means a prompt is sending the model after something it can't find, not that the ceiling is too low.

## The system prompt

The three benchmark modes' prompts in `prompts/` are copied unchanged from the institutional chatbot benchmark kit: a shared base and one overlay per mode, written with ChatGPT for this comparison.  `pricing.txt` and `compute.txt` are this module's own, and each is its mode's whole prompt, without the base.  The kit's three placeholders (`[ASSISTANT_NAME]`, `[INSTITUTION_NAME]`, `[INTENDED_AUDIENCES]`) are filled from `.env`, and a mode won't start with any left unfilled.  The math prompt has one slot of its own, `[WHERE_THE_PROGRAM_RUNS]`, which `render.js` fills from `TESTBENCH_JUPYTERHUB_URL`.

Each mode's prompt ends with one line: `Today's date is {{current_date}}.`  LibreChat writes the date in at each turn, as `2026-11-19 (Thursday)`.  Two rules hold it there.

- **The date, and never the time.**  `{{current_datetime}}` changes the prompt on every request, and a provider caches a prompt only up to the first byte that changed.  A date changes once a day.
- **Last.**  Everything before it is the same bytes all day, so the cached part is all of the prompt but its last line.

It matters for the answers, not only the bill.  In the direct-API bench these modes were measured from, the same four "what time is it in" questions got the wrong time zone in 11 of 12 answers on 6.1 without the date, and 12 of 12 right with it.  On 6.2 without the date, Instant gave summer time in November twice and made up a date twice, and with it every answer was right.

The date is written in the zone the browser reports, and in `TESTBENCH_TZ` when it reports none.

## How it is built

- `compose.yml`: the LibreChat (the platform's pinned 0.8.8 image) and its own Mongo.  No port is published.  The container's environment is named variable by variable, with no `env_file`, so it never holds the box's other secrets.
- `render.js`: writes the LibreChat config at every container start, inside the container, from `prompts/` and the environment.  It checks the file against the image's own config schema, the same strict parse LibreChat runs at boot, and also fails on any key that parse would drop without a word (LibreChat is strict only at the top level).  A bad config stops the container before LibreChat starts.  Nothing is written into the checkout.
- `prompts/`: the kit's prompts.
- `caddy/testbench.caddy`: the public host, for the box's `site/caddy/hosts/`.  It refuses every write to `/api/admin/config` and to `/api/admin/langfuse`, which would store a connection that receives every trace.  Nobody here is an ADMIN today: no admin role is mapped, and an OpenID sign-in creates an ordinary user.  But an ADMIN's config override could add an MCP server that is handed this container's secrets, so the route stays closed in case someone is made one later.
- `env.snippet`: every variable, each with a comment.

The gateway key and the sign-in secret stay `${VAR}` in the config, for LibreChat to fill itself, so neither is ever written to a file.

## Putting it on a box

The plumbing lane's, step by step.  It runs on the Lounge's boxes, with the math mode on at the homelab one (2026-11-27).

1. **Check it out** at `testbench/` beside the platform, where `et-al/` is, and Errands at `errands/` (the chat's compose names the errands' networks and services, so the box needs both even with every errand's profile off).
2. **Pull both into the box's compose.**  In `site/compose.yml`, beside Et Al's:
   ```yaml
   include:
     - path: ./errands/compose.yml
       project_directory: .
     - path: ./testbench/compose.yml
       project_directory: .
   ```
   and pass the host to the edge, as Et Al's hosts are:
   ```yaml
   edge:
     environment:
       TESTBENCH_HOST: ${TESTBENCH_HOST:?}
       TESTBENCH_REPORT_PUBLIC: ${TESTBENCH_REPORT_PUBLIC:-off}
   ```
3. **Give it a host.**  Copy `caddy/testbench.caddy` to `site/caddy/hosts/`.  The box's wildcard name and certificate cover `testbench.`.
4. **Fill `.env`** from `env.snippet`.  `COMPOSE_PROFILES` is the whole list (`edge,et-al,testbench`, plus `errands-compute` for the math mode and `errands-web` for search).  Errands' own `env.snippet` too, for the errands the modes mount.  Make the five secrets once (the commands are in the snippet) and never again.  With `EDGE_TLS=internal`, set `TESTBENCH_EXTRA_CA_CERTS` to the edge's root, which the container already mounts.
5. **The realm.**  No realm import: these are steps on the live realm.
   - A confidential client `testbench-chat`, standard flow, redirect URI `https://<TESTBENCH_HOST>/oauth/openid/callback`, web origin `https://<TESTBENCH_HOST>`.  Its secret goes in `.env` as `TESTBENCH_OPENID_CLIENT_SECRET`.
   - A group `/testbench`, and the people who may use the testbench in it.
   - On the client, a Group Membership mapper: claim `groups`, **full group path on**, added to the access token.  LibreChat lets in only a person whose access token's `groups` holds `/testbench` exactly.
6. **The gateway.**
   - Every model the modes name must be in the gateway **and priced**: input, cached input and output.  An unpriced model meters $0, and the spend rows are this module's meter.
   - A key for this module alone, with its own budget, as `TESTBENCH_GATEWAY_KEY`.  Each turn carries the person's email (`x-litellm-end-user-id`), so the rows say who.
   - Check that the effort reaches the provider.  The gateway runs with `drop_params`, which drops what it thinks a model can't take.  Send one Pro turn, find its request id at the provider, and check that its reasoning tokens are more than zero and its effort is high.  Do the same for Thinking.
7. **Start it.**  `just up`, then `docker logs` on the testbench container should open with `testbench: wrote /tmp/testbench/librechat.yaml: Instant=…, Thinking=…, Pro=…`.  Sign in as someone in `/testbench`: the picker should hold the three modes, plus each optional mode whose model is set, and nothing else.

Beside Et Al at work it is the same steps on the work portal's overlay, with the work realm and gateway.

## What to measure

- **The same questions as the direct bench**, through each mode: the four time questions and the eight longer prompts.  The difference between the gateway's rows and the direct runs is what the chat adds on its own.
- **Caching across turns.**  The Pro prompt is about 1,070 tokens, over the 1,024-token floor, so a second turn within the cache window should show it as cached input.  Instant's and Thinking's are about 970 tokens and are under the floor until the conversation itself pushes the prefix over.
- **Cost per conversation, not per question.**  A multi-turn chat resends everything before it, and a reasoning model's thinking is billed as output.
- **Any call that isn't the person's question.**  Titles are off.  LibreChat summarizes a conversation that outgrows its window: grep the testbench's log for `Summarization triggered`.

### Running them

`bench/run_modes.py` asks the modes through the chat itself and reads each turn's cost from the gateway.  Run it on the box, from the platform's directory, with the stack up:

    python3 -I testbench/bench/run_modes.py                          # Instant, Thinking and Pro, a fresh chat per question
    python3 -I testbench/bench/run_modes.py --modes pro --one-chat   # one chat, as one person would ask
    python3 -I testbench/bench/run_modes.py --questions prompts.jsonl

- **It asks as nobody who can sign in.**  Each run adds one user to the testbench's Mongo, at `bench-<run>@testbench.invalid`, with no password and no realm link.  It reaches the chat with a JWT minted inside the testbench container from that container's own secret.  At the end the user, its chats and its messages are deleted (`--keep` leaves them).
- **The meter is the gateway.**  A run's spend rows are exactly the rows whose `end_user` is that address, so they stand apart from people's own turns.  Each row is paired with its turn, with the input, cached, output and reasoning tokens and the dollars.  If the row count doesn't match the turn count, the rows are written unpaired and the run exits 1.
- **The pricing and math modes are refused.**  Their turns carry tool schemas and tool calls, so they aren't comparable.
- **It writes** `bench/results/<run>.jsonl` (one line per turn, with the answer the person would see) and `<run>.md` (the table, and what Edu would charge for the same messages, from `pricing/findings.json`).  `results/` is ignored by git.

## Verified, and not

Verified in the pinned 0.8.8 image, by reading its code or running it:

- A model spec's preset takes `promptPrefix`, `reasoning_effort`, `useResponsesApi` and `maxContextTokens`, and a custom endpoint's request keeps all four.
- `{{current_date}}` is replaced in a spec's prompt.  A custom endpoint's chat runs as an ephemeral agent, where the date is written in the browser's zone (else the container's `TZ`).  Because the prompt holds a date, LibreChat moves all of it to the agent's dynamic instructions; for an OpenAI-compatible endpoint those still go out as the one system message, with the date last.
- A spec's prompt is stripped from what the browser is sent.
- With agents turned off, a plain spec chat is still allowed (the agents permission is skipped for a non-agent endpoint).
- The group check reads an array claim at `groups` in the access token, and an OpenID sign-in creates the person's account, as an ordinary user, with no registration switch.  The first-user-is-ADMIN rule belongs to email registration, which is off.
- The rendered config passes the image's schema with no key dropped.  Booted locally with its own Mongo and no Meili or RAG: the config loaded, the server listened on 3080, and a failed OpenID discovery was retried every five seconds, not given up on.
- Under a parent compose file, the include parses, and `caddy-data` declared in both files is the parent's one volume.
- `TZ` decides the date the prompt carries.
- A tool's image reaches the model as an image only in the turn that made it.  A custom endpoint is treated as an OpenAI provider, so an MCP `image` block becomes an image the model is sent and the chat saves; when the conversation is rebuilt for the next turn, a stored tool call is text alone.  Read in the code, on the Chat Completions path only.

Verified on a box (the homelab Lounge, 2026-11-27):

- The picker shows the modes that are switched on and nothing else.
- The math mode's tool line reads the call's `intent` and "in python", and a figure fills the chat's 512 px.
- The Files panel lists a person's figures with uploads off, and deleting a chat leaves them.

Not verified until it runs on a box:

- That a person can delete a figure from Manage Files in the Files panel.  The button and the owner-checked route are in the code, and the edge has no rule against it; nobody has clicked it.
- Whether the Responses path also rebuilds a tool call without its picture.  The math mode runs on Chat Completions.
- The effort was on this list.  Measured on the Lounge (2026-11-19): from the spec it never reaches Azure for a `gpt-6.x` name, and pinned at the gateway it does.  See "The effort column is a wish" above.
- That a second turn reads the prompt from cache.
- What `contextCost` shows.  The modes now run on the gateway's own names, which LibreChat's price table doesn't know, so the composer shows either no price or a default rate.  Nobody has looked.  Either way it is not the cost of record: the gateway's spend rows are.
- How 0.8.8 behaves at the window's edge with summarization left at its default.  At 128,000 tokens the bench's prompts never reach it.
