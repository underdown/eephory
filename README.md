# Eephory

**Eephory** is a Hermes Agent plugin that injects relevant long-term memory context into your active session.

In neuroscience, *eephory* is the process where a retrieval cue (your current thought) reactivates a stored memory trace and brings it into conscious awareness. That's exactly what this plugin does: your message triggers a GBrain search, and the best-matching knowledge is injected into your working context before the LLM responds.

Born from [gbrosyne](https://github.com/ryanunderdown/gbrosyne) — itself a fork of the GBrain injection pattern — Eephory is a ground-up rewrite with relevance gating, self-learning feedback, and configurable injection controls.

## Quick Start

```bash
# Manual install
cp -r plugin ~/.hermes/plugins/eephory/
hermes plugins enable eephory
```

## How It Works

```
You type a message
       ↓
  pre_llm_call hook fires (every turn, with cooldown)
       ↓
  GBrain query via MCP (in-process dispatch, no subprocess)
       ↓
  Relevance filter (score > threshold?)
       ↓
  Token budget check (within max chars?)
       ↓
  Context injected into LLM prompt
       ↓
  Injection logged to eephory_feedback.ndjson
```

## Configuration

Environment variables you can set in `~/.hermes/.env` or per-session:

| Variable | Default | Description |
|----------|---------|-------------|
| `EEPHORY_THRESHOLD` | `0.5` | Minimum similarity score to inject (0.0–1.0) |
| `EEPHORY_TOP_K` | `3` | Max search results to consider (1–10) |
| `EEPHORY_MAX_CHARS` | `600` | Total context budget per injection |
| `EEPHORY_COOLDOWN_SECS` | `300` | Min seconds between injections (0 = every turn) |
| `EEPHORY_GBRAIN_PATH` | `gbrain` | Path to gbrain CLI |
| `EEPHORY_GBRAIN_DIR` | `/home/huxley/gbrain` | gbrain working directory |
| `EEPHORY_LOG_DIR` | `~/.hermes/data/` | Injection log destination |
| `EEPHORY_USE_MCP` | `1` | Use MCP tools instead of CLI subprocess (0=off) |

## Architecture

```
.hermes/plugins/eephory/
├── plugin.yaml        # Hermes plugin manifest
├── __init__.py        # Hook registration
├── core.py            # Search, filter, inject logic (wires v1.2 modules)
├── preprocess.py      # v1.2: Strip Discord prefix + filler, extract topic
├── topic_tagger.py    # v1.2: LLM-backed topic tagging for pages
├── read_tracker.py    # v1.2: Log-decay downweighting for exhausted pages
└── README.md          # This file

tests/
└── test_v12_modules.py  # 21 unit tests for v1.2 modules

.hermes/scripts/
└── eephory-feedback.sh  # Cron: checks injection hit rates

.hermes/data/
├── eephory_feedback.ndjson     # Injection log (append-only)
├── eephory_cooldown.txt        # Last injection timestamp
├── eephory_topic_tags.json     # v1.2: LLM-assigned topic tags per page
└── eephory_injection_counts.json # v1.2: per-slug injection counters
```

## v1.2 Improvements

Three additive modules ship in v1.2 to address the hit-rate ceiling observed in the feedback loop:

### Query preprocessing (`preprocess.py`)
Strips Discord `[Ryan]` prefixes, conversational filler (`tho`, `we just`, `i think`), and question framing before sending to GBrain. The semantic search then matches against content rather than meta-language. **Why it matters:** the raw user message contains ~40% non-content tokens. Removing them sharpens the embedding.

### Topic tagging (`topic_tagger.py`)
On first encounter, each GBrain page gets 3-5 LLM-assigned topic tags stored in a sidecar JSON. The tags are matched to query tokens at search time, providing a literal-tag signal on top of the existing vector search. **Why it matters:** GBrain's embedding model has no knowledge of your project naming. Explicit tags bridge that gap.

### Read tracking (`read_tracker.py`)
Counts how many times each slug has been injected. Applies `1/(1+log2(count))` decay — repeatedly-injected pages get downweighted so fresh material surfaces. **Why it matters:** high-scoring pages are often ones you've already absorbed. Decay prevents echo-chamber injections.

All three are wired into `core.py`'s `on_pre_llm_call` hook. Backward-compatible — no config changes required.

## Feedback Loop

Eephory logs every injection to `eephory_feedback.ndjson`. A cron script (`eephory-feedback.sh`) periodically scans and reports injection patterns.

### Why MCP instead of CLI subprocess
PGLite (GBrain's embedded database) allows only ONE process to open the database. The Hermes MCP gbrain server holds that lock. Any new `gbrain search` subprocess crashes trying to open it. Eephory uses Hermes' in-process MCP tool dispatcher (`model_tools.handle_function_call`) to query through the already-running MCP server.

### Why every turn instead of first turn only
In Discord, sessions can span days. Injecting only on turn 1 means memory is stale by turn 50. Eephory now fires on every turn with a configurable cooldown (default: 5 minutes between injections) so memory stays fresh without overwhelming the context window.

### Why context injection, not skill injection
Hermes' `pre_llm_call` hook only supports context injection (`{"context": "..."}`). Dynamic skill injection isn't supported by the plugin API. The injected context is formatted to look like a skill reference so the model treats it as authoritative knowledge recall.

## Self-Learning (v2)

- **Phase 1** — Log injections + check hit rates ✅ *(current)*
- **Phase 2** — Auto-tune threshold based on historical hit rates *(planned)*
- **Phase 3** — Train per-page relevance boost from feedback data *(planned)*

## Build Log

| Step | Date | Description |
|------|------|-------------|
| 001 | 2026-06-21 | Fork from gbrosyne — rebrand to Eephory |
| 002 | 2026-06-21 | Add relevance threshold (EEPHORY_THRESHOLD) |
| 003 | 2026-06-21 | Add configurable top_k, max_chars |
| 004 | 2026-06-21 | Injection logging (eephory_feedback.ndjson) |
| 005 | 2026-06-21 | Feedback cron — hit-rate checker |
| 006 | 2026-06-21 | Publish to GitHub |
| 007 | 2026-06-22 | **v2**: Every-turn injection with cooldown + MCP dispatch |
| 008 | 2026-06-22 | Fix PGLite single-process lock — use MCP tools, not CLI |

## License

MIT — free to use, fork, and improve.
