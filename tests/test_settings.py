"""Configuration boundary tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from nemu_graph.errors import ConfigError
from nemu_graph.settings import load_settings

EXAMPLE_ENV = Path(__file__).resolve().parents[1] / ".env.example"


def _write_env(tmp_path: Path, content: str, name: str = "test.env") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_defaults_are_offline_and_side_effect_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    settings = load_settings()

    assert settings.workspace_root == Path("workspaces")
    assert settings.log_level == "INFO"
    assert settings.llm_provider == "disabled"
    assert settings.deepseek_api_key is None
    assert settings.deepseek_base_url == "https://api.deepseek.com"
    assert settings.deepseek_model == "deepseek-flash"
    assert settings.deepseek_thinking_mode == "disabled"
    assert settings.render_backend == "disabled"
    assert not (tmp_path / "workspaces").exists()


def test_checked_in_example_matches_defaults() -> None:
    example = load_settings(EXAMPLE_ENV)
    defaults = load_settings()

    assert example.model_dump() == defaults.model_dump()


def test_process_environment_overrides_dotenv_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _write_env(tmp_path, "NEMU_DEEPSEEK_MODEL=from-file\n")
    monkeypatch.setenv("NEMU_DEEPSEEK_MODEL", "from-environment")

    settings = load_settings(env_file)

    assert settings.deepseek_model == "from-environment"


def test_valid_deepseek_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEMU_LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("NEMU_DEEPSEEK_API_KEY", "sk-local-test")
    monkeypatch.setenv("NEMU_DEEPSEEK_BASE_URL", "https://api.example.invalid/v1")

    settings = load_settings()

    assert settings.llm_provider == "deepseek"
    assert settings.deepseek_api_key is not None
    assert settings.deepseek_api_key.get_secret_value() == "sk-local-test"
    assert settings.deepseek_base_url == "https://api.example.invalid/v1"


@pytest.mark.parametrize("key", [None, "", "   "])
def test_deepseek_requires_nonblank_key(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    monkeypatch.setenv("NEMU_LLM_PROVIDER", "deepseek")
    if key is not None:
        monkeypatch.setenv("NEMU_DEEPSEEK_API_KEY", key)

    with pytest.raises(ConfigError) as excinfo:
        load_settings()

    assert excinfo.value.code == "invalid_config"
    assert "deepseek_api_key" in str(excinfo.value) or "invalid_setting" in str(excinfo.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.deepseek.com",
        "ftp://api.deepseek.com",
        "https://user:pass@api.deepseek.com",
        "https://api.deepseek.com?token=secret",
        "https://api.deepseek.com#fragment",
        "not-a-url",
    ],
)
def test_unsafe_base_url_is_rejected(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("NEMU_DEEPSEEK_BASE_URL", url)

    with pytest.raises(ConfigError) as excinfo:
        load_settings()

    assert excinfo.value.code == "invalid_config"
    assert "user:pass" not in str(excinfo.value)
    assert "token=secret" not in str(excinfo.value)


def test_missing_explicit_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as excinfo:
        load_settings(tmp_path / "missing.env")

    assert "missing or unreadable" in str(excinfo.value)


def test_unreadable_explicit_file_is_rejected(tmp_path: Path) -> None:
    env_file = _write_env(tmp_path, "NEMU_LOG_LEVEL=DEBUG\n")
    env_file.chmod(0)
    try:
        with pytest.raises(ConfigError) as excinfo:
            load_settings(env_file)
    finally:
        env_file.chmod(0o600)

    assert "missing or unreadable" in str(excinfo.value)


def test_unknown_dotenv_key_is_rejected_without_echoing_values(tmp_path: Path) -> None:
    env_file = _write_env(tmp_path, "NEMU_UNKNOWN_SETTING=super-secret-value\n")

    with pytest.raises(ConfigError) as excinfo:
        load_settings(env_file)

    message = str(excinfo.value)
    assert "unknown_setting" in message
    assert "super-secret-value" not in message


def test_comfyui_renderer_is_accepted_without_instantiating_a_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEMU_RENDER_BACKEND", "comfyui")

    settings = load_settings()

    assert settings.render_backend == "comfyui"
    assert settings.comfyui_base_url == "http://127.0.0.1:8188"


def test_comfyui_base_url_must_be_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEMU_COMFYUI_BASE_URL", "https://example.com:8188")

    with pytest.raises(ConfigError):
        load_settings()


def test_unused_fields_are_still_type_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEMU_LLM_PROVIDER", "disabled")
    monkeypatch.setenv("NEMU_DEEPSEEK_BASE_URL", "not-a-url")

    with pytest.raises(ConfigError):
        load_settings()


def test_unknown_process_environment_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNRELATED_SECRET", "ignored")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")

    settings = load_settings()

    assert settings.llm_provider == "disabled"


def test_blank_model_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEMU_DEEPSEEK_MODEL", "   ")

    with pytest.raises(ConfigError):
        load_settings()


def test_structured_generation_defaults_are_bounded_and_offline() -> None:
    settings = load_settings()

    assert settings.generation_input_token_ceiling == 5120
    assert settings.generation_output_token_ceiling == 1024
    assert settings.generation_stage_output_token_ceilings == {
        "script_parse": 2048,
        "narrative_plan": 2048,
        "continuity": 2048,
        "concept_brief": 1024,
        "direction": 4096,
    }
    assert settings.generation_stage_timeout_seconds == 30.0
    assert settings.generation_request_limit_per_minute == 6
    assert settings.generation_token_limit_per_minute == 30720
    assert settings.generation_repair_credits == 1
    assert settings.generation_throttle_credits == 1
    assert settings.generation_input_price_usd_per_million is None
    assert settings.generation_output_price_usd_per_million is None


def test_deepseek_thinking_and_stage_output_ceilings_are_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEMU_DEEPSEEK_THINKING_MODE", "enabled")
    monkeypatch.setenv(
        "NEMU_GENERATION_STAGE_OUTPUT_TOKEN_CEILINGS",
        '{"narrative_plan":8192,"continuity":512}',
    )

    settings = load_settings()

    assert settings.deepseek_thinking_mode == "enabled"
    assert settings.generation_stage_output_token_ceilings["narrative_plan"] == 8192
    assert settings.generation_stage_output_token_ceilings["continuity"] == 512
    # Omitted stages keep their defaults.
    assert settings.generation_stage_output_token_ceilings["script_parse"] == 2048


@pytest.mark.parametrize(
    "value",
    [
        '{"unknown":1024}',
        '{"narrative_plan":0}',
        '{"narrative_plan":999999}',
        '{"narrative_plan":true}',
        "not-a-json-object",
    ],
)
def test_stage_output_ceilings_are_validated(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("NEMU_GENERATION_STAGE_OUTPUT_TOKEN_CEILINGS", value)

    with pytest.raises(ConfigError):
        load_settings()


def test_unknown_thinking_mode_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEMU_DEEPSEEK_THINKING_MODE", "sometimes")

    with pytest.raises(ConfigError):
        load_settings()


def test_structured_generation_prices_are_decimal_and_never_negative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEMU_GENERATION_INPUT_PRICE_USD_PER_MILLION", "0.14")
    monkeypatch.setenv("NEMU_GENERATION_OUTPUT_PRICE_USD_PER_MILLION", "0.28")

    settings = load_settings()

    assert str(settings.generation_input_price_usd_per_million) == "0.14"
    assert str(settings.generation_output_price_usd_per_million) == "0.28"

    monkeypatch.setenv("NEMU_GENERATION_INPUT_PRICE_USD_PER_MILLION", "-1")
    with pytest.raises(ConfigError):
        load_settings()


@pytest.mark.parametrize(
    "key",
    [
        "NEMU_GENERATION_INPUT_TOKEN_CEILING=0",
        "NEMU_GENERATION_OUTPUT_TOKEN_CEILING=999999",
        "NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE=0",
        "NEMU_GENERATION_REPAIR_CREDITS=2",
        "NEMU_GENERATION_THROTTLE_CREDITS=2",
        "NEMU_GENERATION_STAGE_TIMEOUT_SECONDS=0",
    ],
)
def test_structured_generation_limits_are_bounded(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    name, value = key.split("=", 1)
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError):
        load_settings()
