"""Eephory — relevance-gated memory injection from GBrain.

Searches GBrain on the first turn of each session and injects
relevant page summaries into the user's message. Logs injections
for feedback-loop analysis.
"""


def register(ctx) -> None:
    """Register the pre_llm_call hook."""
    from .core import on_pre_llm_call

    ctx.register_hook("pre_llm_call", on_pre_llm_call)
