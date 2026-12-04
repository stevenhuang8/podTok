"""Safety checks and routing to human review (task 7)."""

from podtok_ingest.enrich.analysis import LLMCacheStore
from podtok_ingest.moderate.classifier import CATEGORIES, ClaudeModerator


def get_moderator(sessions):
    """Claude moderator with the database response cache. Needs ANTHROPIC_API_KEY."""
    import anthropic

    from podtok_core import get_settings

    settings = get_settings()
    if not settings.anthropic_api_key:
        raise ValueError("safety checks need ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return ClaudeModerator(client, settings.moderation_model, LLMCacheStore(sessions))


__all__ = ["CATEGORIES", "ClaudeModerator", "get_moderator"]
