"""Query preprocessing for eephory.

Strips Discord prefixes, filler words, and short acks before sending the
query to GBrain. Goal: send only the topic phrase so the semantic search
matches against relevant content, not meta-language.

Three-stage pipeline:
1. Strip platform noise (Discord [Sender] prefix, leading @mentions)
2. Strip conversational filler ("tho", "we just", "i think", "can you")
3. Extract core topic phrase (longest meaningful clause)

Designed to be fast (<1ms, no LLM) so it adds zero per-turn latency.
"""
from __future__ import annotations
import re
from typing import Tuple


# ── stage 1: platform noise ───────────────────────────────────────────

# Discord/Hermes sender prefixes: "[Ryan] ", "[Alice] ", "[Bob] ", etc.
_SENDER_PREFIX = re.compile(r"^\[[^\]]+\]\s*")

# Leading @mentions
_MENTION = re.compile(r"^@\S+\s*")


# ── stage 2: filler / meta-language ───────────────────────────────────

# Conversational hedges and softeners that don't carry topic content.
# Order matters — multi-word phrases first so they're stripped as units.
_FILLER_PHRASES = [
    # meta-language about the request itself
    r"\bcan you\b",
    r"\bcould you\b",
    r"\bwould you\b",
    r"\bwill you\b",
    r"\bplease\b",
    r"\bi want\b",
    r"\bi need\b",
    r"\bi'd like\b",
    r"\bi'd love\b",
    r"\bwe should\b",
    r"\bwe need\b",
    r"\blet's\b",
    r"\blet me\b",
    r"\bhelp me\b",
    r"\bhelp us\b",
    # opinion hedges
    r"\bi think\b",
    r"\bi feel\b",
    r"\bi believe\b",
    r"\bmaybe\b",
    r"\bprobably\b",
    r"\bperhaps\b",
    # politeness / filler adverbs
    r"\btho\b",
    r"\bthough\b",
    r"\breally\b",
    r"\bjust\b",
    r"\bactually\b",
    r"\bbasically\b",
    r"\bliterally\b",
    r"\bsimply\b",
    r"\bdefinitely\b",
    r"\babsolutely\b",
    r"\bhonestly\b",
    # question framing
    r"\bwhat about\b",
    r"\bhow about\b",
    r"\bdo you know\b",
    r"\bdo you think\b",
    r"\bare you\b",
    r"\bwhere is\b",
    r"\bwhere are\b",
    r"\bwhat is\b",
    r"\bwhat are\b",
    r"\bhow do\b",
    r"\bhow does\b",
    r"\bwhy is\b",
    r"\bwhy are\b",
    r"\bwhy do\b",
    r"\bwhy does\b",
    r"\bwhen is\b",
    r"\bwhen are\b",
    r"\bwhen did\b",
    # thanks/closers
    r"\bthanks\b",
    r"\bthank you\b",
    r"\bty\b",
    r"\bpls\b",
]

# Trailing fillers like "we just installed..." → strip "we just"
_TRAILING_FRAMING = re.compile(
    r"\b(?:we|i|you|they)\s+(?:just|also|recently|already|finally)\b",
    re.IGNORECASE,
)

_FILLER_RE = re.compile(
    "|".join(_FILLER_PHRASES),
    re.IGNORECASE,
)


# ── stage 3: topic extraction ─────────────────────────────────────────

# Common stopwords that don't carry semantic content
_STOPWORDS = frozenset(
    """
    a an the and or but if so as at by for from in into of on onto out
    over to up with about is am are was were be been being have has had
    do does did doing this that these those there here it its their them
    they we us our you your he she his hers him her
    """.split()
)


def _strip_platform_noise(text: str) -> str:
    """Strip Discord [Sender] prefix and @mentions."""
    text = _SENDER_PREFIX.sub("", text, count=1)
    text = _MENTION.sub("", text, count=1)
    return text.strip()


def _strip_filler(text: str) -> str:
    """Remove conversational filler that adds noise to semantic search."""
    text = _TRAILING_FRAMING.sub("", text)
    text = _FILLER_RE.sub("", text)
    # collapse multiple spaces
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _extract_topic_phrase(text: str, max_words: int = 12) -> str:
    """Pick the longest meaningful clause as the topic phrase.

    Heuristic: split on punctuation/conjunctions, take the clause with
    the most content words (non-stopwords). Falls back to the full text
    if no clear clause exists.
    """
    if not text:
        return ""

    # Split on clause boundaries
    clauses = re.split(r"[.?!;]|\b(?:and then|also|plus)\b", text, flags=re.IGNORECASE)
    clauses = [c.strip() for c in clauses if c.strip()]

    if not clauses:
        return text[:200]

    # Score each clause by content-word density
    def score(clause: str) -> Tuple[int, int]:
        words = re.findall(r"[a-zA-Z0-9_-]+", clause.lower())
        content = [w for w in words if w not in _STOPWORDS and len(w) > 2]
        return (len(content), len(words))

    clauses.sort(key=score, reverse=True)
    best = clauses[0]

    # Trim to max_words
    words = best.split()
    if len(words) > max_words:
        # keep middle of the clause (drop trailing modifiers like "tho", "today")
        best = " ".join(words[:max_words])

    return best


def extract_topic(message: str, max_words: int = 12) -> str:
    """Full preprocessing pipeline.

    Returns a clean topic phrase suitable for semantic search.
    Empty string if the message has no extractable topic.
    """
    if not message:
        return ""

    stage1 = _strip_platform_noise(message)
    if not stage1:
        return ""

    stage2 = _strip_filler(stage1)
    if not stage2 or len(stage2) < 4:
        return ""  # too short to be a meaningful query

    stage3 = _extract_topic_phrase(stage2, max_words=max_words)
    return stage3


# ── public API for testing ────────────────────────────────────────────

def is_substantive(message: str, min_words: int = 4) -> bool:
    """Return True if the message has enough content to be worth a search."""
    cleaned = _strip_filler(_strip_platform_noise(message))
    words = cleaned.split()
    return len(words) >= min_words and len(cleaned) >= 10