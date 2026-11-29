from podtok_core.config import Settings


def test_settings_read_from_env(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://example:6379/1")
    settings = Settings(_env_file=None)
    assert settings.redis_url == "redis://example:6379/1"


def test_settings_defaults_point_at_local_infra():
    settings = Settings(_env_file=None)
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.s3_bucket_audio == "podtok-audio"
