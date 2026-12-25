"""OpenAI preset, env key fallback, and Ask GM tool-gating tests."""
import json

import pytest

from sakaki_gm.llm_config import (
    DEFAULT_CONFIG,
    PRESETS,
    load_config,
    model_profile_key,
    resolve_api_key,
    resolve_ask_gm_mode,
)


def test_presets_keep_spacexai_and_add_openai():
    assert list(PRESETS) == ["spacexai", "openai", "openai_compatible"]
    assert PRESETS["spacexai"] == {
        "base_url": "https://api.x.ai/v1",
        "model": "grok-4.7",
    }
    assert PRESETS["openai"] == {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
    }
    assert PRESETS["openai_compatible"]["base_url"] == "http://127.0.0.1:11434/v1"
    assert DEFAULT_CONFIG["models"][0]["provider"] == "spacexai"
    assert DEFAULT_CONFIG["models"][0]["model"] == "grok-4.7"


def test_existing_saved_configs_keep_working(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "primary",
                        "label": "Default",
                        "provider": "spacexai",
                        "base_url": "https://api.x.ai/v1",
                        "model": "grok-4.7",
                        "api_key": "",
                    },
                    {
                        "id": "local",
                        "label": "Local",
                        "provider": "openai_compatible",
                        "base_url": "http://127.0.0.1:11434/v1",
                        "model": "llama",
                        "api_key": "",
                    },
                ],
                "default_model_id": "primary",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_config(config)
    assert loaded["default_model_id"] == "primary"
    assert loaded["models"][0]["provider"] == "spacexai"
    assert loaded["models"][1]["provider"] == "openai_compatible"
    assert loaded["llm"]["provider"] == "spacexai"

    empty = load_config(tmp_path / "missing.json")
    assert empty["models"][0]["provider"] == "spacexai"
    assert empty["models"][0]["base_url"] == PRESETS["spacexai"]["base_url"]


def test_openai_blank_key_uses_openai_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "env-openai-key")
    monkeypatch.setenv("XAI_API_KEY", "env-xai-key")

    assert resolve_api_key({
        "provider": "openai",
        "api_key": "",
    }) == "env-openai-key"
    assert resolve_api_key({
        "provider": "openai",
        "api_key": "typed-openai-key",
    }) == "typed-openai-key"
    assert resolve_api_key({
        "provider": "spacexai",
        "api_key": "",
    }) == "env-xai-key"
    assert resolve_api_key({
        "provider": "openai_compatible",
        "api_key": "",
    }) == "env-xai-key"


def test_openai_blank_key_does_not_use_xai_or_local(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("XAI_API_KEY", "env-xai-key")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        resolve_api_key({"provider": "openai", "api_key": ""})

    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert resolve_api_key({
        "provider": "openai_compatible",
        "api_key": "",
    }) == "local"


def test_resolve_ask_gm_mode_gates_openai_as_strong():
    official = {
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
        "rag_mode": "tools",
    }
    local = {
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "llama-8b",
        "rag_mode": "tools",
    }
    mislabeled_official = {
        "provider": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6.2-sol",
        "rag_mode": "tools",
    }
    key_official = model_profile_key(official)

    assert resolve_ask_gm_mode(official, {}) == "tools"
    assert resolve_ask_gm_mode(
        official,
        {key_official: ["tool_use", "structured_json", "chat"]},
    ) == "tools"
    assert resolve_ask_gm_mode(
        official,
        {key_official: ["chat", "vision"]},
    ) == "context"
    assert resolve_ask_gm_mode({**official, "rag_mode": "context"}, {}) == "context"

    # Local openai_compatible stays on app-retrieved context until labeled.
    assert resolve_ask_gm_mode(local, {}) == "context"
    # Official OpenAI URL is strong even if an older row still says compatible.
    assert resolve_ask_gm_mode(mislabeled_official, {}) == "tools"
