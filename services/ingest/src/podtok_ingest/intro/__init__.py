"""Spoken intros (task 8): script, text to speech, upload."""

from podtok_ingest.enrich.analysis import LLMCacheStore
from podtok_ingest.intro.script import ClaudeTopicWriter, TitleTopicWriter
from podtok_ingest.intro.tts import OpenAISynthesizer, PiperSynthesizer

OPENAI_INSTRUCTIONS = (
    "Read this like a calm radio announcer introducing the next clip: clear, neutral, "
    "brisk but unhurried, with a short pause after the colon."
)


def get_topic_writer(sessions, settings=None):
    """Claude when ANTHROPIC_API_KEY is set, else the segment title."""
    import anthropic

    from podtok_core import get_settings

    settings = settings or get_settings()
    if not settings.anthropic_api_key:
        return TitleTopicWriter()
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return ClaudeTopicWriter(client, settings.intro_model, LLMCacheStore(sessions))


def get_synthesizer(backend: str | None = None, settings=None):
    from podtok_core import get_settings

    settings = settings or get_settings()
    backend = backend or settings.tts_backend
    if backend == "openai":
        if not settings.openai_api_key:
            raise ValueError(
                "TTS_BACKEND=openai needs OPENAI_API_KEY (or use --backend piper, after "
                "`uv sync --all-packages --extra local-tts`)"
            )
        import openai

        client = openai.OpenAI(api_key=settings.openai_api_key, max_retries=2, timeout=60)
        return OpenAISynthesizer(
            client, settings.openai_tts_model, settings.openai_tts_voice, OPENAI_INSTRUCTIONS
        )
    if backend == "piper":
        try:
            import piper_tts  # noqa: F401
        except ImportError as exc:
            raise ValueError(
                "TTS_BACKEND=piper needs the local-tts extra: "
                "uv sync --all-packages --extra local-tts"
            ) from exc
        return PiperSynthesizer(settings.piper_voice, settings.piper_data_dir)
    raise ValueError(f"unknown TTS backend {backend!r} (expected openai or piper)")


__all__ = ["get_synthesizer", "get_topic_writer"]
