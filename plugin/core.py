"""Eephory — relevance-gated memory injection from GBrain.

On the first turn of a session, searches GBrain for pages relevant to the
user's query and injects a compact context block into the message. Only
injects results above a configurable relevance threshold. Logs every
injection for the feedback-loop cron to analyze later.

Config via environment variables:
  EEPHORY_THRESHOLD     Minimum similarity score to inject (default: 0.5)
  EEPHORY_TOP_K         Max search results (default: 3)
  EEPHORY_MAX_CHARS     Total context budget per injection (default: 600)
  EEPHORY_GBRAIN_PATH   Path to gbrain CLI (default: gbrain)
  EEPHORY_GBRAIN_DIR    gbrain working directory (default: /home/huxley/gbrain)
  EEPHORY_LOG_DIR       Where to write eephory_feedback.ndjson
"""

import subprocess
import os
import re
import json
import time
from functools import lru_cache
from typing import Optional, Dict
from dataclasses import dataclass, field, asdict

import httpx


# ── config ───────────────────────────────────────────────────────────

def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


THRESHOLD = float(_env("EEPHORY_THRESHOLD", "0.5"))
TOP_K = int(_env("EEPHORY_TOP_K", "3"))
MAX_CHARS = int(_env("EEPHORY_MAX_CHARS", "600"))
GBRAIN_PATH = _env("EEPHORY_GBRAIN_PATH", "gbrain")
GBRAIN_DIR = _env("EEPHORY_GBRAIN_DIR", "/home/huxley/gbrain")
LOG_PATH = os.path.join(
    _env("EEPHORY_LOG_DIR", os.path.expanduser("~/.hermes/data")),
    "eephory_feedback.ndjson",
)


# ── data model ───────────────────────────────────────────────────────

@dataclass
class Injection:
    """A single page injection record."""
    slug: str
    title: str
    score: float
    snippet_sent: str  # first 60 chars for dedup in logs


@dataclass
class InjectionSession:
    """What was injected into a session."""
    session_id: str
    ts: str
    query: str
    injections: list = field(default_factory=list)


# ── internals ────────────────────────────────────────────────────────

def _embedding_healthy(timeout: float = 3.0) -> bool:
    """Check if the embedding endpoint is reachable.

    Resolution order:
      1. LITELLM_PROXY_URL env var
      2. LITELLM_BASE_URL env var
      3. http://127.0.0.1:4000/v1
    """
    embed_url = (
        os.environ.get("LITELLM_PROXY_URL")
        or os.environ.get("LITELLM_BASE_URL")
        or "http://127.0.0.1:4000/v1"
    )
    try:
        r = httpx.get(f"{embed_url}/models", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def _parse_search_output(raw: str, threshold: float) -> list:
    """Parse gbrain search output, filter by threshold.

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
        # Try to match a result header: [score] slug -- title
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
            # First non-header line following a match is the snippet
            current["snippet"] = line[:200]

    return hits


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


@lru_cache(maxsize=128)
def _search_gbrain(query: str, top_k: int, threshold: float) -> tuple:
    """Search GBrain and return (hits_list, context_string).

    Tupled via lru_cache so repeated queries within a session
    (rare) don't re-hit GBrain.
    """
    # Health check with one retry
    if not _embedding_healthy(timeout=3.0):
        time.sleep(1.5)
        if not _embedding_healthy(timeout=3.0):
            return [], ""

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
        if not output:
            return [], ""

        hits = _parse_search_output(output, threshold)
        if not hits:
            return [], ""

        # Build context string within token budget
        lines = []
        char_used = 0
        for h in hits:
            snippet = (h["snippet"] or "")[:200]
            line = f"[score:{h['score']:.2f}] [{h['slug']}] {h['title']}: {snippet}"
            if char_used + len(line) > MAX_CHARS:
                break
            lines.append(line)
            char_used += len(line) + 1  # +1 for newline

        context = "Eephory context (auto-injected):\n" + "\n".join(lines)
        return hits, context

    except Exception:
        return [], ""


# ── hook ─────────────────────────────────────────────────────────────

def on_pre_llm_call(
    session_id: str = "",
    user_message: str = "",
    is_first_turn: bool = False,
    **kwargs,
) -> Optional[Dict[str, str]]:
    """Inject relevant GBrain context on the first turn of a session."""
    if not is_first_turn:
        return None

    if not user_message or len(user_message) < 10:
        return None

    hits, context = _search_gbrain(user_message, top_k=TOP_K, threshold=THRESHOLD)
    if not context:
        return None

    # Log this injection for the feedback loop
    _log_injections(
        session_id=session_id,
        query=user_message,
        hits=hits,
        ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )

    return {"context": context}
