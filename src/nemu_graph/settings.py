"""Typed runtime settings and the single configuration boundary.

Settings are read from the process environment and, optionally, one explicitly
supplied dotenv file. No dotenv file is discovered implicitly, and loading has no
side effects beyond reading that file.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.networks import HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError

from nemu_graph.errors import ConfigError

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LLMProviderName = Literal["disabled", "deepseek"]
RenderBackendName = Literal["disabled", "comfyui"]
ThinkingMode = Literal["enabled", "disabled"]
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_STRUCTURED_OUTPUT_STAGES = frozenset(
    {"script_parse", "narrative_plan", "continuity", "concept_brief", "direction"}
)
DEFAULT_STAGE_OUTPUT_TOKEN_CEILINGS: dict[str, int] = {
    "script_parse": 2048,
    "narrative_plan": 2048,
    "continuity": 2048,
    "concept_brief": 1024,
    "direction": 4096,
}

_URL_ADAPTER: TypeAdapter[HttpUrl] = TypeAdapter(HttpUrl)


class Settings(BaseSettings):
    """Validated NemuGraph runtime configuration."""

    model_config = SettingsConfigDict(
        env_prefix="NEMU_",
        extra="forbid",
        case_sensitive=False,
    )

    workspace_root: Path = Path("./workspaces")
    log_level: LogLevel = "INFO"
    llm_provider: LLMProviderName = "disabled"
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = Field(default="deepseek-flash", min_length=1)
    deepseek_thinking_mode: ThinkingMode = "disabled"
    render_backend: RenderBackendName = "disabled"
    comfyui_base_url: str = "http://127.0.0.1:8188"
    render_connect_timeout_seconds: float = Field(default=3.0, gt=0, le=30)
    render_request_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    render_poll_interval_seconds: float = Field(default=1.0, gt=0, le=30)
    render_total_wait_seconds: float = Field(default=120.0, gt=0, le=900)
    generation_input_token_ceiling: int = Field(default=5120, ge=512, le=32768)
    generation_output_token_ceiling: int = Field(default=1024, ge=64, le=8192)
    generation_stage_output_token_ceilings: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_STAGE_OUTPUT_TOKEN_CEILINGS)
    )
    generation_stage_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    generation_request_limit_per_minute: int = Field(default=6, ge=1, le=600)
    generation_token_limit_per_minute: int = Field(default=30720, ge=1024, le=10_000_000)
    generation_repair_credits: int = Field(default=1, ge=0, le=1)
    generation_throttle_credits: int = Field(default=1, ge=0, le=1)
    generation_input_price_usd_per_million: Decimal | None = None
    generation_output_price_usd_per_million: Decimal | None = None

    @field_validator(
        "generation_input_token_ceiling",
        "generation_output_token_ceiling",
        "generation_request_limit_per_minute",
        "generation_token_limit_per_minute",
        "generation_repair_credits",
        "generation_throttle_credits",
        mode="before",
    )
    @classmethod
    def _counts_are_not_booleans(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("count: bool")
        return value

    @field_validator("generation_stage_output_token_ceilings", mode="before")
    @classmethod
    def _stage_output_ceilings_are_bounded(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("stage_output_token_ceilings: object_required")
        merged = dict(DEFAULT_STAGE_OUTPUT_TOKEN_CEILINGS)
        for stage, limit in value.items():
            if not isinstance(stage, str) or stage not in _STRUCTURED_OUTPUT_STAGES:
                raise ValueError("stage_output_token_ceilings: unknown_stage")
            if isinstance(limit, bool) or type(limit) is not int:
                raise ValueError("stage_output_token_ceilings: count")
            if not 64 <= limit <= 8192:
                raise ValueError("stage_output_token_ceilings: out_of_range")
            merged[stage] = limit
        return merged

    @field_validator(
        "generation_input_price_usd_per_million",
        "generation_output_price_usd_per_million",
        mode="before",
    )
    @classmethod
    def _prices_are_finite_and_bounded(cls, value: Any) -> Any:
        if value is None or isinstance(value, Decimal):
            parsed = value
        else:
            try:
                parsed = Decimal(str(value))
            except (InvalidOperation, ValueError):
                raise ValueError("price: invalid") from None
        if parsed is None:
            return None
        if not parsed.is_finite() or parsed < 0 or parsed > Decimal("1000000"):
            raise ValueError("price: out_of_range")
        return parsed

    @field_validator("workspace_root")
    @classmethod
    def _workspace_root_is_not_empty(cls, value: Path) -> Path:
        if not str(value):
            raise ValueError("workspace_root: empty")
        return value

    @field_validator("deepseek_base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        try:
            parsed = _URL_ADAPTER.validate_python(value)
        except ValidationError:
            raise ValueError("deepseek_base_url: invalid_url") from None
        if parsed.scheme != "https":
            raise ValueError("deepseek_base_url: https_required")
        if parsed.username or parsed.password:
            raise ValueError("deepseek_base_url: credentials_not_allowed")
        if parsed.query or parsed.fragment:
            raise ValueError("deepseek_base_url: query_or_fragment_not_allowed")
        return str(parsed).rstrip("/")

    @field_validator("deepseek_model")
    @classmethod
    def _model_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("deepseek_model: blank")
        return value

    @field_validator("comfyui_base_url")
    @classmethod
    def _validate_comfyui_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "http":
            raise ValueError("comfyui_base_url: http_required")
        if parts.username or parts.password:
            raise ValueError("comfyui_base_url: credentials_not_allowed")
        if parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("comfyui_base_url: loopback_required")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("comfyui_base_url: path_or_query_not_allowed")
        try:
            port = parts.port
        except ValueError:
            raise ValueError("comfyui_base_url: invalid_port") from None
        if port is None or not 1 <= port <= 65535:
            raise ValueError("comfyui_base_url: invalid_port")
        host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
        return f"http://{host}:{port}"

    @model_validator(mode="after")
    def _validate_selected_provider(self) -> Settings:
        if self.llm_provider == "deepseek":
            secret = self.deepseek_api_key
            if secret is None or not secret.get_secret_value().strip():
                raise ValueError("deepseek_api_key: required_for_deepseek")
        return self


def _safe_validation_message(error: ValidationError) -> str:
    """Describe validation failures without echoing values or free-form text."""

    details: list[str] = []
    for item in error.errors():
        error_type = str(item.get("type", "invalid"))
        location = ".".join(str(part) for part in item.get("loc", ()) if isinstance(part, str))
        if error_type == "extra_forbidden":
            details.append("unknown_setting=extra_forbidden")
        elif location and location.split(".")[0] in Settings.model_fields:
            details.append(f"{location}={error_type}")
        else:
            details.append(f"invalid_setting={error_type}")
    if not details:
        details.append("invalid_configuration")
    return "invalid configuration: " + ", ".join(details)


def load_settings(env_file: Path | None = None) -> Settings:
    """Load and validate settings from the environment and an optional dotenv file.

    Process environment values override values from ``env_file``, which override
    defaults. An explicitly supplied file must exist and be readable. Unknown keys
    in that file are rejected.
    """

    if env_file is not None:
        path = Path(env_file)
        try:
            with path.open("rb") as handle:
                handle.read(1)
        except OSError:
            raise ConfigError("settings file is missing or unreadable") from None
        env_source: str | None = str(path)
    else:
        env_source = None

    try:
        return Settings(_env_file=env_source)  # type: ignore[call-arg]
    except ValidationError as error:
        raise ConfigError(_safe_validation_message(error)) from None
    except SettingsError:
        raise ConfigError("settings file is invalid") from None
