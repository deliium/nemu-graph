"""Lossless Markdown scanning for story planning."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import support

from nemu_graph.domain.story_plan import ScriptMarkdownError, StoryPlanOptions
from nemu_graph.errors import InvalidDataError
from nemu_graph.repositories.script_inputs import (
    MAX_SCRIPT_BYTES,
    load_markdown_source,
    load_script_source,
)
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.script_markdown import (
    SourceEvent,
    parse_chapter_markdown,
    segment_unheaded,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _parse(raw: bytes, **options: object):
    return parse_chapter_markdown(raw, StoryPlanOptions(**options))  # type: ignore[arg-type]


def _assert_partition(parsed) -> None:
    spans = sorted(
        [*parsed.structural_spans, *(event.span for event in parsed.events)],
        key=lambda span: span.byte_start,
    )
    cursor = 0
    for span in spans:
        assert span.byte_start == cursor
        cursor = span.byte_end
    assert cursor == parsed.source_length


def _assert_event_slices(raw: bytes, parsed) -> None:
    for event in parsed.events:
        assert raw[event.span.byte_start : event.span.byte_end] == event.text.encode("utf-8")


def test_crlf_multibyte_and_no_final_newline_round_trip() -> None:
    raw = (
        "# 雨の章\r\n"
        "\r\n"
        "Aoi waits.\r\n"
        "「待った？」 she asks.\r\n"
        "**Aoi:** 「待った？」\r\n"
    ).encode()
    parsed = _parse(raw)
    _assert_partition(parsed)
    _assert_event_slices(raw, parsed)

    without_newline = b"Aoi waits.\xe3\x80\x8c\xe5\xbe\x85\xe3\x81\xa3\xe3\x81\x9f\xef\xbc\x9f\xe3\x80\x8d"
    parsed = _parse(without_newline)
    _assert_partition(parsed)
    _assert_event_slices(without_newline, parsed)
    assert parsed.events[0].span.line_start == 1
    assert parsed.events[0].span.line_end == 1


def test_explicit_dialogue_payload_is_verbatim() -> None:
    raw = "**Aoi:** 「待った？」 *she whispers*\n> Narrator: rain\n".encode()
    parsed = _parse(raw)
    first, second = parsed.events
    assert first.kind == "dialogue"
    assert first.speaker == "Aoi"
    assert first.payload == "「待った？」 *she whispers*"
    assert raw[first.payload_span.byte_start : first.payload_span.byte_end] == first.payload.encode()
    assert second.kind == "dialogue"
    assert second.speaker == "Narrator"
    assert second.payload == "rain"


def test_opaque_forms_remain_events() -> None:
    raw = (
        b"> An ordinary blockquote.\n"
        b"**Bold emphasis** without a speaker.\n"
        b"- a list item\n"
        b"Plain prose.\n"
    )
    parsed = _parse(raw)
    assert len(parsed.events) == 4
    assert all(event.kind == "opaque" for event in parsed.events)
    assert all(event.payload is None for event in parsed.events)


@pytest.mark.parametrize(
    "raw",
    [
        "**Aoi:**\n",
        "**Aoi:** \n",
        "> Aoi:\n",
        "> Aoi: \n",
    ],
)
def test_reserved_prefix_without_payload_fails(raw: str) -> None:
    with pytest.raises(ScriptMarkdownError) as caught:
        _parse(raw.encode())
    assert caught.value.finding_code == "invalid_markdown"


def test_heading_and_override_partition_in_hybrid_and_explicit() -> None:
    raw = b"one\ntwo\nthree\n## Scene: Bus stop\nfour\nfive\n"
    hybrid = parse_chapter_markdown(
        raw,
        StoryPlanOptions(boundary_lines=(2,)),
    )
    assert [(part.origin, part.event_start, part.event_end) for part in hybrid.segments] == [
        ("unheaded", 1, 1),
        ("override", 2, 3),
        ("heading", 4, 5),
    ]
    explicit = parse_chapter_markdown(raw, StoryPlanOptions(boundary_mode="explicit"))
    assert [(part.origin, part.deterministic) for part in explicit.segments] == [
        ("unheaded", True),
        ("heading", True),
    ]


def test_invalid_override_targets_fail_safely() -> None:
    raw = b"one\n## Scene: Bus\n**Aoi:** hi\n\n```\nfenced\n```\n"
    for line in (2, 3, 4, 6, 99):
        with pytest.raises(ScriptMarkdownError) as caught:
            _parse(raw, boundary_lines=(line,))
        assert caught.value.finding_code == "invalid_scene_boundary"

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        StoryPlanOptions(boundary_lines=(4, 4))
    with pytest.raises(ValidationError):
        StoryPlanOptions(boundary_lines=(7, 3))


def test_first_event_override_suppresses_segmentation() -> None:
    raw = b"one\ntwo\n"
    parsed = parse_chapter_markdown(raw, StoryPlanOptions(boundary_lines=(1,)))
    assert len(parsed.segments) == 1
    assert parsed.segments[0].origin == "override"
    assert parsed.segments[0].deterministic


def test_fence_blocks_are_single_opaque_events() -> None:
    raw = b"```python\n# not a title\n```\n```\n~~~\n```\nafter\n"
    parsed = _parse(raw)
    assert parsed.events[0].fence
    assert parsed.events[0].text.startswith("```python")
    assert "# not a title" in parsed.events[0].text
    assert parsed.events[-1].text == "after\n"
    _assert_partition(parsed)


def test_unclosed_or_mismatched_fence_fails() -> None:
    for raw in (b"```\nunclosed\n", b"```\ntext\n~~~\n"):
        with pytest.raises(ScriptMarkdownError) as caught:
            _parse(raw)
        assert caught.value.finding_code == "invalid_markdown"


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"\xef\xbb\xbfhello\n", "invalid_markdown"),
        (b"hello\x00\n", "invalid_markdown"),
        (b"a\rb\n", "invalid_markdown"),
        (b"hello \xff\n", "invalid_markdown"),
        (b"", "empty_script"),
        (b"\n\n", "empty_script"),
    ],
)
def test_encoding_and_empty_inputs(raw: bytes, code: str) -> None:
    with pytest.raises(ScriptMarkdownError) as caught:
        _parse(raw)
    assert caught.value.finding_code == code


def test_scene_and_event_limits_fail_explicitly() -> None:
    too_many_events = b"".join(f"line {index}\n".encode() for index in range(257))
    with pytest.raises(ScriptMarkdownError) as caught:
        _parse(too_many_events)
    assert caught.value.finding_code == "source_limit"

    too_many_scenes = b"".join(
        f"## Scene: scene {index}\nline {index}\n".encode() for index in range(65)
    )
    with pytest.raises(ScriptMarkdownError) as caught:
        _parse(too_many_scenes)
    assert caught.value.finding_code == "source_limit"


def test_segment_unheaded_rebases_local_ranges() -> None:
    raw = b"one\ntwo\nthree\n"
    parsed = _parse(raw)
    part = parsed.segments[0]
    produced = segment_unheaded(parsed, part, ((1, 2), (3, 3)))
    assert [(item.event_start, item.event_end) for item in produced] == [(1, 2), (3, 3)]


def test_markdown_source_loader_preserves_bytes_and_rejects_other_suffixes(
    tmp_path: Path,
) -> None:
    workspace = support.fixture_workspace(tmp_path)
    scripts = workspace.root / "scripts"
    scripts.mkdir(exist_ok=True)
    raw = b"Aoi waits.\r\n"
    (scripts / "chapter.md").write_bytes(raw)
    source = load_markdown_source(workspace, "scripts/chapter.md")
    assert source.data == raw
    assert source.sha256 == __import__("hashlib").sha256(raw).hexdigest()

    (scripts / "chapter.txt").write_bytes(b"plain\n")
    with pytest.raises(InvalidDataError):
        load_markdown_source(workspace, "scripts/chapter.txt")
    # The legacy interface still accepts both suffixes.
    assert load_script_source(workspace, "scripts/chapter.txt").spans[0].text == "plain"

    (scripts / "large.md").write_bytes(b"a" * (MAX_SCRIPT_BYTES + 1))
    with pytest.raises(InvalidDataError):
        load_markdown_source(workspace, "scripts/large.md")

    (scripts / "link.md").symlink_to(scripts / "chapter.md")
    with pytest.raises(InvalidDataError):
        load_markdown_source(workspace, "scripts/link.md")
    with pytest.raises(InvalidDataError):
        load_markdown_source(workspace, "chapter.md")
    with pytest.raises(InvalidDataError):
        load_markdown_source(workspace, "scripts/../chapter.md")


def test_shipped_fixture_parses_with_expected_shape() -> None:
    raw = (FIXTURES / "chapter-story-plan.md").read_bytes()
    parsed = parse_chapter_markdown(raw, StoryPlanOptions())
    _assert_partition(parsed)
    _assert_event_slices(raw, parsed)
    assert [event.kind for event in parsed.events].count("dialogue") == 3
    assert [part.origin for part in parsed.segments] == ["unheaded", "heading", "heading"]


def test_legacy_text_script_remains_opaque_markdown() -> None:
    raw = (FIXTURES / "chapter-script.txt").read_bytes()
    parsed = parse_chapter_markdown(raw, StoryPlanOptions())
    assert len(parsed.events) == 3
    assert all(event.kind == "opaque" for event in parsed.events)
    assert "「待った？」" in parsed.events[2].text


def test_workspace_copy_is_not_required_for_scanning(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(support.fixture_descriptor())
    source = FIXTURES / "chapter-story-plan.md"
    target = workspace.root / "scripts" / source.name
    shutil.copyfile(source, target)
    parsed = parse_chapter_markdown(target.read_bytes(), StoryPlanOptions())
    assert parsed.events[0].kind == "opaque"


def test_event_text_retains_terminator() -> None:
    parsed = _parse(b"one\r\n")
    event: SourceEvent = parsed.events[0]
    assert event.text == "one\r\n"
    assert event.span.byte_end - event.span.byte_start == 5
