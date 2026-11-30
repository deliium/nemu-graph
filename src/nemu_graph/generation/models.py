"""Provider-neutral generation request and result types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from nemu_graph.domain.continuity import ContinuityAssetPinV1

StructuredMode = Literal["json_object"]
ChatRole = Literal["system", "user", "assistant"]
FinishReason = Literal["stop", "length", "content_filter", "tool_calls", "unknown"]

MAX_PROMPT_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class LLMRequest:
    prompt: str

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("prompt must be nonblank")


@dataclass(frozen=True, slots=True)
class LLMResult:
    text: str


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """One bounded chat message; roles are fixed and never caller-defined."""

    role: ChatRole
    content: str

    def __post_init__(self) -> None:
        if self.role not in ("system", "user", "assistant"):
            raise ValueError("message role is invalid")
        if not isinstance(self.content, str):
            raise ValueError("message content is invalid")
        if len(self.content.encode("utf-8")) > MAX_PROMPT_BYTES:
            raise ValueError("message content is too large")


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Provider-supplied counts; ``None`` means unknown, never inferred."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens", "total_tokens"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("usage count is invalid")


@dataclass(frozen=True, slots=True)
class StructuredLLMRequest:
    """One single-attempt structured chat request."""

    messages: tuple[ChatMessage, ...]
    model: str
    max_output_tokens: int
    structured_mode: StructuredMode = "json_object"
    options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("messages must be nonempty")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be nonblank")
        if type(self.max_output_tokens) is not int or self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if self.structured_mode != "json_object":
            raise ValueError("structured mode is unsupported")
        options = dict(self.options)
        for key, value in options.items():
            if key not in ("temperature", "top_p"):
                raise ValueError("structured generation option is unsupported")
            maximum = 2 if key == "temperature" else 1
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError("structured generation option must be numeric")
            if not 0 <= value <= maximum:
                raise ValueError("structured generation option is out of range")
        object.__setattr__(self, "options", MappingProxyType(options))


@dataclass(frozen=True, slots=True)
class StructuredLLMResult:
    """One normalized provider reply with optional usage accounting."""

    text: str
    finish_reason: FinishReason
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_ms: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError("text is invalid")
        if self.finish_reason not in (
            "stop",
            "length",
            "content_filter",
            "tool_calls",
            "unknown",
        ):
            raise ValueError("finish reason is invalid")
        if self.latency_ms is not None and (
            type(self.latency_ms) is not int or self.latency_ms < 0
        ):
            raise ValueError("latency is invalid")


@dataclass(frozen=True, slots=True)
class RenderRequest:
    prompt: str
    width: int
    height: int
    seed: int
    continuity_references: tuple[ContinuityAssetPinV1, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("prompt must be nonblank")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("dimensions must be positive")
        if not isinstance(self.continuity_references, tuple) or not all(
            isinstance(item, ContinuityAssetPinV1) for item in self.continuity_references
        ):
            raise ValueError("continuity references are invalid")


@dataclass(frozen=True, slots=True)
class RenderResult:
    png: bytes
