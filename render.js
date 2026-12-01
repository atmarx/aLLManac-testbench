// The testbench's librechat.yaml, written from this module's prompts and the
// container's environment every time the container starts.
//
// LibreChat fills ${VAR} only in some fields (an endpoint's apiKey and
// baseURL among them), never in a model spec's model or promptPrefix.  So the
// parts a box chooses are filled here, and the secrets stay ${VAR} for
// LibreChat to fill itself: the gateway key never lands in the file.
//
// It runs inside the pinned LibreChat image (compose.yml), so it checks the
// file it wrote against that image's own config schema, the same strict parse
// LibreChat runs at boot, and exits non-zero rather than let a bad file start.
//
//   node render.js [out]      default out: /tmp/testbench/librechat.yaml
"use strict";
const fs = require("fs");
const path = require("path");

const env = process.env;
const out = process.argv[2] || "/tmp/testbench/librechat.yaml";
const q = (s) => JSON.stringify(String(s)); // a JSON string is a YAML double-quoted scalar

function need(name, fallback) {
  const v = (env[name] ?? "").trim() || fallback;
  if (!v) {
    console.error(`testbench: ${name} is empty.  Set it in the box's .env (env.snippet says what it is).`);
    process.exit(1);
  }
  return v;
}

function flag(name, fallback) {
  const v = (env[name] ?? "").trim().toLowerCase();
  if (v === "") return fallback;
  if (v === "true" || v === "1") return true;
  if (v === "false" || v === "0") return false;
  console.error(`testbench: ${name} is ${JSON.stringify(env[name])}; use true or false.`);
  process.exit(1);
}

const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

// The kit's placeholders, filled the same way the direct-API bench filled them.
const fills = {
  "[ASSISTANT_NAME]": need("TESTBENCH_ASSISTANT_NAME"),
  "[INSTITUTION_NAME]": need("TESTBENCH_INSTITUTION_NAME"),
  "[INTENDED_AUDIENCES]": need("TESTBENCH_AUDIENCES"),
};

// The math mode's own slot: where a person can run the program it hands them
// for an SVG, a PDF or a sharper figure.  A box with a JupyterHub names it;
// without one the sentence says what any Python needs, which is our four
// packages, so the program runs as it stands either way.
const jupyterhub = (env.TESTBENCH_JUPYTERHUB_URL ?? "").trim();
if (jupyterhub && !/^https?:\/\/[^\s"<>\[\]]+$/.test(jupyterhub)) {
  console.error(`testbench: TESTBENCH_JUPYTERHUB_URL is ${JSON.stringify(jupyterhub)}; use an http(s):// address, or leave it empty.`);
  process.exit(1);
}
// The hub can open the chat's own programs too (errands/compute/store.py): with
// TESTBENCH_KEEP_PROGRAMS on, the compute server is sent who's asking
// (X-User-Email, below), saves each program for that person a week, and its
// answer links to it in this hub.  So it needs the hub named.
const keepPrograms = (env.TESTBENCH_KEEP_PROGRAMS ?? "off").trim().toLowerCase() === "on";
if (keepPrograms && !jupyterhub) {
  console.error("testbench: TESTBENCH_KEEP_PROGRAMS is on and TESTBENCH_JUPYTERHUB_URL is empty.  The links it makes open in that hub, so name it first.");
  process.exit(1);
}
fills["[WHERE_THE_PROGRAM_RUNS]"] = jupyterhub
  ? `in the JupyterHub at ${jupyterhub}`
  : "anywhere Python has matplotlib, numpy, scipy and sympy";

// A benchmark mode is the kit's base prompt plus its overlay.  The pricing
// mode isn't a benchmark mode: its prompt is its own file alone.
//
// run_python's own sections (when to run a program, the tool, figures, what it
// can't do, checking) are one file, prompts/run-python.txt, and [RUN_PYTHON]
// is where a prompt takes them in.  The math mode's prompt has the marker
// between its role and its style.  A benchmark mode a box has given the tool
// (TESTBENCH_COMPUTE_MODES, below) gets prompts/with-python.txt after its own
// overlay: a short lead-in, then the same sections.
// The errands' prompt sections live with the errands (errands/prompts,
// mounted at /errands-prompts); the testbench's own are in prompts/ here.
const ERRAND_PROMPTS = new Set(["search.txt", "compute.txt", "run-python.txt", "with-python.txt", "draw.txt"]);
const errandPrompts = (env.TESTBENCH_ERRAND_PROMPTS ?? "/errands-prompts").trim();

function prompt(mode, withBase = true, withPython = false, withDraw = false) {
  const dir = path.join(__dirname, "prompts");
  const read = (name) => fs.readFileSync(path.join(ERRAND_PROMPTS.has(name) ? errandPrompts : dir, name), "utf8");
  const own = read(`${mode}.txt`);
  let text = withBase ? read("base.txt") + "\n\n" + own : own;
  if (withPython) text = text.replace(/\s+$/, "") + "\n\n" + read("with-python.txt");
  if (withDraw) text = text.replace(/\s+$/, "") + "\n\n" + read("draw.txt");
  if (text.includes("[RUN_PYTHON]")) text = text.split("[RUN_PYTHON]").join(read("run-python.txt").replace(/\s+$/, ""));
  for (const [k, v] of Object.entries(fills)) text = text.split(k).join(v);
  const left = text.match(/\[[A-Z_]+\]/g);
  if (left) {
    console.error(`testbench: prompts/${mode}.txt still has ${[...new Set(left)].join(", ")} after filling.`);
    process.exit(1);
  }
  // The date goes LAST, so everything ahead of it is the same bytes every day
  // and the provider can cache it.  {{current_date}}, never
  // {{current_datetime}}: a clock in the prompt changes it every request,
  // and nothing before the clock would ever be read from cache again.
  return text.replace(/\s+$/, "") + "\n\nToday's date is {{current_date}}.";
}

// The pricing mode is optional: with TESTBENCH_PRICING_MODEL unset, a box
// gets the three benchmark modes and nothing else, as before.  Set, a fourth
// mode carries the pricing service's tools.  They ride only there, because
// tool schemas ride every turn and the three benchmark modes must keep the
// token counts they were measured at.
const pricingOn = (env.TESTBENCH_PRICING_MODEL ?? "").trim() !== "";
const PRICING_SERVER = "pricing";

// The math mode, the same way: TESTBENCH_COMPUTE_MODEL set, a mode whose turns
// carry the compute service's one tool, run_python.  The service sits behind
// its own compose profile (it needs Landlock ABI 6), so a box turns on both.
const computeOn = (env.TESTBENCH_COMPUTE_MODEL ?? "").trim() !== "";
const COMPUTE_SERVER = "python";

// The search mode, the same way: TESTBENCH_SEARCH_MODEL set, a mode whose
// turns carry the web errand's tools (web_search, read_page, weather; which
// of them is TESTBENCH_SEARCH_TOOLS).  The errand has its own profile
// (errands-web: the service, its egress proxy and the search engine), so a
// box turns on both.  The open web enters
// a turn only in this mode, and the edge's image wall (no_remote_images in
// caddy/testbench.caddy) must be on before it does.
const searchOn = (env.TESTBENCH_SEARCH_MODEL ?? "").trim() !== "";
const searchTools = (env.TESTBENCH_SEARCH_TOOLS ?? "web_search,read_page,weather").split(",").map((t) => t.trim()).filter(Boolean);
const WEB_TOOLS = ["web_search", "read_page", "weather"];
if (searchOn && (!searchTools.length || searchTools.some((t) => !WEB_TOOLS.includes(t)))) {
  console.error(`testbench: TESTBENCH_SEARCH_TOOLS takes any of ${WEB_TOOLS.join(", ")}, with commas between.`);
  process.exit(1);
}
const SEARCH_SERVER = "web";

// The three benchmark modes can carry run_python too, on a box that asks for
// it: TESTBENCH_COMPUTE_MODES names them (instant, thinking, pro).  Empty,
// they stay bare and keep the token counts they were measured at.  A mode
// named here sends the tool's schema and the run_python sections on every
// turn, about 1,900 tokens more, and it is no longer the mode that was
// measured: its rows in the ledger don't compare with the bench's.
const BENCH = ["instant", "thinking", "pro"];
const pythonModes = [...new Set((env.TESTBENCH_COMPUTE_MODES ?? "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean))];
const strangers = pythonModes.filter((k) => !BENCH.includes(k));
if (strangers.length) {
  console.error(`testbench: TESTBENCH_COMPUTE_MODES names ${strangers.join(", ")}; it takes any of ${BENCH.join(", ")}, with commas between.`);
  process.exit(1);
}
// draw, the images errand's one tool, the same way: TESTBENCH_DRAW_MODES names
// the benchmark modes that carry it, and needs errands-images running.  Off
// by default for the same reason: the schema and prompts/draw.txt ride every
// turn of a mode that carries it, and each picture is a cent or more.
const drawModes = [...new Set((env.TESTBENCH_DRAW_MODES ?? "").split(",").map((s) => s.trim().toLowerCase()).filter(Boolean))];
const drawStrangers = drawModes.filter((k) => !BENCH.includes(k));
if (drawStrangers.length) {
  console.error(`testbench: TESTBENCH_DRAW_MODES names ${drawStrangers.join(", ")}; it takes any of ${BENCH.join(", ")}, with commas between.`);
  process.exit(1);
}
const drawOn = drawModes.length > 0;
const IMAGES_SERVER = "images";
if (pythonModes.length && !computeOn) {
  console.error("testbench: TESTBENCH_COMPUTE_MODES is set and the math mode is off.  Set TESTBENCH_COMPUTE_MODEL and add errands-compute to COMPOSE_PROFILES first: the modes share its service.");
  process.exit(1);
}

const modes = [
  { key: "instant", label: "Instant", model: "gpt-6.2-sol", effort: "low", responses: false,
    description: "Quick answers for everyday questions." },
  { key: "thinking", label: "Thinking", model: "gpt-6.2-sol", effort: "high", responses: false,
    description: "Takes longer and reasons through harder problems." },
  { key: "pro", label: "Pro", model: "gpt-6.2-astra", effort: "high", responses: true,
    description: "The strongest model, for difficult work where quality matters most." },
  ...(pricingOn ? [{ key: "pricing", label: "Cost calculator", model: "", effort: "medium", responses: false,
    description: "What a prompt or a usage report costs on Edu and on the API, from the testbench's measurements.",
    base: false, mcp: [PRICING_SERVER] }] : []),
  ...(computeOn ? [{ key: "compute", label: "Math & graphs", model: "", effort: "high", responses: false,
    description: "Works a problem by writing and running Python, and draws the graphs.",
    base: false, mcp: [COMPUTE_SERVER] }] : []),
  ...(searchOn ? [{ key: "search", label: "Search", model: "", effort: "medium", responses: false,
    description: "Searches the open web, reads the pages, and says where each answer came from.",
    base: false, mcp: [SEARCH_SERVER] }] : []),
].map((m) => {
  const P = `TESTBENCH_${m.key.toUpperCase()}`;
  const effort = need(`${P}_EFFORT`, m.effort);
  if (!EFFORTS.includes(effort)) {
    console.error(`testbench: ${P}_EFFORT is ${JSON.stringify(effort)}; use one of ${EFFORTS.join(", ")}.`);
    process.exit(1);
  }
  const context = Number(need(`${P}_CONTEXT`, "128000"));
  if (!Number.isInteger(context) || context < 4096) {
    console.error(`testbench: ${P}_CONTEXT must be a whole number of tokens, at least 4096.`);
    process.exit(1);
  }
  const python = pythonModes.includes(m.key);
  const draws = drawModes.includes(m.key);
  const mcp = [...(m.mcp ?? []), ...(python ? [COMPUTE_SERVER] : []), ...(draws ? [IMAGES_SERVER] : [])];
  return { ...m, model: need(`${P}_MODEL`, m.model), effort, context,
           mcp: mcp.length ? mcp : undefined,
           responses: flag(`${P}_RESPONSES`, m.responses), prefix: prompt(m.key, m.base !== false, python, draws) };
});

const anyTools = pricingOn || computeOn || searchOn || drawOn;
const endpoint = need("TESTBENCH_ENDPOINT_NAME", "Testbench");
const stepLimit = Number(need("TESTBENCH_STEP_LIMIT", "40"));
if (!Number.isInteger(stepLimit) || stepLimit < 10) {
  console.error(`testbench: TESTBENCH_STEP_LIMIT is ${JSON.stringify(env.TESTBENCH_STEP_LIMIT)}; use a whole number of steps, 10 or more.`);
  process.exit(1);
}
const models = [...new Set(modes.map((m) => m.model))];

const specs = modes.map((m, i) => `    - name: ${q(m.key)}
      label: ${q(m.label)}
      description: ${q(m.description)}
      order: ${i}${i === 0 ? "\n      default: true" : ""}${m.mcp ? `\n      mcpServers: [${m.mcp.map(q).join(", ")}]` : ""}
      preset:
        endpoint: ${q(endpoint)}
        model: ${q(m.model)}
        reasoning_effort: ${q(m.effort)}
        useResponsesApi: ${m.responses}
        maxContextTokens: ${m.context}
        promptPrefix: ${q(m.prefix)}`).join("\n");

// The tool servers: compose network names, no secrets, and an identity header
// only where the server needs one: the web and images errands always, and the
// compute server only when it keeps programs for the hub (TESTBENCH_KEEP_PROGRAMS).  /mcp with no trailing slash: a slash
// gets a 307 the client won't follow.  allowedDomains gates declared servers
// too, and lists each host a URL names; allowedAddresses lets LibreChat's
// SSRF guard past a private address.
function serverUrl(name, fallback) {
  const url = need(name, fallback);
  const u = new URL(url);
  if (u.pathname.endsWith("/")) {
    console.error(`testbench: ${name} ends in a slash; the server answers that with a 307 LibreChat won't follow.`);
    process.exit(1);
  }
  return { url, host: u.hostname, hostPort: `${u.hostname}:${u.port || (u.protocol === "https:" ? 443 : 80)}` };
}

function mcpBlock() {
  const servers = [
    ...(pricingOn ? [{ key: PRICING_SERVER, ...serverUrl("TESTBENCH_PRICING_URL", "http://testbench-pricing:8080/mcp"),
      title: "Pricing", description: "The testbench's cost calculator and measured findings.",
      timeout: null }] : []),
    // timeout: a call may wait 10 s for a slot and then run for the worker's
    // 45 s wall clock.  Unset, LibreChat 0.8.8 passes none and the MCP SDK's
    // 60 s applies, which that leaves almost no room under.
    ...(computeOn ? [{ key: COMPUTE_SERVER, ...serverUrl("TESTBENCH_COMPUTE_URL", "http://errands-compute:8080/mcp"),
      title: "Python", description: "Runs a short Python program in a sealed sandbox and returns its output and figures.",
      timeout: 90000, identity: keepPrograms }] : []),
    // Always told who's asking: a result's id opens only for the person whose
    // search returned it (errands/web/server.py).  timeout: a page read through the
    // proxy can take 15 s a hop, and a PDF 20 s more to read.
    ...(searchOn ? [{ key: SEARCH_SERVER, ...serverUrl("TESTBENCH_SEARCH_URL", "http://errands-web:8080/mcp"),
      title: "Web", description: "Searches the open web and reads the pages its searches return.",
      timeout: 90000, identity: true, tools: searchTools }] : []),
    // Always told who's asking: each picture is a ledger row under that person
    // (errands/images/server.py).  timeout: the image model takes up to half a
    // minute, and the service waits up to two.
    ...(drawOn ? [{ key: IMAGES_SERVER, ...serverUrl("TESTBENCH_IMAGES_URL", "http://errands-images:8080/mcp"),
      title: "Images", description: "Draws one picture from a description.",
      timeout: 150000, identity: true }] : []),
  ];
  return `
mcpSettings:
  allowedAddresses: [${servers.map((s) => q(s.hostPort)).join(", ")}]
  allowedDomains: [${servers.map((s) => q(s.host)).join(", ")}]

mcpServers:
${servers.map((s) => `  ${s.key}:
    type: streamable-http
    url: ${q(s.url)}
    title: ${q(s.title)}
    description: ${q(s.description)}${s.timeout ? `\n    timeout: ${s.timeout}` : ""}${s.identity || s.tools ? `
    headers:` : ""}${s.identity ? `
      # Who's asking: the chat fills it, never the model.
      X-User-Email: "{{LIBRECHAT_USER_EMAIL}}"` : ""}${s.tools ? `
      # Which of the errand's tools this mode offers (errands/README.md).
      X-Errands-Tools: ${q(s.tools.join(","))}` : ""}
    # Never offered in the chat's menu: only a mode that pins it carries it.
    chatMenu: false`).join("\n")}
`;
}

const yaml = `# GENERATED by testbench/render.js at container start.  Edit the module's
# prompts or the box's .env, not this file; it is rewritten on every start.
version: 1.3.17
cache: true

registration:
  socialLogins: ["openid"]

# The modes are the whole picker.  With a spec list, LibreChat turns
# modelSelect, parameters and presets off unless told otherwise; here off is
# what we want, so a person can't pick a bare model or change a mode's prompt
# or effort.  enforce: every request must name one of the specs.
interface:
  modelSelect: false
  parameters: false
  presets: false
  agents:
    use: false
    create: false
    share: false
    public: false
  peoplePicker:
    users: false
    groups: false
    roles: false
  marketplace:
    use: false
  # use: a spec's own server needs the person to hold MCP use, or its tools
  # are dropped from the turn.  With it on, the chat's server menu offers only
  # servers whose chatMenu isn't false, and every server here is.  Nobody
  # can add one: create, share and public stay off.
  mcpServers:
    use: ${anyTools}
    create: false
    share: false
    public: false
  prompts: false
  bookmarks: false
  memories: false
  multiConvo: false
  runCode: false
  webSearch: false
  fileSearch: false
  sharedLinks: false
  skills: false
  # What each turn cost, in the chat itself.  LibreChat prices a GPT point
  # release by its family; the gateway's spend rows stay the meter of record.
  contextUsage: true
  contextCost: true
  # The testbench's own notice (NOTICE.md), which the pricing service serves
  # at /privacy on this host; testbench.caddy routes it.
  privacyPolicy:
    externalUrl: ${q(need("DOMAIN_CLIENT").replace(/\/+$/, "") + "/privacy")}
    openNewTab: true

memory:
  disabled: true

# No uploads.  On an endpoint with no agents behind it, disabled is safe here
# (on an agent's provider it would also hide the agent's own knowledge).
fileConfig:
  endpoints:
    ${q(endpoint)}:
      disabled: true

modelSpecs:
  enforce: true
  prioritize: true
  list:
${specs}

endpoints:
  custom:
    - name: ${q(endpoint)}
      # The box's gateway, with this module's own key, so every turn is a
      # spend row with the person's email on it.
      apiKey: "\${TESTBENCH_GATEWAY_KEY}"
      baseURL: "\${TESTBENCH_GATEWAY_URL}"
      headers:
        x-litellm-end-user-id: "{{LIBRECHAT_USER_EMAIL}}"
      models:
        default: [${models.map(q).join(", ")}]
        fetch: false
      # Off: a title is one more model call on every new chat, a spend row
      # that isn't the person's question, and a hung title call holds the
      # next turn open until it 500s.
      titleConvo: false
      modelDisplayLabel: ${q(endpoint)}

  agents:
    disableBuilder: true
    # tools: without it an ephemeral chat's MCP tools are filtered out of the
    # turn.  The builder stays off, so only a spec can attach one.
    capabilities: [${anyTools ? q("tools") : ""}]
    # A runaway ceiling, not a budget (xram, 12-01): 40 graph steps is about
    # 20 model calls, and the longest measured Search turn took 17.  At the
    # limit LibreChat ends the turn "unfinished" with a Continue button and no
    # final answer, so it should fire only on a turn that's looping.  The
    # prompts keep the average down (README, "The step ceiling").
    recursionLimit: ${stepLimit}
    maxRecursionLimit: ${stepLimit}
${anyTools ? mcpBlock() : ""}`;

fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, yaml);

// The same strict parse LibreChat runs at boot (its config loader), so a file
// it would refuse never gets as far as starting it.
// This file lives in the module, not in /app, so look for LibreChat's own
// packages where the image keeps them.
const fromApp = (name) => require(require.resolve(name, { paths: ["/app", process.cwd(), __dirname] }));
let schema;
try {
  schema = fromApp("librechat-data-provider").configSchema;
} catch {
  console.log(`testbench: wrote ${out} (not checked: librechat-data-provider isn't here)`);
  process.exit(0);
}
const parsed = fromApp("js-yaml").load(yaml);
const result = schema.strict().safeParse(parsed);
if (!result.success) {
  console.error("testbench: the rendered config fails LibreChat's schema:");
  for (const e of result.error.errors) console.error(`  ${e.path.join(".")}: ${e.message}`);
  process.exit(1);
}
// LibreChat is strict only at the top level: a misspelt key one level down
// is dropped without a word, and the setting it was meant to be never takes
// effect.  So anything written that the parse didn't keep is an error here.
function dropped(a, b, at = []) {
  if (a === null || typeof a !== "object") return [];
  if (b === null || typeof b !== "object") return [at.join(".")];
  return Object.keys(a).flatMap((k) => (k in b ? dropped(a[k], b[k], [...at, k]) : [[...at, k].join(".")]));
}
const lost = dropped(parsed, result.data);
if (lost.length) {
  console.error("testbench: LibreChat's schema would silently drop these keys:");
  for (const k of lost) console.error(`  ${k}`);
  process.exit(1);
}
console.log(`testbench: wrote ${out}: ${modes.map((m) => `${m.label}=${m.model}/${m.effort}${pythonModes.includes(m.key) ? "+python" : ""}${drawModes.includes(m.key) ? "+draw" : ""}`).join(", ")}`);
