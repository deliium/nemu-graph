"""Deterministic, no-network provider doubles for offline tests and demos."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.generation.models import (
    LLMRequest,
    LLMResult,
    StructuredLLMRequest,
    StructuredLLMResult,
)

StructuredReply = StructuredLLMResult | Exception
ReplyFactory = Callable[[StructuredLLMRequest, ExecutionControl], StructuredLLMResult]


class FixtureLLMProvider:
    """A scripted provider that records calls and never opens a socket."""

    def __init__(
        self,
        structured: Sequence[StructuredReply] | None = None,
        *,
        text: Sequence[str] | None = None,
        factory: ReplyFactory | None = None,
    ) -> None:
        self._structured = deque(structured or ())
        self._text = deque(text or ())
        self._factory = factory
        self.requests: list[StructuredLLMRequest] = []
        self.text_requests: list[LLMRequest] = []
        self.executions: list[ExecutionControl] = []

    @property
    def call_count(self) -> int:
        return len(self.requests)

    def generate(self, request: LLMRequest) -> LLMResult:
        self.text_requests.append(request)
        if self._text:
            return LLMResult(text=self._text.popleft())
        return LLMResult(text="fixture")

    def generate_structured(
        self,
        request: StructuredLLMRequest,
        execution: ExecutionControl,
    ) -> StructuredLLMResult:
        self.requests.append(request)
        self.executions.append(execution)
        if self._factory is not None:
            return self._factory(request, execution)
        if not self._structured:
            raise AssertionError("fixture provider has no scripted structured reply")
        reply = self._structured.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply


__all__ = ["FixtureLLMProvider", "StructuredReply"]
