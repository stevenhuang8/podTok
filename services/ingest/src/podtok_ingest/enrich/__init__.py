"""Segment enrichment (task 6): topics, entities, embedding, flags, audio quality, pace."""

from podtok_ingest.enrich.analysis import ClaudeAnalyzer, LLMCacheStore


def get_analyzer(sessions):
    """Claude analyzer with the database response cache. Needs ANTHROPIC_API_KEY."""
    import anthropic

    from podtok_core import get_settings

    settings = get_settings()
    if not settings.anthropic_api_key:
        raise ValueError("enrichment needs ANTHROPIC_API_KEY (topics, entities, cut quality)")
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return ClaudeAnalyzer(client, settings.enrichment_model, LLMCacheStore(sessions))


__all__ = ["ClaudeAnalyzer", "LLMCacheStore", "get_analyzer"]
