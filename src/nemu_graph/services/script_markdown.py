"""Deterministic Markdown source scanner for chapter narrative planning.

The scanner owns event identity and authoritative dialogue. It never rewrites
source text: every event is an exact byte slice, every structural line is
accounted for, and explicit dialogue payloads are preserved verbatim.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from nemu_graph.domain.story_plan import (
    MAX_STORY_PLAN_EVENTS,
    MAX_STORY_PLAN_SCENES,
    EventKind,
    ScriptMarkdownError,
    SourceSpan,
    StoryPlanOptions,
    dialogue_id_for_event,
)
from nemu_graph.errors import InvalidDataError

MAX_SPEAKER_LENGTH = 80
_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})")
_CLOSE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """One exact source slice; dialogue payloads are additionally anchored."""

    event_id: int
    kind: EventKind
    span: SourceSpan
    text: str
    sha256: str
    speaker: str | None = None
    payload: str | None = None
    payload_span: SourceSpan | None = None
    fence: bool = False

    @property
    def dialogue_id(self) -> str | None:
        """Stable identifier for an explicit dialogue record, if any."""

        if self.kind != "dialogue":
            return None
        return dialogue_id_for_event(self.event_id)


@dataclass(frozen=True, slots=True)
class SourceSegment:
    """A contiguous event range that a deterministic scene decision covers."""

    event_start: int
    event_end: int
    heading: str | None
    origin: str
    deterministic: bool

    @property
    def event_count(self) -> int:
        return self.event_end - self.event_start + 1


@dataclass(frozen=True, slots=True)
class ParsedChapter:
    """Lossless source ledger plus the effective scene segmentation."""

    source_sha256: str
    source_length: int
    raw: bytes
    structural_spans: tuple[SourceSpan, ...]
    events: tuple[SourceEvent, ...]
    segments: tuple[SourceSegment, ...]

    def events_for(self, segment: SourceSegment) -> tuple[SourceEvent, ...]:
        return self.events[segment.event_start - 1 : segment.event_end]

    def local_bytes(self, segment: SourceSegment) -> bytes:
        return b"".join(
            self.raw[event.span.byte_start : event.span.byte_end]
            for event in self.events_for(segment)
        )

    def local_digest(self, segment: SourceSegment) -> str:
        return hashlib.sha256(self.local_bytes(segment)).hexdigest()


@dataclass(frozen=True, slots=True)
class _Line:
    number: int
    start: int
    content_end: int
    end: int
    text: str


@dataclass(slots=True)
class _EventDraft:
    start: int
    end: int
    line_start: int
    line_end: int
    kind: EventKind
    speaker: str | None = None
    payload: str | None = None
    payload_start: int | None = None
    fence: bool = False


def parse_chapter_markdown(raw: bytes, options: StoryPlanOptions) -> ParsedChapter:
    """Scan one bounded Markdown chapter into a lossless ledger."""

    lines = _split_lines(raw)
    if not lines:
        raise ScriptMarkdownError("empty_script")

    structural: list[SourceSpan] = []
    drafts: list[_EventDraft] = []
    headings: list[tuple[int, str]] = []

    index = 0
    first_nonblank = True
    while index < len(lines):
        line = lines[index]
        if not line.text.strip():
            structural.append(
                _span(line.start, line.content_end, line.end, line.number, line.number)
            )
            index += 1
            continue

        fence = _FENCE.match(line.text)
        if fence is not None:
            closing = _find_fence_close(lines, index + 1, fence.group(2))
            last = lines[closing]
            drafts.append(
                _EventDraft(
                    start=line.start,
                    end=last.end,
                    line_start=line.number,
                    line_end=last.number,
                    kind="opaque",
                    fence=True,
                )
            )
            index = closing + 1
            first_nonblank = False
            continue

        if first_nonblank and line.text.startswith("# "):
            structural.append(
                _span(line.start, line.content_end, line.end, line.number, line.number)
            )
            first_nonblank = False
            index += 1
            continue
        first_nonblank = False

        if line.text.startswith("## Scene:"):
            title = _heading_title(line.text)
            structural.append(
                _span(line.start, line.content_end, line.end, line.number, line.number)
            )
            headings.append((len(drafts), title))
            index += 1
            continue

        draft = _classify_event(line)
        drafts.append(draft)
        index += 1

    if not drafts:
        raise ScriptMarkdownError("empty_script")
    if len(drafts) > MAX_STORY_PLAN_EVENTS:
        raise ScriptMarkdownError("source_limit")

    _require_heading_bodies(headings, len(drafts))
    events = tuple(
        _event_from_draft(raw, draft, position) for position, draft in enumerate(drafts, 1)
    )
    line_to_event = _line_index(events)
    overrides = _resolve_overrides(options, events, line_to_event, headings)
    segments = _build_segments(events, headings, overrides, options.boundary_mode)
    if len(segments) > MAX_STORY_PLAN_SCENES:
        raise ScriptMarkdownError("source_limit")

    return ParsedChapter(
        source_sha256=hashlib.sha256(raw).hexdigest(),
        source_length=len(raw),
        raw=raw,
        structural_spans=tuple(structural),
        events=events,
        segments=tuple(segments),
    )


def segment_unheaded(
    parsed: ParsedChapter,
    segment: SourceSegment,
    ranges: tuple[tuple[int, int], ...],
) -> tuple[SourceSegment, ...]:
    """Replace one eligible segment with ordered contiguous local ranges."""

    produced: list[SourceSegment] = []
    for local_start, local_end in ranges:
        produced.append(
            SourceSegment(
                event_start=segment.event_start + local_start - 1,
                event_end=segment.event_start + local_end - 1,
                heading=None,
                origin="unheaded",
                deterministic=True,
            )
        )
    return tuple(produced)


def _split_lines(raw: bytes) -> list[_Line]:
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ScriptMarkdownError("invalid_markdown")
    if b"\x00" in raw:
        raise ScriptMarkdownError("invalid_markdown")
    if b"\r" in raw.replace(b"\r\n", b""):
        raise ScriptMarkdownError("invalid_markdown")

    lines: list[_Line] = []
    position = 0
    length = len(raw)
    number = 0
    while position < length:
        newline = raw.find(b"\n", position)
        if newline == -1:
            content_end = length
            end = length
        else:
            if newline > position and raw[newline - 1 : newline] == b"\r":
                content_end = newline - 1
            else:
                content_end = newline
            end = newline + 1
        number += 1
        try:
            text = raw[position:content_end].decode("utf-8")
        except UnicodeDecodeError:
            raise ScriptMarkdownError("invalid_markdown") from None
        lines.append(_Line(number, position, content_end, end, text))
        position = end
    return lines


def _span(start: int, content_end: int, end: int, line_start: int, line_end: int) -> SourceSpan:
    return SourceSpan(
        byte_start=start,
        byte_end=end if end > start else content_end,
        line_start=line_start,
        line_end=line_end,
    )


def _find_fence_close(lines: list[_Line], start: int, opening: str) -> int:
    character = opening[0]
    length = len(opening)
    for index in range(start, len(lines)):
        match = _CLOSE_FENCE.match(lines[index].text)
        if match is None:
            continue
        marker = match.group(1)
        if marker[0] == character and len(marker) >= length:
            return index
    raise ScriptMarkdownError("invalid_markdown")


def _heading_title(text: str) -> str:
    if not text.startswith("## Scene:"):
        raise ScriptMarkdownError("invalid_markdown")
    remainder = text[len("## Scene:") :]
    if not remainder.startswith(" ") or not remainder.strip():
        raise ScriptMarkdownError("invalid_markdown")
    return remainder.strip()


def _classify_event(line: _Line) -> _EventDraft:
    dialogue = _dialogue_prefix(line.text)
    if dialogue is None:
        return _EventDraft(
            start=line.start,
            end=line.end,
            line_start=line.number,
            line_end=line.number,
            kind="opaque",
        )
    speaker, payload, payload_char_start = dialogue
    payload_start = line.start + len(line.text[:payload_char_start].encode("utf-8"))
    return _EventDraft(
        start=line.start,
        end=line.end,
        line_start=line.number,
        line_end=line.number,
        kind="dialogue",
        speaker=speaker,
        payload=payload,
        payload_start=payload_start,
    )


def _dialogue_prefix(text: str) -> tuple[str, str, int] | None:
    if text.startswith("**"):
        rest = text[2:]
        marker = rest.find(":**")
        if marker == -1:
            return None
        speaker = rest[:marker]
        if not _valid_speaker(speaker):
            return None
        tail = rest[marker + 3 :]
        if not tail.startswith(" "):
            raise ScriptMarkdownError("invalid_markdown")
        payload = tail[1:]
        if not payload.strip():
            raise ScriptMarkdownError("invalid_markdown")
        return speaker, payload, 2 + marker + 4
    if text.startswith("> "):
        rest = text[2:]
        marker = rest.find(":")
        if marker == -1:
            return None
        speaker = rest[:marker]
        if not _valid_speaker(speaker):
            return None
        tail = rest[marker + 1 :]
        if not tail.startswith(" "):
            raise ScriptMarkdownError("invalid_markdown")
        payload = tail[1:]
        if not payload.strip():
            raise ScriptMarkdownError("invalid_markdown")
        return speaker, payload, 2 + marker + 2
    return None


def _valid_speaker(speaker: str) -> bool:
    if not 1 <= len(speaker) <= MAX_SPEAKER_LENGTH:
        return False
    if not unicodedata.category(speaker[0]).startswith("L"):
        return False
    return all(
        unicodedata.category(character)[0] in {"L", "M", "N"} or character in " .'\u2019-"
        for character in speaker
    )


def _event_from_draft(raw: bytes, draft: _EventDraft, event_id: int) -> SourceEvent:
    data = raw[draft.start : draft.end]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ScriptMarkdownError("invalid_markdown") from None
    span = SourceSpan(
        byte_start=draft.start,
        byte_end=draft.end,
        line_start=draft.line_start,
        line_end=draft.line_end,
    )
    payload_span: SourceSpan | None = None
    if draft.kind == "dialogue":
        assert draft.payload_start is not None and draft.payload is not None
        payload_end = draft.end
        terminator = 1 if raw[payload_end - 1 : payload_end] == b"\n" else 0
        if terminator and payload_end >= 2 and raw[payload_end - 2 : payload_end - 1] == b"\r":
            terminator = 2
        payload_end -= terminator
        payload_span = SourceSpan(
            byte_start=draft.payload_start,
            byte_end=payload_end,
            line_start=draft.line_start,
            line_end=draft.line_end,
        )
    return SourceEvent(
        event_id=event_id,
        kind=draft.kind,
        span=span,
        text=text,
        sha256=hashlib.sha256(data).hexdigest(),
        speaker=draft.speaker,
        payload=draft.payload,
        payload_span=payload_span,
        fence=draft.fence,
    )


def _line_index(events: tuple[SourceEvent, ...]) -> dict[int, int]:
    index: dict[int, int] = {}
    for position, event in enumerate(events, 1):
        for line in range(event.span.line_start, event.span.line_end + 1):
            index[line] = position
    return index


def _require_heading_bodies(headings: list[tuple[int, str]], event_count: int) -> None:
    for position, (event_index, _title) in enumerate(headings):
        following = headings[position + 1][0] if position + 1 < len(headings) else event_count
        if following <= event_index:
            raise ScriptMarkdownError("invalid_markdown")


def _resolve_overrides(
    options: StoryPlanOptions,
    events: tuple[SourceEvent, ...],
    line_to_event: dict[int, int],
    headings: list[tuple[int, str]],
) -> tuple[int, ...]:
    if not options.boundary_lines:
        return ()
    headed_starts = {
        events[event_index].span.line_start
        for event_index, _title in headings
        if event_index < len(events)
    }
    resolved: list[int] = []
    for line in options.boundary_lines:
        event_position = line_to_event.get(line)
        if event_position is None:
            raise ScriptMarkdownError("invalid_scene_boundary")
        event = events[event_position - 1]
        if event.span.line_start != line:
            raise ScriptMarkdownError("invalid_scene_boundary")
        if line in headed_starts:
            raise ScriptMarkdownError("invalid_scene_boundary")
        resolved.append(event_position)
    if len(set(resolved)) != len(resolved):
        raise ScriptMarkdownError("invalid_scene_boundary")
    if tuple(sorted(resolved)) != tuple(resolved):
        raise ScriptMarkdownError("invalid_scene_boundary")
    return tuple(resolved)


def _build_segments(
    events: tuple[SourceEvent, ...],
    headings: list[tuple[int, str]],
    overrides: tuple[int, ...],
    boundary_mode: str,
) -> list[SourceSegment]:
    cuts: dict[int, tuple[str, str | None]] = {}
    for event_index, heading_title in headings:
        if event_index >= len(events):
            raise ScriptMarkdownError("invalid_markdown")
        cuts[event_index + 1] = ("heading", heading_title)
    for event_position in overrides:
        cuts.setdefault(event_position, ("override", None))

    ordered = sorted(cuts)
    segments: list[SourceSegment] = []
    first_cut = ordered[0] if ordered else len(events) + 1
    prefix_end = first_cut - 1
    if prefix_end >= 1:
        segments.append(
            SourceSegment(
                event_start=1,
                event_end=prefix_end,
                heading=None,
                origin="unheaded",
                deterministic=boundary_mode == "explicit" or prefix_end == 1,
            )
        )

    for position, start in enumerate(ordered):
        end = ordered[position + 1] - 1 if position + 1 < len(ordered) else len(events)
        origin, title = cuts[start]
        segments.append(
            SourceSegment(
                event_start=start,
                event_end=end,
                heading=title,
                origin=origin,
                deterministic=True,
            )
        )
    return segments


def parse_or_raise(raw: bytes, options: StoryPlanOptions) -> ParsedChapter:
    try:
        return parse_chapter_markdown(raw, options)
    except InvalidDataError:
        raise


__all__ = [
    "MAX_SPEAKER_LENGTH",
    "ParsedChapter",
    "SourceEvent",
    "SourceSegment",
    "parse_chapter_markdown",
    "parse_or_raise",
    "segment_unheaded",
]
