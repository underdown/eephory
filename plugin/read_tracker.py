"""Read tracker for eephory.

Counts how many times each GBrain slug has been injected. Applies a
log-based decay factor so repeatedly-injected pages get downweighted
in future searches — surfacing fresh material over already-absorbed pages.

Design:
- Counts stored in sidecar JSON (reloadable, diffable)
- Decay: 1.0 / (1 + log2(injection_count))
- Pages injected once still get full weight; pages injected 7+ times
  get ~30% weight; pages injected 31+ times get ~17% weight
- Threshold check is applied AFTER decay, so low-relevance pages that
  happen to have been injected a lot eventually drop below the threshold
"""
from __future__ import annotations
import json
import os
import math
import time
from typing import Dict


COUNTER_PATH = os.path.join(
    os.environ.get("EEPHORY_LOG_DIR", os.path.expanduser("~/.hermes/data")),
    "eephory_injection_counts.json",
)


def _load_counts() -> Dict[str, Dict]:
    if not os.path.exists(COUNTER_PATH):
        return {}
    try:
        with open(COUNTER_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}


def _save_counts(data: Dict[str, Dict]) -> None:
    os.makedirs(os.path.dirname(COUNTER_PATH), exist_ok=True)
    tmp = COUNTER_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, COUNTER_PATH)


def record_injections(slugs: list) -> None:
    """Increment injection counters for a list of slugs."""
    if not slugs:
        return
    data = _load_counts()
    now = time.time()
    for slug in slugs:
        entry = data.get(slug, {"count": 0, "first_seen": now, "last_seen": now})
        entry["count"] += 1
        entry["last_seen"] = now
        if "first_seen" not in entry:
            entry["first_seen"] = now
        data[slug] = entry
    _save_counts(data)


def decay_factor(injection_count: int) -> float:
    """Return multiplier in (0, 1] based on how many times this slug was injected.

    0 injections → 1.0  (new content, full weight)
    1 injection  → 1.0  (still fresh)
    2 injections → 0.63
    3            → 0.5
    7            → 0.3
    15           → 0.22
    31           → 0.17
    63           → 0.14
    """
    if injection_count <= 1:
        return 1.0
    return 1.0 / (1.0 + math.log2(injection_count))


def get_decay_for_slugs(slugs: list) -> Dict[str, float]:
    """Return {slug: decay_factor} for a list of slugs."""
    data = _load_counts()
    return {s: decay_factor(data.get(s, {}).get("count", 0)) for s in slugs}


def apply_decay_to_hits(hits: list) -> list:
    """Mutate hits in place: scale scores by decay factor. Return hits."""
    if not hits:
        return hits
    counts = _load_counts()
    for h in hits:
        slug = h.get("slug", "")
        count = counts.get(slug, {}).get("count", 0)
        decay = decay_factor(count)
        # Update score so downstream threshold checks see the post-decay value
        original = h.get("score", 0)
        h["original_score"] = original
        h["decay"] = decay
        h["score"] = original * decay
    return hits


def get_top_repeated(limit: int = 20) -> list:
    """Diagnostic: return [(slug, count)] sorted by injection count."""
    data = _load_counts()
    return sorted(
        [(s, d.get("count", 0)) for s, d in data.items()],
        key=lambda x: x[1],
        reverse=True,
    )[:limit]