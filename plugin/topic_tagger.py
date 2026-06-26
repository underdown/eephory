"""Topic tagger for eephory.

Assigns 2-5 topic tags to each GBrain page via a single batched LLM call.
Tags are stored in a sidecar JSON file keyed by slug. At search time,
eephory expands the query by matching tokens to known tags, then boosts
pages whose tags overlap with the query's tag signature.

Design choices:
- LLM is called lazily, only when eephory reloads and finds untagged pages
- Sidecar JSON (not a DB) so it's trivially reloadable + diffable
- Tag vocabulary is curated from observed hits (not a fixed taxonomy)
- Single batched prompt keeps token cost low
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import time
from typing import Dict, List, Optional


SIDECAR_PATH = os.path.join(
    os.environ.get("EEPHORY_LOG_DIR", os.path.expanduser("~/.hermes/data")),
    "eephory_topic_tags.json",
)

# How many pages to tag per LLM batch
BATCH_SIZE = 10

# Cache TTL — re-tag if page updated more than this many seconds ago
CACHE_TTL_SECS = 7 * 24 * 3600  # 7 days


# ── sidecar I/O ───────────────────────────────────────────────────────

def _load_sidecar() -> Dict[str, Dict]:
    """Load {slug: {tags, tagged_at, source}} from disk."""
    if not os.path.exists(SIDECAR_PATH):
        return {}
    try:
        with open(SIDECAR_PATH) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}


def _save_sidecar(data: Dict[str, Dict]) -> None:
    """Atomically write sidecar JSON."""
    os.makedirs(os.path.dirname(SIDECAR_PATH), exist_ok=True)
    tmp = SIDECAR_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, SIDECAR_PATH)


# ── tag prompt + parser ───────────────────────────────────────────────

_TAG_PROMPT = """You assign topic tags to GBrain pages so they can be retrieved via tag-matching.

For EACH page below, output exactly 3-5 lowercase tags that capture the topic.
Tags should be 1-2 words, hyphenated if multi-word. Prefer concrete nouns over
abstract concepts. Avoid generic tags like "general", "misc", "note".

Format: output one line per page, format:
SLUG: tag1 tag2 tag3 tag4

Pages:
{page_list}

Output ONLY the lines, no preamble."""


def _slugify(slug: str) -> str:
    """Make slug safe for prompt (drop path prefixes, truncate)."""
    return slug.split("/")[-1][:80]


def _build_batch_prompt(pages: List[Dict]) -> str:
    lines = []
    for p in pages:
        title = p.get("title", "")[:120]
        text = p.get("snippet", "")[:400]
        lines.append(f"=== {_slugify(p['slug'])} ===")
        lines.append(f"Title: {title}")
        if text:
            lines.append(f"Excerpt: {text}")
        lines.append("")
    return _TAG_PROMPT.format(page_list="\n".join(lines))


_TAG_LINE_RE = re.compile(
    r"^([\w./-]+):\s*(.+)$",
    re.MULTILINE,
)


def _parse_tags_response(response: str) -> Dict[str, List[str]]:
    """Parse LLM response into {slug: [tags]}."""
    result = {}
    for m in _TAG_LINE_RE.finditer(response):
        slug = m.group(1).strip()
        tags_raw = m.group(2).strip()
        tags = re.findall(r"[a-z][a-z0-9-]+", tags_raw.lower())
        # dedupe + cap at 5
        seen = set()
        unique = []
        for t in tags:
            if t in seen or len(t) < 3:
                continue
            seen.add(t)
            unique.append(t)
            if len(unique) >= 5:
                break
        if unique:
            result[slug] = unique
    return result


# ── LLM call ──────────────────────────────────────────────────────────

def _call_llm(prompt: str, timeout: int = 30) -> Optional[str]:
    """Call LLM via Hermes CLI. Returns response text or None on failure."""
    try:
        proc = subprocess.run(
            ["hermes", "chat", "--no-history", "--model", "haiku"],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        pass
    return None


# ── public API ────────────────────────────────────────────────────────

def get_page_tags(slug: str) -> List[str]:
    """Return cached tags for a slug, or [] if not tagged."""
    data = _load_sidecar()
    entry = data.get(slug)
    if not entry:
        return []
    return entry.get("tags", [])


def get_query_tags(query_tokens: List[str]) -> List[str]:
    """Given query tokens, return all known tags that share a token.

    Cheap token-overlap match: builds a set of query tokens, scans the
    sidecar for any tag containing one of them. This is the inverse of
    "find pages tagged X for query Y" — we map query → tags → pages.
    """
    if not query_tokens:
        return []
    query_set = {t.lower() for t in query_tokens if len(t) > 2}
    data = _load_sidecar()
    matched = set()
    for entry in data.values():
        for tag in entry.get("tags", []):
            tag_tokens = set(tag.split("-"))
            if tag_tokens & query_set:
                matched.add(tag)
    return sorted(matched)


def tag_pages(pages: List[Dict], force: bool = False) -> Dict[str, List[str]]:
    """Tag a batch of pages via LLM. Returns {slug: [tags]} for newly-tagged.

    Skips pages already tagged within CACHE_TTL_SECS unless force=True.
    """
    if not pages:
        return {}

    data = _load_sidecar()
    now = time.time()

    to_tag = []
    for p in pages:
        slug = p["slug"]
        existing = data.get(slug)
        if not force and existing:
            age = now - existing.get("tagged_at", 0)
            if age < CACHE_TTL_SECS:
                continue
        to_tag.append(p)

    if not to_tag:
        return {}

    new_tags: Dict[str, List[str]] = {}
    for i in range(0, len(to_tag), BATCH_SIZE):
        batch = to_tag[i:i + BATCH_SIZE]
        prompt = _build_batch_prompt(batch)
        response = _call_llm(prompt)
        if not response:
            continue
        parsed = _parse_tags_response(response)
        for slug, tags in parsed.items():
            data[slug] = {
                "tags": tags,
                "tagged_at": now,
                "source": "llm",
            }
            new_tags[slug] = tags

    if new_tags:
        _save_sidecar(data)

    return new_tags