from __future__ import annotations

import os

import pytest

from bb.llm_settings import (
    DEFAULT_MODEL,
    LLMSettings,
    bootstrap_env,
    env_file_candidates,
    load_env_file,
    resolve_settings,
)

_ENV_KEYS = (
    "BB_MODEL",
    "BB_API_BASE",
    "BB_API_KEY",
    "BB_ENV_FILE",
    "OLLAMA_API_BASE",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_BASE",
    "OPENAI_API_KEY",
    "OPENAI_API_BASE",
    "SILICONFLOW_API_KEY",
    "SILICONFLOW_API_BASE",
    "BB_EXTRA_BODY",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_load_env_file_handles_comments_quotes_and_export(tmp_path):
    path = tmp_path / "bb.env"
    path.write_text(
        "# comment\n"
        "BB_MODEL=openai/demo\n"
        "export BB_API_BASE='https://example.test/v1'\n"
        'BB_API_KEY="sk-123"\n'
        "BROKEN_LINE\n",
        encoding="utf-8",
    )

    values = load_env_file(path)

    assert values == {
        "BB_MODEL": "openai/demo",
        "BB_API_BASE": "https://example.test/v1",
        "BB_API_KEY": "sk-123",
    }


def test_missing_env_file_returns_empty(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == {}


def test_bootstrap_env_does_not_override_existing(monkeypatch, tmp_path):
    monkeypatch.setenv("BB_MODEL", "keep/this")
    (tmp_path / ".env").write_text("BB_MODEL=replace/me\nBB_API_BASE=http://x\n", encoding="utf-8")

    loaded = bootstrap_env(tmp_path)

    assert (tmp_path / ".env") in loaded
    assert os.environ["BB_MODEL"] == "keep/this"
    assert os.environ["BB_API_BASE"] == "http://x"


def test_bootstrap_merges_dotenv_and_venv_file(tmp_path):
    (tmp_path / ".env").write_text("BB_MODEL=from/dotenv\n", encoding="utf-8")
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / "bb.env").write_text("BB_MODEL=from/venv\nBB_API_KEY=sk-v\n", encoding="utf-8")

    bootstrap_env(tmp_path)

    assert os.environ["BB_MODEL"] == "from/dotenv"
    assert os.environ["BB_API_KEY"] == "sk-v"


def test_resolve_uses_bb_variables(monkeypatch):
    monkeypatch.setenv("BB_MODEL", "openai/gpt-4o-mini")
    monkeypatch.setenv("BB_API_BASE", "https://proxy.example/v1")
    monkeypatch.setenv("BB_API_KEY", "sk-secret")

    settings = resolve_settings()

    assert settings.model == "openai/gpt-4o-mini"
    assert settings.provider == "openai"
    assert settings.api_base == "https://proxy.example/v1"
    assert settings.api_key == "sk-secret"


def test_resolve_falls_back_to_provider_native_variables(monkeypatch):
    monkeypatch.setenv("BB_MODEL", "deepseek/deepseek-chat")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")

    settings = resolve_settings()

    assert settings.api_key == "sk-ds"
    assert settings.api_base is None


def test_ollama_does_not_pick_up_other_provider_keys(monkeypatch):
    monkeypatch.setenv("BB_MODEL", "ollama/gemma4:12b")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-be-used")
    monkeypatch.setenv("OLLAMA_API_BASE", "http://127.0.0.1:11434")

    settings = resolve_settings()

    assert settings.api_key is None
    assert settings.api_base == "http://127.0.0.1:11434"
    assert settings.is_local is True


def test_explicit_model_argument_wins(monkeypatch):
    monkeypatch.setenv("BB_MODEL", "ollama/x")

    settings = resolve_settings(DEFAULT_MODEL, model="openai/gpt-4o")

    assert settings.model == "openai/gpt-4o"


def test_default_model_is_used_when_nothing_is_set():
    settings = resolve_settings()
    assert settings.model == DEFAULT_MODEL


def test_redacted_never_leaks_the_key():
    settings = LLMSettings(model="openai/gpt-4o", api_base="https://x/v1", api_key="sk-very-secret")

    payload = settings.redacted()

    assert payload["api_key"] == "***"
    assert "sk-very-secret" not in str(payload)


def test_env_file_candidates_respect_explicit_override(monkeypatch, tmp_path):
    monkeypatch.setenv("BB_ENV_FILE", str(tmp_path / "custom.env"))

    paths = env_file_candidates(tmp_path)

    assert paths[0] == tmp_path / "custom.env"
    assert tmp_path / ".env" in paths
    assert tmp_path / ".venv" / "bb.env" in paths


def test_extra_body_is_parsed(monkeypatch):
    monkeypatch.setenv("BB_MODEL", "openai/foo")
    monkeypatch.setenv("BB_EXTRA_BODY", '{"think": false, "num_ctx": 8192}')

    settings = resolve_settings()

    assert settings.extra_body == {"think": False, "num_ctx": 8192}


def test_invalid_extra_body_is_rejected(monkeypatch):
    monkeypatch.setenv("BB_EXTRA_BODY", "not-json")

    with pytest.raises(ValueError, match="BB_EXTRA_BODY"):
        resolve_settings()


def test_extra_body_absent_by_default():
    assert resolve_settings().extra_body is None
