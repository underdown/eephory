"""Eephory — relevance-gated memory injection from GBrain.

Searches GBrain for pages relevant to the user's query on every turn
(subject to cooldown) and injects a compact context block into the message.
Only injects results above a configurable relevance threshold. Logs every
injection for the feedback-loop cron to analyze later.

Config via environment variables:
  EEPHORY_THRESHOLD       Minimum similarity score to inject (default: 0.5)
  EEPHORY_TOP_K           Max search results (default: 3)
  EEPHORY_MAX_CHARS       Total context budget per injection (default: 600)
  EEPHORY_COOLDOWN_SECS   Min seconds between injections (default: 300, 0=every turn)
  EEPHORY_GBRAIN_PATH     Path to gbrain CLI (default: gbrain)
  EEPHORY_GBRAIN_DIR      gbrain working directory (default: /home/huxley/gbrain)
  EEPHORY_LOG_DIR         Where to write eephory_feedback.ndjson
  EEPHORY_USE_MCP         Use MCP gbrain tools instead of CLI subprocess (default: 1)
"""

import subprocess
import os
import re
import json
import time
from typing import Optional, Dict
from dataclasses import dataclass, field

from .preprocess import extract_topic, is_substantive
from .read_tracker import (
    apply_decay_to_hits,
    record_injections,
)
# ── config ───────────────────────────────────────────────────────────

def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


THRESHOLD = float(_env("EEPHORY_THRESHOLD", "0.5"))
TOP_K = int(_env("EEPHORY_TOP_K", "3"))
MAX_CHARS = int(_env("EEPHORY_MAX_CHARS", "600"))
COOLDOWN_SECS = int(_env("EEPHORY_COOLDOWN_SECS", "300"))
GBRAIN_PATH = _env("EEPHORY_GBRAIN_PATH", "gbrain")
GBRAIN_DIR = _env("EEPHORY_GBRAIN_DIR", "/home/huxley/gbrain")
USE_MCP = _env("EEPHORY_USE_MCP", "1") not in ("0", "false", "no")
LOG_PATH = os.path.join(
    _env("EEPHORY_LOG_DIR", os.path.expanduser("~/.hermes/data")),
    "eephory_feedback.ndjson",
)
COOLDOWN_FILE = os.path.join(
    _env("EEPHORY_LOG_DIR", os.path.expanduser("~/.hermes/data")),
    "eephory_cooldown.txt",
)


# ── data model ───────────────────────────────────────────────────────

@dataclass
class Injection:
    """A single page injection record."""
    slug: str
    title: str
    score: float
    snippet: str


@dataclass
class InjectionSession:
    """What was injected into a session."""
    session_id: str
    ts: str
    query: str
    injections: list = field(default_factory=list)


# ── cooldown ─────────────────────────────────────────────────────────

def _check_cooldown() -> bool:
    """Return True if enough time has passed since last injection.

    Uses a simple file-based timestamp so cooldown survives plugin reloads.
    Returns True if injection is allowed, False if still cooling down.
    """
    if COOLDOWN_SECS <= 0:
        return True
    try:
        if os.path.exists(COOLDOWN_FILE):
            with open(COOLDOWN_FILE) as f:
                last_ts = float(f.read().strip())
            if time.time() - last_ts < COOLDOWN_SECS:
                return False
    except Exception:
        pass  # file corrupt/missing — allow injection
    return True


def _update_cooldown():
    """Record the current time as the last injection timestamp."""
    if COOLDOWN_SECS <= 0:
        return
    try:
        os.makedirs(os.path.dirname(COOLDOWN_FILE), exist_ok=True)
        with open(COOLDOWN_FILE, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass


# ── search backends ──────────────────────────────────────────────────

def _search_via_mcp(query: str, top_k: int, threshold: float) -> tuple:
    """Search GBrain via Hermes MCP tools (in-process dispatch).

    Uses the already-running MCP gbrain server via Hermes' tool dispatcher.
    This avoids the PGLite single-process lock — only the MCP server opens
    the database; all callers go through it.
    """
    try:
        from model_tools import handle_function_call

        raw = handle_function_call("mcp_gbrain_query", {
            "query": query,
            "limit": top_k,
        })
        return _parse_mcp_result(raw, threshold)

    except ImportError:
        pass
    except Exception:
        pass

    return [], ""


def _parse_mcp_result(result, threshold: float) -> tuple:
    """Parse MCP gbrain_query result into (hits, context_string).

    handle_function_call returns a JSON string. MCP tools wrap their
    result in {"result": "<json_array_string>"}. We handle both the
    wrapped form and a direct array.
    """
    hits = []
    if not result:
        return [], ""

    # Parse the outer JSON
    try:
        if isinstance(result, str):
            result = json.loads(result)
    except (json.JSONDecodeError, TypeError):
        return [], ""

    # Unwrap MCP result envelope: {"result": "[...]"}
    if isinstance(result, dict):
        inner = result.get("result", result)
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except (json.JSONDecodeError, TypeError):
                return [], ""
        items = inner if isinstance(inner, list) else []
    elif isinstance(result, list):
        items = result
    else:
        return [], ""

    for item in items:
        if not isinstance(item, dict):
            continue
        score = item.get("score", 0)
        if score < threshold:
            continue
        slug = item.get("slug", "")
        title = item.get("title", "")
        snippet = (item.get("chunk_text", "") or "")[:200]
        hits.append({"score": score, "slug": slug, "title": title, "snippet": snippet})

    return _build_context(hits)


def _search_via_cli(query: str, top_k: int, threshold: float) -> tuple:
    """Search GBrain via CLI subprocess (fallback path)."""
    try:
        proc = subprocess.Popen(
            [GBRAIN_PATH, "search", query, "-n", str(top_k)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=GBRAIN_DIR,
            env={**os.environ},
            text=True,
        )
        try:
            output, _ = proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            output, _ = proc.communicate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass

        output = (output or "").strip()
        if not output or "PGLite failed" in output:
            return [], ""

        hits = _parse_search_output(output, threshold)
        return _build_context(hits)

    except Exception:
        return [], ""


def _parse_search_output(raw: str, threshold: float) -> list:
    """Parse gbrain search CLI output, filter by threshold.

    gbrain search output format:
      [0.6887] slug -- Title text here
      snippet line with summary content...

    Returns list of dicts with slug, title, score, snippet.
    """
    hits = []
    current = None

    for line in raw.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^\[([\d.]+)\]\s+(.+?)\s+--\s+(.+)$", line)
        if m:
            score = float(m.group(1))
            if score >= threshold:
                current = {
                    "score": score,
                    "slug": m.group(2),
                    "title": m.group(3),
                    "snippet": "",
                }
                hits.append(current)
            else:
                current = None
        elif current is not None and not current["snippet"]:
            current["snippet"] = line[:200]

    return hits


def _build_context(hits: list) -> tuple:
    """Build context string from hits, respecting MAX_CHARS budget."""
    if not hits:
        return [], ""

    lines = []
    char_used = 0
    hit_count = 0
    for h in hits:
        snippet = (h.get("snippet", "") or "")[:200]
        line = f"[score:{h['score']:.2f}] [{h['slug']}] {h['title']}"
        if snippet:
            line += f": {snippet}"
        if char_used + len(line) > MAX_CHARS:
            break
        lines.append(line)
        char_used += len(line) + 1
        hit_count += 1

    if not lines:
        return [], ""

    context = (
        f"Eephory memory recall ({hit_count} page{'s' if hit_count != 1 else ''} "
        f"matched your query — these are from past sessions and gbrain knowledge):\n"
        + "\n".join(lines)
    )
    return hits[:hit_count], context


# ── logging ──────────────────────────────────────────────────────────

def _log_injections(session_id: str, query: str, hits: list, ts: str):
    """Append injection record to the feedback log."""
    try:
        log_dir = os.path.dirname(LOG_PATH)
        os.makedirs(log_dir, exist_ok=True)
        record = {
            "session_id": session_id,
            "ts": ts,
            "query": query[:200],
            "injections": [
                {
                    "slug": h["slug"],
                    "title": h["title"][:60],
                    "score": h["score"],
                }
                for h in hits
            ],
        }
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(record) + "\n")
    except Exception:
        pass  # never fail injection because of logging


# ── hook ─────────────────────────────────────────────────────────────

def on_pre_llm_call(
    session_id: str = "",
    user_message: str = "",
    **kwargs,
) -> Optional[Dict[str, str]]:
    """Inject relevant GBrain context before the LLM responds.

    Fires on EVERY turn (not just first turn). Subject to:
    - Cooldown: won't inject if EEPHORY_COOLDOWN_SECS hasn't elapsed
    - Threshold: only injects results above EEPHORY_THRESHOLD
    - Budget: respects EEPHORY_MAX_CHARS

    v1.2 improvements:
    - Preprocess query: strip Discord prefixes + filler, extract topic
    - Apply decay: downweight pages injected many times already
    """
    if not user_message or not is_substantive(user_message):
        return None

    # Respect cooldown
    if not _check_cooldown():
        return None

    # Extract topic phrase — cleaner input to GBrain's semantic search
    clean_query = extract_topic(user_message)
    if not clean_query:
        return None

    # Search GBrain (MCP first, CLI fallback) with cleaned query
    if USE_MCP:
        hits, context = _search_via_mcp(clean_query, top_k=TOP_K, threshold=THRESHOLD)
    else:
        hits, context = _search_via_cli(clean_query, top_k=TOP_K, threshold=THRESHOLD)

    if not hits:
        return None

    # Apply decay to downweight repeatedly-injected pages
    apply_decay_to_hits(hits)

    # Re-build context from post-decay hits; respect threshold after decay
    fresh_hits = [h for h in hits if h.get("score", 0) >= THRESHOLD]
    hits, context = _build_context(fresh_hits)

    if not context:
        return None

    # Update cooldown timestamp
    _update_cooldown()

    # Record which slugs were injected this turn (for read tracker)
    record_injections([h["slug"] for h in hits])

    # Log this injection for the feedback loop
    _log_injections(
        session_id=session_id,
        query=clean_query,  # log the cleaned query for accurate analysis
        hits=hits,
        ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )

    return {"context": context}
