"""Verified render inputs: exact panels, concepts and source lettering exclusion."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.render_drafts import (
    ConceptRenderSourceV1,
    ConceptRenderTargetV1,
    PanelRenderTargetV1,
    RenderParametersV1,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.services.render_inputs import (
    FIXED_CONCEPT_NEGATIVE,
    lettering_payloads,
)
from nemu_graph.transport.render_runtime import (
    RenderStartOptions,
    prepare_concept_render,
    prepare_panel_render,
)
from nemu_graph.transport.workflow_runtime import export_structural_nemu, read_direction


def _params(**updates: object) -> dict[str, object]:
    values: dict[str, object] = {
        "recipe_id": "baseline-v1",
        "model": "sd15.safetensors",
        "model_version": "sd15-operator-1",
        "seed": 42,
        "width": 512,
        "height": 512,
    }
    values.update(updates)
    return values


@pytest.fixture(scope="module")
def panel_context(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("render-panel")
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    root = ctx["workspace"].root
    exported = export_structural_nemu(root, direction_id=ctx["direction_id"], preset="manga")
    page = read_direction(root, direction_id=ctx["direction_id"], page=3).page
    assert page is not None
    panel = page.panels[0]
    target = PanelRenderTargetV1(
        direction_id=ctx["direction_id"],
        structural_manifest_id=exported.manifest_id,
        page_number=3,
        panel_id=panel.id,
    )
    options = RenderStartOptions(
        draft_id=UUID("11111111-aaaa-4aaa-8aaa-111111111111"),
        target=target,
        **_params(),
    )
    return {
        "root": root,
        "ctx": ctx,
        "exported": exported,
        "page": page,
        "target": target,
        "options": options,
    }


def test_panel_render_projects_one_verified_target(panel_context) -> None:
    prepared = prepare_panel_render(
        panel_context["root"], panel_context["options"], panel_context["target"]
    )
    assert prepared.target == panel_context["target"]
    assert prepared.provenance.target_kind == "panel"
    assert prepared.provenance.panel_art_frame is not None
    assert prepared.provenance.structural_manifest_id == panel_context["exported"].manifest_id
    assert prepared.provenance.layout_sha256
    assert prepared.provenance.assembler_version == 2
    assert prepared.parameters.seed == 42


def test_manga_storyboard_recipe_changes_only_the_panel_prompt_profile(
    panel_context,
) -> None:
    baseline = prepare_panel_render(
        panel_context["root"], panel_context["options"], panel_context["target"]
    )
    options = replace(panel_context["options"], recipe_id="manga-storyboard-v1")
    manga = prepare_panel_render(panel_context["root"], options, panel_context["target"])
    assert baseline.parameters.recipe_id == "baseline-v1"
    assert manga.parameters.recipe_id == "manga-storyboard-v1"
    assert "monochrome manga" not in baseline.positive
    assert "photorealistic" not in (baseline.negative or "")
    assert "monochrome manga" in manga.positive
    assert "inked lineart" in manga.positive
    assert "photorealistic" in manga.negative
    assert "full color" in manga.negative
    assert manga.target == baseline.target
    assert manga.provenance.assembler_version == baseline.provenance.assembler_version


def test_manga_v2_recipe_uses_the_structured_prompt_profile(panel_context) -> None:
    v1_options = replace(panel_context["options"], recipe_id="manga-storyboard-v1")
    v2_options = replace(panel_context["options"], recipe_id="manga-storyboard-v2")
    v1 = prepare_panel_render(panel_context["root"], v1_options, panel_context["target"])
    v2 = prepare_panel_render(panel_context["root"], v2_options, panel_context["target"])

    assert v2.parameters.recipe_id == "manga-storyboard-v2"
    assert v2.target == v1.target
    assert "monochrome manga" in v2.positive
    assert "inked lineart" in v2.positive
    assert "photorealistic" in v2.negative
    assert "vehicle" not in v2.negative
    assert len(v2.positive.split()) < len(v1.positive.split())


def test_panel_prompt_excludes_every_source_lettering_payload(panel_context) -> None:
    prepared = prepare_panel_render(
        panel_context["root"], panel_context["options"], panel_context["target"]
    )
    assert "ザアア" not in prepared.positive
    assert "待った" not in prepared.positive
    assert prepared.negative == "" or "ザアア" not in prepared.negative
    from nemu_graph.domain.render_drafts import canonical_bytes

    assert canonical_bytes(prepared.provenance)


def test_panel_target_rejects_unknown_panel(panel_context) -> None:
    target = panel_context["target"].model_copy(
        update={"panel_id": UUID("00000000-0000-4000-8000-000000000000")}
    )
    options = RenderStartOptions(
        draft_id=panel_context["options"].draft_id,
        target=target,
        **_params(),
    )
    with pytest.raises(NotFoundError):
        prepare_panel_render(panel_context["root"], options, target)


def test_panel_rejects_mismatched_structural_manifest(panel_context) -> None:
    target = panel_context["target"].model_copy(update={"structural_manifest_id": "f" * 64})
    options = RenderStartOptions(
        draft_id=panel_context["options"].draft_id,
        target=target,
        **_params(),
    )
    with pytest.raises(StorageError):
        prepare_panel_render(panel_context["root"], options, target)


def test_concept_render_uses_only_the_brief_projection(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(visual_revision_id=revision_id),
        brief_id=support.BRIEF_ID,
        brief_version=1,
        sheet="general",
    )
    options = RenderStartOptions(
        draft_id=UUID("22222222-aaaa-4aaa-8aaa-222222222222"),
        target=target,
        **_params(height=768),
    )
    prepared = prepare_concept_render(workspace.root, options, target)
    assert "雨の日の再会" in prepared.positive
    assert prepared.negative == FIXED_CONCEPT_NEGATIVE
    assert len(prepared.references) == 1
    assert prepared.references[0].entry.version >= 1
    assert prepared.provenance.visual_revision_id == revision_id


def test_concept_rejects_a_sheet_the_brief_does_not_offer(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(visual_revision_id=revision_id),
        brief_id=support.BRIEF_ID,
        brief_version=1,
        sheet="turnaround",
    )
    options = RenderStartOptions(
        draft_id=UUID("33333333-aaaa-4aaa-8aaa-333333333333"),
        target=target,
        **_params(),
    )
    with pytest.raises(InvalidDataError):
        prepare_concept_render(workspace.root, options, target)


def test_concept_rejects_a_missing_brief(tmp_path: Path) -> None:
    workspace, revision_id = support.publish_example_project(tmp_path)
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(visual_revision_id=revision_id),
        brief_id=UUID("00000000-0000-4000-8000-000000000000"),
        brief_version=1,
        sheet="general",
    )
    options = RenderStartOptions(
        draft_id=UUID("44444444-aaaa-4aaa-8aaa-444444444444"),
        target=target,
        **_params(),
    )
    with pytest.raises(NotFoundError):
        prepare_concept_render(workspace.root, options, target)


def test_parameter_bounds_reject_booleans_and_odd_dimensions() -> None:
    with pytest.raises(ValueError):
        RenderParametersV1(
            recipe_id="baseline-v1",
            model="m",
            model_version="v",
            seed=True,
            width=512,
            height=512,
        )
    with pytest.raises(ValueError):
        RenderParametersV1(
            recipe_id="baseline-v1",
            model="m",
            model_version="v",
            seed=1,
            width=513,
            height=512,
        )
    with pytest.raises(ValueError):
        RenderParametersV1(
            recipe_id="baseline-v1",
            model="m",
            model_version="v",
            seed=1,
            width=48,
            height=512,
        )


def test_concept_source_selectors_are_exclusive() -> None:
    with pytest.raises(ValueError):
        ConceptRenderSourceV1()
    with pytest.raises(ValueError):
        ConceptRenderSourceV1(
            visual_revision_id=UUID("11111111-1111-4111-8111-111111111111"),
            concept_run_id=UUID("22222222-2222-4222-8222-222222222222"),
            round=0,
            planned_brief_package_id="a" * 64,
        )


def test_lettering_payloads_are_nonblank_and_deduplicated(panel_context) -> None:
    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository

    repository = WorkflowRuntimeRepository(Workspace(panel_context["root"]).root)
    with repository.open_direction_read() as store:
        seed = store.get_seed(store.get_by_id(panel_context["ctx"]["direction_id"]).run_id, 3)
    payloads = lettering_payloads(seed)
    assert payloads
    assert len(payloads) == len(set(payloads))
    assert all(item.strip() for item in payloads)


def test_v2_panel_without_a_matching_capture_is_a_storage_error(panel_context) -> None:
    from nemu_graph.errors import StorageError
    from nemu_graph.services.render_inputs import selected_capture

    page = panel_context["page"]
    panel = page.panels[0]
    with pytest.raises(StorageError):
        selected_capture(page.model_copy(update={"continuity": ()}), panel)


def test_v1_panel_uses_the_first_covered_capture(panel_context) -> None:
    from nemu_graph.services.render_inputs import selected_capture

    page = panel_context["page"]
    v1 = page.model_copy(update={"schema_version": 1, "segments": ()})
    panel = page.panels[0].model_copy(update={"segment": None})
    assert selected_capture(v1, panel) == page.continuity[0]


def test_v1_panel_without_a_capture_has_no_continuity(panel_context) -> None:
    from nemu_graph.services.render_inputs import selected_capture

    page = panel_context["page"]
    v1 = page.model_copy(update={"schema_version": 1, "segments": (), "continuity": ()})
    panel = page.panels[0].model_copy(update={"segment": None})
    assert selected_capture(v1, panel) is None
