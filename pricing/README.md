# pricing: the benchmark report's math, as an MCP server

What a prompt, a usage report or an agent loop costs on ChatGPT Edu's credits and on the API, from the benchmark's measured findings.  The testbench's chat calls it as tools; the full report is a page it hosts.

| File | What it is | Whose |
|---|---|---|
| `pricing.py` | All the math, standard library only: rates, the per-mode token assumptions, reading the three report shapes, Edu against the API, break-even, the agent-loop calculator, the report as markdown, and the tool descriptions people see | pedagogy |
| `findings.json` | The measured findings, dated.  Written by the benchmark's report build; never edited by hand | pedagogy |
| `search.json` | What search turns measured through this testbench's own chat.  Written by `bench/search_findings.py` from `bench/run_modes.py` runs; never edited by hand | plumbing |
| `report.html` | The full report, with its in-browser calculator.  Also a build output | pedagogy |
| `test_pricing.py` | Holds `pricing.py` to the numbers the report page shows | pedagogy |
| `server.py`, `Dockerfile` | The MCP server: thin wrappers over `pricing.py`, and `/report/` | MCP servers |

## The tools

| Tool | Wraps |
|---|---|
| `price_prompt(mode, input_tokens, output_tokens, cached_share)` | `pricing.price_prompt` |
| `price_usage(report, months, cached_share, mode_overrides)` | `pricing.price_usage` |
| `price_agent_loop(pages, tokens_per_page, thinking_tokens, answer_tokens, model)` | `pricing.price_agent_loop` |
| `price_search(people, chats_per_person_month, search_share, followups, level, instead, model)` | `pricing.price_search` |
| `findings(topic)` | `pricing.findings` |
| `report(sections, ...)` | `pricing.report`, plus a link to `/report/` |

Their descriptions are `pricing.DESCRIPTIONS`; use them as written.  A pasted report is read in memory and dropped: no secrets, no gateway key, no model calls, nothing on disk.  Cap `report` text at about 200 KB and send bigger files to the page, which reads them in the browser; copying a large file into tool arguments costs the model tens of thousands of output tokens anyway.

## Two things to know

- **Mini** is the reasoning-mini models.  It is free on Edu, as we understand the billing (not yet confirmed by OpenAI), and its API tokens sit halfway between Instant's and Thinking's.
- **The credit bill** prices chat both ways only when it lists Instant prompts.  Token-billed use on it (Codex) is already at the API's list price, so it is reported, not compared.

## Updating the numbers

Re-run the benchmark's report build, then copy its `findings.json` and `report.html` here and run the tests:

    python3 -I test_pricing.py
    PRICING_SAMPLES=<folder with the two sample reports> python3 -I test_pricing.py   # the page's own numbers

The sample reports are real usage and stay out of this repo.

## Updating what search costs

`price_search` multiplies measured turns; it never guesses one.  To measure again, on a box with the Search mode on (`bench/run_modes.py` says how it asks and meters):

    python3 -I testbench/bench/run_modes.py --modes instant,thinking,search --questions testbench/bench/search.jsonl --timeout 600
    python3 -I testbench/bench/search_findings.py --where "<the box, and which search engines answered>" testbench/bench/results/<run>.jsonl > testbench/pricing/search.json

A run of the nine questions costs about fifty cents on Foundry.  How many steps a search turn takes depends on what the search engines return, and that depends on the box's address, so a run at work is worth more than one at home.  The tokens are priced at `findings.json`'s rates, cache writes included: Foundry bills writing gpt-6.2's prompt cache above the input rate, and a search turn writes a lot of it.
