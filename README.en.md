<div align="center">

# sessionfree

[中文](./README.md) | **English**

</div>

Cross-agent session history sharing: read the session history of any AI coding
agent on your machine and convert it, **verbatim**, into another agent's session
format, so the conversation can be loaded and (depending on the target agent)
resumed in the destination tool. The verified resume status of each target is
listed in the table below.

Supported agents: `hermes` / `dsh` / `codex` / `pi` / `openclaw` / `claude` (Claude Code)

It also provides **session distillation (distill)**: mine the session history
for reusable, worth-keeping knowledge (fixes / commands / pitfalls / decisions /
preferences), store it as structured JSON, and optionally render it or write it
back into an agent's memory. See "Distilling sessions" below.

Pure Python, no hard third-party dependencies (reading/writing dsh's zstd
sessions requires the `zstandard` package or the system `zstd` CLI).

## Installation

On macOS, Homebrew Python is protected by PEP 668 (externally-managed), so you
cannot `pip install` into the system environment. Use one of these instead:

```bash
# Option 1: venv (recommended; code changes take effect immediately)
python3 -m venv ~/.venvs/sessionfree
source ~/.venvs/sessionfree/bin/activate
pip install -e .            # installs the `sfree` command
pip install zstandard       # optional: dsh sessions are zstd-compressed

# Option 2: pipx (global command, no venv activation needed)
brew install pipx
pipx ensurepath
pipx install --editable .
```

You can also run it without installing:

```bash
python3 -m sessionfree.cli <subcommand>
```

## Quick start

```bash
# 1. Show how many sessions each agent has
sfree list

# 2. Inspect a session
sfree show dsh <session-id>
sfree show hermes <session-id> --md

# 3. Migrate: dsh session -> hermes (single step)
sfree migrate dsh <session-id> --to hermes --as-id my_first_import

# 4. Migrate to file-based agents (claude / codex / pi / dsh / openclaw)
sfree migrate hermes <session-id> --to claude --cwd /path/to/project
sfree migrate pi <session-id> --to codex

# 5. Batch migration: every session under one cwd
sfree migrate dsh --all --to hermes --filter-cwd /path/to/project
sfree migrate hermes --all --to claude --filter-cwd /path/to/project --days 30 --max 10 --dry-run
sfree migrate pi --all --to json --out ./exports            # batch export to plain JSON

# 6. Export to plain JSON (any agent)
sfree convert dsh <session-id> --to json --out ./exports
sfree migrate hermes <session-id> --to json --out ./exports   # export in one step

# 7. Read from an explicit source file (default: standard location by id)
sfree migrate dsh --file /path/to/session.v3.jsonl.zstd --to hermes
sfree convert pi --file /path/to/session.jsonl --to json --out ./exports
sfree migrate hermes <session-id> --file /path/to/state.db --to claude   # hermes is a DB; an id is still required
```

The exported format is `sessionfree.json.v1`: UTF-8, pretty-printed, lossless,
with every message's content blocks, tool calls, timestamps, model and token
statistics. It can be read directly, archived, or fed to other tools
(e.g. `sfree import json ./exports --out ./dir` copies it anywhere).

After migration, resume the conversation in the target agent.
Resume entry points and **verified status** per target:

| Target | Resume entry | Verified status |
|---|---|---|
| dsh | `dsh` workspace session list | ✅ end-to-end migration + resume verified |
| hermes | `hermes` session list (or `hermes --resume <id>`) | ✅ end-to-end migration + resume verified |
| codex | `codex exec resume <id> "..."` (non-interactive) or `codex resume` | ✅ session loads and resumes; requires a valid codex API key to finish a turn |
| pi | `pi --continue` / `pi -p -c` | ✅ session loads; requires the pi provider to be logged in |
| claude | `claude --resume` | ⚠️ session file is generated with a correct format, but `claude --resume` does not recognize it yet (session discovery needs adaptation) |
| openclaw | run `openclaw doctor --fix` first to import legacy files into SQLite | resume not tested yet |

> Resume test summary: **dsh and hermes are verified end-to-end** (migrated
> history + a new turn, with a real model reply). For **codex and pi**, the
> target agent loads the migrated session and starts a resume, but the LLM
> turn stops at missing API keys / login — an environment issue, not a
> migration defect. **claude's resume entry is not working yet**; its session
> discovery mechanism still needs adaptation.

> ⚠️ **Stop dsh before migrating into it.** A running dsh keeps an in-memory
> seq counter for session events; overwriting its session files externally
> makes it flush a seq-gapped (corrupt) log on the next turn
> (`corrupt session log: seq gap`). sfree detects a listener on port 3080 and
> refuses to write. Correct flow: **stop dsh → sfree migrate → start dsh again**.

## Commands

```
sfree list [agent] [--days N]                 # list sessions (optionally within N days)
sfree show <agent> <session-id> [--json|--md] # print a session
sfree convert <src> <session-id> --to <dst> [--out DIR]
sfree import <dst> <artifact-dir> [--dry-run]
sfree migrate <src> <session-id> --to <dst>   # convert + import in one step
sfree distill <agent> [<session-id>|--all] [--llm]  # mine reusable knowledge from history
sfree render <agent> [--store PATH] [--out FILE]    # render into a knowledge block
sfree land hermes [--write]                   # write into hermes memory (preview by default)
```

Besides the 6 agents, `--to` also accepts `json`: export any agent's session
as plain JSON (`sessionfree.json.v1`, lossless, UTF-8, pretty-printed).

Common options:

- `--file <path>` read the source session from an explicit file instead of the standard location (`.zstd` for dsh, `.jsonl` for pi/claude/codex, `state.db` for hermes; hermes needs `session-id` too since it is a whole-database file)
- `--as-id <id>` set the new session id (default: random UUID; ignored in batch mode)
- `--cwd <dir>` override the working directory (hermes sessions do not record cwd)
- `--title <t>` override the title
- `--model <m>` override the model name
- `--dry-run` only print what would be written, without writing
- `--agent <id>` openclaw target agent id (default: `main`)
- `--include-plugin-messages` dsh source: keep the per-turn injected runtime context (sandbox/approval policy) messages

Batch options (with `--all`):

- `--filter-cwd <path>` only sessions whose cwd starts with this path
- `--days N` only sessions updated within N days
- `--max N` at most N sessions
- `--out DIR` json target: output directory for batch plain-JSON export

Batch migration converts session by session, then installs into the target in
one pass (a single official batch import for hermes; all files at once for
file-based agents). One failing session does not affect the others; a summary
is printed at the end.

## Distilling sessions

Beyond moving sessions between agents, sessionfree can **mine the session
history for reusable, worth-keeping knowledge** and store it as structured JSON,
then render it into a knowledge block or write it back into an agent's memory.

It complements migration: `migrate` does lossless format conversion; `distill`
does *refinement* — dropping one-off chatter and intermediate steps, keeping
only soft knowledge: bug fixes, commands, pitfalls, decisions, preferences.

### Pipeline (rules + program pre-filter + LLM, hybrid)

```
session IR ─rules─▶ candidates ─reduce─▶ clean candidates ─scorer(heuristic/LLM)─▶ distilled items
                                                                                   │
                                               DistillStore ◀─merge(dedup + conflict)─┘
```

- **rules** (high recall): locate 5 signal types from the IR — command / bugfix / pitfall / decision / preference. Locate only, don't interpret.
- **reduce** (pure program, zero cost): drop throwaway scripts, tool-output noise, session-scoped instructions, inspection commands; collapse near-duplicates. Cuts the candidate set by an order of magnitude.
- **scorer** (pluggable):
  - `HeuristicScorer` (default, offline) — fills fields mechanically; fast, no judgment.
  - `LLMScorer` — asks a model to judge reuse value, rewrite title/summary, and normalize subjects semantically. Candidates are batched **globally and run concurrently**, not one tiny per-session batch at a time.
- **merge**: fingerprint dedup (idempotent) + conflict resolution by subject/stance (below).

### Commands

```bash
# 1. Distill a single session -> JSON
sfree distill hermes <session-id> --store ~/.sessionfree/hermes.distill.json

# 2. Distill every session (optionally filtered); reduce pre-filter is on by default
sfree distill hermes --all --days 30 --max 50
sfree distill hermes --all --filter-cwd /path/to/project

# 3. Enable LLM scoring (configure first, see below). --rebuild rebuilds, --concurrency parallelizes
sfree distill hermes --all --llm --rebuild --concurrency 8

# 4. Write an LLM config template
sfree distill --init-config

# 5. Render active items into an agent-neutral Markdown knowledge block
sfree render hermes
sfree render hermes --min-score 0.7 --type decision --type pitfall --out knowledge.md

# 6. Write into hermes memory (preview by default; --write to apply, auto-backup)
sfree land hermes            # preview what would be added/removed
sfree land hermes --write    # actually write to ~/.hermes/memories/
```

Common `distill` options:

- `--llm [provider]` enable LLM scoring, optionally naming a provider (default: config `active`)
- `--concurrency N` number of LLM batches to run in parallel (default 6)
- `--rebuild` ignore the cursor and reprocess a session, replacing its old items (fingerprints keep it idempotent)
- `--min-score N` drop items below reuse score N
- `--no-reduce` skip the program-side pre-filter (keep all raw candidates)
- `--filter-cwd / --days / --max` batch filters
- `--store <path>` store path (default `~/.sessionfree/<agent>.distill.json`)

### LLM configuration

`sfree distill --init-config` writes a template at
`~/.sessionfree/distill.config.json` with provider presets; pick one and fill
in the params:

```json
{
  "active": "ollama",
  "batch_size": 20,
  "concurrency": 6,
  "providers": {
    "openai-compatible": {"kind": "openai", "base_url": "https://your-endpoint/v1", "api_key": "${env:LLM_API_KEY}", "model": "your-model"},
    "deepseek": {"kind": "openai", "base_url": "https://api.deepseek.com/v1", "api_key": "", "model": "deepseek-chat"},
    "ollama":   {"kind": "openai", "base_url": "http://localhost:11434/v1", "api_key": "ollama", "model": "qwen2.5"},
    "custom-cmd": {"kind": "cmd", "command": "your-scorer --model x"}
  }
}
```

- `kind: openai` — calls an OpenAI-compatible `/chat/completions` (OpenAI, DeepSeek, Moonshot, Ollama, vLLM, etc.).
- `kind: cmd` — pipes the batch JSON to an external command's stdin and reads scored JSON from stdout (fully decoupled, vendor-agnostic).
- `${env:VAR}` references an environment variable, so secrets need not live in the file.
- Prefer a **fast non-reasoning model** (reasoning models waste tokens on a scoring task and inflate per-batch latency).

### Incremental & idempotent

- **cursor (watermark)**: each session remembers the last processed message id and only processes newer messages next time.
- **fingerprint**: every signal is hashed by `session + type + trigger message ids`; reprocessing never produces duplicates, so distillation is idempotent.
- `--rebuild` clears a session's cursor and old items, then recomputes, healing cross-session supersede references.

### Conflict resolution (opinions change)

Opposing opinions about the same `subject` (e.g. first "A is bad", later "A is
good") are not overwritten/deleted; instead:

- the newer is marked `active`, the older `superseded`, with a `supersedes` / `superseded_by` chain;
- queries/rendering show only `active` (the current view) by default; history is traceable along the chain;
- different `condition`s are not a conflict — both are kept;
- when undecidable, the item is marked `needs_confirmation` rather than silently picking one.

### Output format

`sessionfree.distill.v1`: each item has human-facing fields
(`title/summary/why/how_to_apply`) plus machine fields
(`type/score/subject/stance/status/supersedes/evidence/fingerprint`);
`evidence` traces back to the source session and message ids.

## Supported storage formats

| Agent | Location | Format |
|---|---|---|
| claude | `~/.claude/projects/<cwd-encoded>/*.jsonl` | JSONL (`user`/`assistant`/`system` entries) |
| codex | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` + `~/.codex/session_index.jsonl` | JSONL (`session_meta`/`event_msg`/`response_item`) |
| dsh | `~/.dsh/sessions/<cwd-encoded>/<sid>/session.v3.jsonl.zstd` + `~/.dsh/storages/workspace.json` | zstd-compressed JSONL event stream |
| hermes | `~/.hermes/state.db` (SQLite `sessions`/`messages` tables, incl. profiles) | SQLite |
| openclaw | `~/.openclaw/agents/<id>/agent/openclaw-agent.sqlite` (current) / `sessions/sessions.json` + transcripts (legacy) | SQLite / JSON |
| pi | `~/.pi/agent/sessions/<cwd-encoded>/<timestamp>_<sid>.jsonl` + `pi-web-session-index.json` | JSONL event stream |

Notes:

- **hermes import** uses the official `SessionDB.import_sessions`; hermes
  itself handles schema, counters, and full-text indexing, so imported
  sessions are identical to native ones.
- **openclaw writes the legacy format** (`sessions.json` + transcript JSONL);
  the official migration path is `openclaw doctor --fix`, which imports into
  SQLite automatically.
- **dsh writes** the canonical `session.v3.jsonl.zstd` event stream and keeps
  the `workspace.json` registry and `session_projcache` summary in sync, so
  dsh can list the sessions directly.

> Note: paths starting with `~` are conventions; the code resolves them via
> `Path.home()` and never hardcodes any user directory.

## Fidelity

- User/assistant/tool/system messages, text, thinking/reasoning content, tool
  calls and tool results, timestamps, model names, and usage/token statistics
  are all preserved as far as the target format allows.
- Agent-specific runtime-injected content (e.g. dsh's per-turn sandbox policy
  snapshots, Claude's attachment/mode entries) is not migrated by default to
  avoid polluting the target session.
- Content types unsupported by the target are downgraded to plain text (e.g.
  `[tool_use: name(args)]`); dsh has no separate tool role, so tool results are
  folded into `user/message` events — a format mapping, not data loss.

## Project layout

```
sessionfree/
  model.py      # unified intermediate representation (IR): Session / Message / Block
  common.py     # path encoding, timestamps, zstd, jsonl helpers
  readers/      # one reader per agent (claude/codex/dsh/hermes/openclaw/pi)
  writers/      # one writer per agent (render + install)
  distill/      # session distillation: mine reusable knowledge from history
    rules.py      # coarse rules, locate 5 candidate types
    reduce.py     # program pre-filter, drop noise + collapse near-dups
    scorer.py     # scorers: HeuristicScorer / LLMScorer (pluggable, concurrent)
    schema.py     # sessionfree.distill.v1 data model + conflict resolution
    pipeline.py   # orchestration + incremental cursor + idempotency
    render.py     # active items -> agent-neutral knowledge block
    targets.py    # landing: write into hermes memory (reconcile + backup)
    config.py     # LLM provider config
  cli.py        # command-line entry point
```

## How it works

```
source agent storage ─reader─▶ IR (Session/Message/Block) ─writer.render─▶ target-format files
                                                                          │
                                         target agent storage ◀─writer.install─┘
                                         (file-based: direct write; hermes: official import API)
```

The IR keeps content at block level (text/thinking/reasoning/tool_use/tool_result);
conversion only maps formats and never changes the conversation content.

## License

[MIT](./LICENSE)