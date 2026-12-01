"""Deterministic, no-network provider doubles for offline tests and demos."""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections import deque
from collections.abc import Callable, Sequence

from nemu_graph.domain.concept_png import PNG_SIGNATURE
from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.domain.project_codec import encode_json
from nemu_graph.generation.models import (
    CONCEPT_FIXTURE_DIMENSIONS,
    CONCEPT_FIXTURE_RECIPE,
    CONCEPT_FIXTURE_VERSION,
    LLMRequest,
    LLMResult,
    RenderRequest,
    RenderResult,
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


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    chunk = kind + payload
    return struct.pack(">I", len(payload)) + chunk + struct.pack(">I", zlib.crc32(chunk))


class FixtureConceptRenderBackend:
    """Render a synthetic, deterministic color sheet entirely in memory."""

    def render(self, request: RenderRequest) -> RenderResult:
        concept = request.concept
        if concept is None or (
            concept.backend_recipe,
            concept.backend_version,
            (concept.width, concept.height),
        ) != (CONCEPT_FIXTURE_RECIPE, CONCEPT_FIXTURE_VERSION, CONCEPT_FIXTURE_DIMENSIONS):
            raise ValueError("fixture concept request is invalid")
        return _fixture_png(encode_json(concept), request.width, request.height)


class FixtureVisualRenderBackend:
    def render(self, request: RenderRequest) -> RenderResult:
        if (
            request.concept is not None
            or request.continuity_references
            or (request.width, request.height) != CONCEPT_FIXTURE_DIMENSIONS
        ):
            raise ValueError("fixture visual render request is invalid")
        identity = b"\0".join(
            (
                request.prompt.encode("utf-8"),
                str(request.seed).encode("ascii"),
                *(encode_json(ref) for ref in request.concept_references),
            )
        )
        return _fixture_png(identity, request.width, request.height)


def _fixture_png(identity: bytes, width: int, height: int) -> RenderResult:
    digest = hashlib.sha256(identity).digest()
    colors = tuple(digest[index : index + 3] for index in range(0, 24, 3))
    rows = b"".join(
        b"\x00" + b"".join(colors[(x + y) % len(colors)] for x in range(width))
        for y in range(height)
    )
    return RenderResult(
        png=(
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(rows))
            + _png_chunk(b"IEND", b"")
        )
    )


__all__ = [
    "FixtureConceptRenderBackend",
    "FixtureLLMProvider",
    "FixtureVisualRenderBackend",
    "StructuredReply",
]
