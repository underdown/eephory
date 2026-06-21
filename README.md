# Eephory

**Eephory** is a Hermes Agent plugin that injects relevant long-term memory context into your active session.

In neuroscience, *eephory* is the process where a retrieval cue (your current thought) reactivates a stored memory trace and brings it into conscious awareness. That's exactly what this plugin does: your message triggers a GBrain search, and the best-matching knowledge is injected into your working context before the LLM responds.

Born from [gbrosyne](https://github.com/ryanunderdown/gbrosyne) — itself a fork of the GBrain injection pattern — Eephory is a ground-up rewrite with relevance gating, self-learning feedback, and configurable injection controls.

## Quick Start

```bash
# Install from Hermes plugin registry (coming soon)
hermes plugins install eephory

# Or manual install
cp -r plugin ~/.hermes/plugins/eephory/
hermes plugins enable eephory
```

## How It Works

```
You type a message
       ↓
  pre_llm_csall hook fires (first turn only)
       ↓
  GBrain search (semantic → top-N results)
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
| `EEPHORY_GBRAIN_PATH` | `gbrain` | Path to gbrain CLI |
| `EEPHORY_GBRAIN_DIR` | `/home/huxley/gbrain` | gbrain working directory |
| `EEPHORY_LOG_DIR` | `~/.hermes/data/` | Injection log destination |

## Architecture

```
.hermes/plugins/eephory/
├── plugin.yaml        # Hermes plugin manifest
├── __init__.py        # Hook registration
├── core.py            # Search, filter, inject logic
└── README.md          # This file

.hermes/scripts/
└── eephory-feedback.sh  # Cron: checks injection hit rates

.hermes/data/
└── eephory_feedback.ndjson  # Injection log (append-only)
```

## Feedback Loop

Eephory logs every injection to `eephory_feedback.ndjson`. A cron script (`eephory-feedback.sh`) periodically scans completed sessions and reports hit rates — how often injected pages were actually referenced in responses.

```
Injected 12 pages across 8 sessions
7 pages were referenced in responses (58%)
Best: claude-design (3/3, 100%)
Worst: concepts/x (1/8, 12.5%)
```

Low-performers get filtered below the threshold automatically in a future version.

## Self-Learning (v2)

- **Phase 1** — Log injections + check hit rates ✅ *(current)*
- **Phase 2** — Auto-tune threshold based on historical hit rates *(planned)*
- **Phase 3** — Train per-page relevance boost from feedback data *(planned)*

## Development

```bash
# Clone
git clone https://github.com/ryanunderdown/eephory
cd eephory

# Install locally for testing
cp -r plugin/* ~/.hermes/plugins/eephory/
hermes plugins reload

# Check logs
hermes plugins logs eephory

# Run feedback check
bash scripts/eephory-feedback.sh
```

## Build Log

| Step | Date | Description |
|------|------|-------------|
| 001 | 2026-06-21 | Fork from gbrosyne — rebrand to Eephory |
| 002 | 2026-06-21 | Add relevance threshold (EEPHORY_THRESHOLD) |
| 003 | 2026-06-21 | Add configurable top_k, max_chars |
| 004 | 2026-06-21 | Injection logging (eephory_feedback.ndjson) |
| 005 | 2026-06-21 | Feedback cron — hit-rate checker |
| 006 | 2026-06-21 | Publish to GitHub |

## License

MIT — free to use, fork, and improve.
