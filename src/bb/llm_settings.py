"""LLM provider configuration: model / base_url / api_key resolution.

Resolution priority for each field:

1. explicit argument (``model=``) or a real environment variable
2. ``BB_MODEL`` / ``BB_API_BASE`` / ``BB_API_KEY``
3. provider-native variables (``OPENAI_API_KEY``, ``DEEPSEEK_API_KEY``, ...)
4. litellm defaults (e.g. ``ollama/`` -> http://localhost:11434)

The point is that swapping providers is a config change, not a code change:
any endpoint litellm can speak to (OpenAI-compatible vendors, vLLM, OneAPI,
OpenRouter, ...) works by setting three values.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "ollama/gemma4:12b"

# provider prefix -> canonical api key variable used by litellm
PROVIDER_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "azure": "AZURE_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "dashscope": "DASHSCOPE_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "zhipu": "ZHIPUAI_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
    "together_ai": "TOGETHERAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}

# provider prefix -> canonical base url variable
PROVIDER_BASE_ENV = {
    "openai": "OPENAI_API_BASE",
    "deepseek": "DEEPSEEK_API_BASE",
    "moonshot": "MOONSHOT_API_BASE",
    "dashscope": "DASHSCOPE_API_BASE",
    "qwen": "DASHSCOPE_API_BASE",
    "zhipu": "ZHIPUAI_API_BASE",
    "siliconflow": "SILICONFLOW_API_BASE",
    "openrouter": "OPENROUTER_API_BASE",
}

OLLAMA_PREFIXES = ("ollama/", "ollama_chat/")


@dataclass(frozen=True)
class LLMSettings:
    model: str
    api_base: str | None = None
    api_key: str | None = None
    extra_body: dict[str, Any] | None = None

    @property
    def provider(self) -> str:
        return self.model.split("/", 1)[0] if "/" in self.model else "openai"

    @property
    def is_local(self) -> bool:
        return self.model.startswith(OLLAMA_PREFIXES)

    def redacted(self) -> dict[str, Any]:
        """Safe to log: never echoes the key."""
        return {
            "model": self.model,
            "provider": self.provider,
            "api_base": self.api_base or "(provider default)",
            "api_key": "***" if self.api_key else "(none)",
            "extra_body": self.extra_body or {},
        }


def load_env_file(path: str | Path) -> dict[str, str]:
    """Minimal .env parser: KEY=VALUE, # comments, optional quotes, optional 'export '."""
    p = Path(path)
    if not p.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def env_file_candidates(root: str | Path | None = None) -> list[Path]:
    base = Path(root) if root is not None else Path.cwd()
    candidates: list[Path] = []
    explicit = os.environ.get("BB_ENV_FILE")
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(base / ".env")
    # Per-user, per-venv config so keys never live in the repo.
    candidates.append(base / ".venv" / "bb.env")
    return candidates


def bootstrap_env(root: str | Path | None = None) -> list[Path]:
    """Load env files without overriding variables already set in the process."""
    loaded: list[Path] = []
    for path in env_file_candidates(root):
        if not path.is_file():
            continue
        for key, value in load_env_file(path).items():
            os.environ.setdefault(key, value)
        loaded.append(path)
    return loaded


def resolve_settings(default_model: str = DEFAULT_MODEL, *, model: str | None = None) -> LLMSettings:
    name = (model or os.environ.get("BB_MODEL") or default_model).strip()
    api_base = _clean(os.environ.get("BB_API_BASE"))
    api_key = _clean(os.environ.get("BB_API_KEY"))
    provider = name.split("/", 1)[0] if "/" in name else "openai"

    if api_key is None and not name.startswith(OLLAMA_PREFIXES):
        env_name = PROVIDER_KEY_ENV.get(provider)
        if env_name:
            api_key = _clean(os.environ.get(env_name))

    if api_base is None:
        if name.startswith(OLLAMA_PREFIXES):
            api_base = _clean(os.environ.get("OLLAMA_API_BASE"))
        else:
            env_name = PROVIDER_BASE_ENV.get(provider)
            if env_name:
                api_base = _clean(os.environ.get(env_name))

    extra_body = _parse_extra_body(os.environ.get("BB_EXTRA_BODY"))
    return LLMSettings(model=name, api_base=api_base, api_key=api_key, extra_body=extra_body)


def _parse_extra_body(raw: str | None) -> dict[str, Any] | None:
    """Pass-through provider options, e.g. {"think": false} for Ollama-compatible endpoints."""
    if not raw or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"BB_EXTRA_BODY must be a JSON object: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("BB_EXTRA_BODY must be a JSON object")
    return data


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None
