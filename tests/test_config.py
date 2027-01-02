"""The environment template must not change how the app behaves: the README tells people to copy it."""
from backend.app.config import BASE_DIR, Settings

EXAMPLE = BASE_DIR / ".env.example"


def test_env_example_holds_the_code_defaults(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
    assert Settings(_env_file=EXAMPLE).model_dump() == Settings(_env_file=None).model_dump()


def test_env_example_names_only_real_settings():
    lines = [line for line in EXAMPLE.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    assert {line.split("=", 1)[0] for line in lines} <= set(Settings.model_fields)
