"""Panel-direction projection, approved pins, and opt-in render metadata."""

from __future__ import annotations

import json

import pytest
import support

from nemu_graph.domain.continuity import (
    ContinuityInputV1,
    continuity_artifact_digest,
    continuity_input_digest,
    encode_continuity_artifact,
    encode_continuity_input,
)
from nemu_graph.domain.visual_bible import VisualBibleEntry
from nemu_graph.errors import StorageError
from nemu_graph.generation.models import RenderRequest, RenderResult
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.services.continuity import (
    bind_continuity_inputs,
    enrich_snapshot_pins,
    evaluate_continuity,
    resolve_approved_pins,
)
from nemu_graph.services.generation_context import (
    MAX_PANEL_CONTEXT_BYTES,
    build_panel_continuity_context,
)


@pytest.fixture(scope="module")
def plan_context(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("continuity-context")
    return support.publish_story_plan_fixture(root)


def _template() -> dict[str, object]:
    return support.continuity_template()


def _document(ctx, template=None):
    _, _, result, _ = ctx
    raw = support.materialize_continuity_document(
        _template() if template is None else template,
        result.plan,
        result.plan_id,
    )
    return ContinuityInputV1.model_validate(raw)


def _artifact(ctx, template=None, *, enrich: bool = True):
    workspace = ctx[0]
    revision = SQLiteProjectStore.open_existing(
        workspace, FilesystemArtifactStore(workspace)
    ).load_project_revision(ctx[1])
    document = _document(ctx, template)
    bound = bind_continuity_inputs(
        ctx[2].plan,
        ctx[2].plan_id,
        revision,
        document,
        continuity_input_digest(encode_continuity_input(document)),
    )
    artifact = evaluate_continuity(bound)
    if enrich:
        artifact = enrich_snapshot_pins(artifact, revision.assets)
    return artifact, revision


def test_panel_context_is_compact_and_ordered(plan_context) -> None:
    artifact, _ = _artifact(plan_context)
    context = build_panel_continuity_context(artifact, support.PANEL_RIGHT)
    assert context is not None
    assert context.artifact_digest == continuity_artifact_digest(
        encode_continuity_artifact(artifact)
    )
    assert len(context.text.encode("utf-8")) <= MAX_PANEL_CONTEXT_BYTES
    payload = json.loads(context.text)
    records = [item["record"] for item in payload["records"]]
    assert records[0] == "location"
    assert "character" in records
    assert "environment" in records
    assert "position" in records or "facing" in records
    cast_ids = [item["id"] for item in payload["records"] if item["record"] == "character"]
    assert cast_ids == sorted(cast_ids)
    assert payload["panel_id"] == str(support.PANEL_RIGHT)
    assert build_panel_continuity_context(artifact, support.PANEL_PAGE_2) is None


def test_early_panel_excludes_later_facts_and_custody_is_not_visibility(
    plan_context,
) -> None:
    template = _template()
    # Move the early panel after the costume change and an off-panel departure.
    template["panel_bindings"][0]["event_id"] = 3
    template["facts"].append(
        {
            "kind": "transition",
            "event_id": 3,
            "event_sha256": "0" * 64,
            "ordinal": 3,
            "provenance": "source",
            "transition": {
                "operation": "set",
                "slot": {
                    "kind": "presence",
                    "character_id": "c0000000-0000-4000-8000-000000000002",
                    "presence": "absent",
                },
            },
        }
    )
    template["facts"].append(
        {
            "kind": "observation",
            "event_id": 3,
            "event_sha256": "0" * 64,
            "ordinal": 4,
            "slot": {
                "kind": "presence",
                "character_id": "c0000000-0000-4000-8000-000000000001",
                "presence": "present",
            },
        }
    )
    artifact, _ = _artifact(plan_context, template)
    context = build_panel_continuity_context(artifact, support.PANEL_RIGHT)
    assert context is not None
    payload = json.loads(context.text)
    records = payload["records"]
    assert not any(item["record"] == "prop" for item in records)
    characters = [item for item in records if item["record"] == "character"]
    ids = [item["id"] for item in characters]
    assert ids == sorted(ids)
    costume = next(item for item in characters if item["id"].endswith("0001"))["costume"]
    assert costume["id"].endswith("0002")


def test_disputed_costume_suppresses_reference_pins(plan_context) -> None:
    template = _template()
    template["panel_bindings"][1]["event_id"] = 5
    artifact, _ = _artifact(plan_context, template)
    clean = build_panel_continuity_context(artifact, support.PANEL_RIGHT)
    disputed = build_panel_continuity_context(artifact, support.PANEL_LEFT)
    assert clean is not None and disputed is not None
    assert clean.references
    assert disputed.references == ()
    assert "unresolved" in [item["record"] for item in json.loads(disputed.text)["records"]]


def test_identity_fallback_and_render_opt_in(plan_context) -> None:
    artifact, _ = _artifact(plan_context)
    context = build_panel_continuity_context(artifact, support.PANEL_RIGHT)
    assert context is not None
    assert context.references
    assert context.references[0].kind == "character"
    assert context.render_pins() == ()
    assert context.render_pins(include_references=True) == context.references

    default = RenderRequest(prompt=context.text, width=64, height=64, seed=1)
    assert default.continuity_references == ()
    opt_in = RenderRequest(
        prompt=context.text,
        width=64,
        height=64,
        seed=1,
        continuity_references=context.render_pins(include_references=True),
    )
    renderer = _RecordingRenderer()
    renderer.render(opt_in)
    assert renderer.requests[0].continuity_references == context.references
    with pytest.raises(ValueError):
        RenderRequest(
            prompt="x",
            width=1,
            height=1,
            seed=0,
            continuity_references=(object(),),  # type: ignore[arg-type]
        )


def test_text_only_without_approved_catalog(plan_context) -> None:
    artifact, _ = _artifact(plan_context, enrich=False)
    context = build_panel_continuity_context(artifact, support.PANEL_RIGHT)
    assert context is not None
    assert context.references == ()
    assert json.loads(context.text)["records"]


def test_superseded_and_wrong_version_entries_are_ignored(plan_context) -> None:
    artifact, revision = _artifact(plan_context)
    snapshot = next(item for item in artifact.snapshots if item.panel_id == support.PANEL_RIGHT)
    bible = revision.assets.visual_bible
    draft = VisualBibleEntry(
        id=bible.entries[0].id,
        version=2,
        source=bible.entries[0].source,
        subject=bible.entries[0].subject,
        status="draft",
    )
    superseded = revision.assets.model_copy(
        update={"visual_bible": bible.model_copy(update={"entries": (*bible.entries, draft)})}
    )
    assert resolve_approved_pins(snapshot, superseded) == ()

    broken = revision.assets.model_copy(update={"concepts": ()})
    with pytest.raises(StorageError):
        resolve_approved_pins(snapshot, broken)


def test_pin_cap_and_omission_counts(plan_context) -> None:
    artifact, _ = _artifact(plan_context)
    pin = next(item for item in artifact.snapshots if item.asset_pins).asset_pins[0]
    snapshots = tuple(
        item.model_copy(update={"asset_pins": (pin,) * 9}) for item in artifact.snapshots
    )
    oversized = artifact.model_copy(update={"snapshots": snapshots})
    context = build_panel_continuity_context(oversized, support.PANEL_RIGHT)
    assert context is not None
    assert len(context.references) == 8
    assert context.pins_omitted == 1


def test_japanese_records_are_truncated_as_valid_utf8(plan_context) -> None:
    template = _template()
    for index in range(40):
        template["facts"].append(
            {
                "kind": "observation",
                "event_id": 6,
                "event_sha256": "0" * 64,
                "ordinal": index + 10,
                "slot": {
                    "kind": "environment",
                    "location_id": "e0000000-0000-4000-8000-000000000002",
                    "env_key": f"街灯{index:02d}",
                    "env_value": "雨に濡れた石畳の反射が長く伸びている",
                },
            }
        )
    template["panel_bindings"].append(
        {
            "panel_id": "50000000-0000-4000-8000-000000000003",
            "event_id": 6,
        }
    )
    artifact, _ = _artifact(plan_context, template)
    context = build_panel_continuity_context(artifact, support.PANEL_PAGE_2)
    assert context is not None
    encoded = context.text.encode("utf-8")
    assert len(encoded) <= MAX_PANEL_CONTEXT_BYTES
    encoded.decode("utf-8")
    assert context.text_records_omitted > 0


class _RecordingRenderer:
    def __init__(self) -> None:
        self.requests: list[RenderRequest] = []

    def render(self, request: RenderRequest) -> RenderResult:
        self.requests.append(request)
        return RenderResult(png=b"")


def test_approved_costume_is_preferred_over_character_identity(plan_context) -> None:
    from uuid import UUID

    from nemu_graph.domain.assets import ConceptAsset
    from nemu_graph.domain.values import VersionRef
    from nemu_graph.domain.visual_bible import (
        ConceptBrief,
        DesignApproval,
        DesignVariant,
        EntrySubject,
        SubjectRef,
        VisualBibleEntry,
    )

    artifact, revision = _artifact(plan_context)
    snapshot = next(item for item in artifact.snapshots if item.panel_id == support.PANEL_RIGHT)
    bible = support.visual_bible_catalog()
    brief = ConceptBrief(
        id=UUID("90000000-0000-4000-8000-0000000000b1"),
        version=1,
        source=support.source(),
        kind="concept",
        subject=SubjectRef(
            kind="appearance",
            ref=VersionRef(id=support.APPEARANCE_ID, version=1),
        ),
        title="Uniform sheet",
        description="Navy blazer.",
    )
    variant = DesignVariant(
        id=UUID("90000000-0000-4000-8000-0000000000b2"),
        version=1,
        source=support.source(),
        brief=VersionRef(id=brief.id, version=1),
        label="Uniform variant",
        concept_assets=(VersionRef(id=UUID("a0000000-0000-4000-8000-0000000000b3"), version=1),),
    )
    approval = DesignApproval(
        id=UUID("90000000-0000-4000-8000-0000000000b4"),
        version=1,
        source=support.source(),
        variant=VersionRef(id=variant.id, version=1),
        decision="approved",
        reviewer_id=support.REVIEWER_ID,
    )
    entry = VisualBibleEntry(
        id=UUID("90000000-0000-4000-8000-0000000000b5"),
        version=1,
        source=support.source(),
        subject=EntrySubject(
            kind="appearance",
            ref=VersionRef(id=support.APPEARANCE_ID, version=1),
        ),
        status="approved",
        approval=VersionRef(id=approval.id, version=1),
    )
    concept = ConceptAsset(
        id=UUID("a0000000-0000-4000-8000-0000000000b3"),
        version=1,
        source=support.source(),
        blob=support.catalog_blob(b"uniform", blob_id=UUID("a0000000-0000-4000-8000-0000000000b3")),
        brief=VersionRef(id=brief.id, version=1),
        origin="artist",
    )
    extended = bible.model_copy(
        update={
            "briefs": (*bible.briefs, brief),
            "variants": (*bible.variants, variant),
            "approvals": (*bible.approvals, approval),
            "entries": (*bible.entries, entry),
        }
    )
    assets = revision.assets.model_copy(
        update={
            "visual_bible": extended,
            "concepts": (*revision.assets.concepts, concept),
        }
    )
    pins = resolve_approved_pins(snapshot, assets)
    costume_pins = [item for item in pins if item.entry.id == entry.id]
    assert costume_pins
    assert costume_pins[0].kind == "character"
    assert costume_pins[0].subject_id == UUID("c0000000-0000-4000-8000-000000000001")
