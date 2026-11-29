"""Provider-neutral generation request and result types."""

from __future__ import annotations

from dataclasses import dataclass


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
class RenderRequest:
    prompt: str
    width: int
    height: int
    seed: int

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("prompt must be nonblank")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("dimensions must be positive")


@dataclass(frozen=True, slots=True)
class RenderResult:
    png: bytes
