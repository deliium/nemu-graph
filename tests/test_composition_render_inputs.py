"""Approved composition render inputs and fail-closed authorization."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from uuid import UUID

import pytest
import support
from PIL import Image

from nemu_graph.cli import main
from nemu_graph.domain.render_drafts import (
    PanelRenderTargetV1,
    RenderParametersV1,
    canonical_bytes,
    value_digest,
)
from nemu_graph.domain.render_recipes import (
    MANGA_COMPOSITION_RECIPE_ID,
    MANGA_STORYBOARD_V2_RECIPE_ID,
)
from nemu_graph.errors import (
    CompositionRequiredError,
    CompositionUnapprovedError,
    InvalidDataError,
)
from nemu_graph.services.composition_plans import (
    CompositionAuthoringV1,
    approval_status,
)
from nemu_graph.transport.composition_runtime import (
    CompositionProposeOptions,
    CompositionSketchOptions,
    approve_composition,
    propose_composition,
    read_composition,
    read_guide,
    sketch_composition,
)
from nemu_graph.transport.render_runtime import (
    RenderCommandService,
    RenderStartOptions,
    prepare_panel_render,
)
from nemu_graph.transport.workflow_runtime import export_structural_nemu, read_direction


def _context(tmp_path: Path):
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
    return root, ctx, exported, page, panel, target


def _authoring(panel, path: Path) -> Path:
    words = [word.strip(".,;:") for word in panel.action_focus.split() if len(word) > 4]
    label = words[0] if words else panel.action_focus
    authoring = CompositionAuthoringV1.model_validate(
        {
            "schema_version": 1,
            "origin": "fixture",
            "framing": {
                "horizon_permille": 600,
                "frame_fill_permille": 450,
                "subject_axis": "three_quarter_front",
                "orientation": "portrait",
            },
            "elements": [
                {
                    "key": "subject",
                    "label": label,
                    "type": "prop",
                    "role": "primary_subject",
                    "depth": "middle",
                    "bbox": {"x0": 280, "y0": 220, "x1": 720, "y1": 780},
                    "grounding": "direction",
                    "confidence": "confirmed",
                }
            ],
            "relations": [],
            "unknown_elements": [],
        }
    )
    path.write_text(json.dumps(authoring.model_dump(mode="json")), encoding="utf-8")
    return path


def _options(target, composition_id: str | None, *, recipe: str, denoise: int | None):
    return RenderStartOptions(
        draft_id=UUID("11111111-aaaa-4aaa-8aaa-111111111111"),
        target=target,
        recipe_id=recipe,
        model="sd15.safetensors",
        model_version="sd15-operator-1",
        seed=42,
        width=128,
        height=192,
        composition_id=composition_id,
        denoise_permille=denoise,
    )


def test_approved_composition_adds_exactly_one_guide_reference(tmp_path: Path) -> None:
    root, ctx, exported, page, panel, target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    proposal = propose_composition(
        root,
        CompositionProposeOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            width=128,
            height=192,
        ),
    )
    approve_composition(
        root,
        composition_id=proposal.composition_id,
        reviewer_id=support.REVIEWER_ID,
    )
    prepared = prepare_panel_render(
        root,
        _options(
            target,
            proposal.composition_id,
            recipe=MANGA_COMPOSITION_RECIPE_ID,
            denoise=550,
        ),
        target,
    )
    guides = [item for item in prepared.references if item.role == "composition_guide"]
    assert len(guides) == 1
    assert guides[0].sha256 == proposal.composition.guide.sha256
    assert prepared.parameters.denoise_permille == 550
    assert prepared.provenance.composition_id == proposal.composition_id
    assert prepared.provenance.composition_guide_sha256 == proposal.composition.guide.sha256
    assert prepared.provenance.composition_plan_sha256 == proposal.composition_id


def test_unapproved_composition_is_rejected(tmp_path: Path) -> None:
    root, ctx, exported, page, panel, target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    proposal = propose_composition(
        root,
        CompositionProposeOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            width=128,
            height=192,
        ),
    )
    with pytest.raises(CompositionUnapprovedError):
        prepare_panel_render(
            root,
            _options(
                target,
                proposal.composition_id,
                recipe=MANGA_COMPOSITION_RECIPE_ID,
                denoise=550,
            ),
            target,
        )


def test_composition_recipe_without_a_composition_is_rejected(tmp_path: Path) -> None:
    root, _ctx, _exported, _page, _panel, target = _context(tmp_path)
    with pytest.raises(CompositionRequiredError):
        prepare_panel_render(
            root,
            _options(
                target,
                None,
                recipe=MANGA_COMPOSITION_RECIPE_ID,
                denoise=550,
            ),
            target,
        )


def test_composition_id_with_another_recipe_is_rejected(tmp_path: Path) -> None:
    root, ctx, exported, page, panel, target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    proposal = propose_composition(
        root,
        CompositionProposeOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            width=128,
            height=192,
        ),
    )
    with pytest.raises(InvalidDataError):
        prepare_panel_render(
            root,
            _options(
                target,
                proposal.composition_id,
                recipe=MANGA_STORYBOARD_V2_RECIPE_ID,
                denoise=None,
            ),
            target,
        )


def test_no_composition_keeps_the_existing_parameters_byte_identical(
    tmp_path: Path,
) -> None:
    root, _ctx, _exported, _page, _panel, target = _context(tmp_path)
    options = _options(target, None, recipe="baseline-v1", denoise=None)
    first = prepare_panel_render(root, options, target)
    second = prepare_panel_render(root, options, target)
    assert canonical_bytes(first) == canonical_bytes(second)
    assert value_digest(first) == value_digest(second)
    assert first.provenance.composition_id is None
    assert all(item.role == "approved_design" for item in first.references)
    assert isinstance(first.parameters, RenderParametersV1)


def test_artist_sketch_creates_a_new_unapproved_plan_without_mutating_the_derived_plan(
    tmp_path: Path,
) -> None:
    root, ctx, exported, page, panel, target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    derived = propose_composition(
        root,
        CompositionProposeOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            width=128,
            height=192,
        ),
    )
    approve_composition(
        root,
        composition_id=derived.composition_id,
        reviewer_id=support.REVIEWER_ID,
    )
    derived_guide = read_guide(root, derived.composition_id)
    artist_png = support.make_png(128, 192, color=(230, 230, 230))
    guide_path = tmp_path / "artist-sketch.png"
    guide_path.write_bytes(artist_png)
    artist = sketch_composition(
        root,
        CompositionSketchOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            guide_path=guide_path,
            width=128,
            height=192,
        ),
    )
    assert artist.composition.guide.kind == "artist_sketch"
    assert artist.guide_sha256 == hashlib.sha256(artist_png).hexdigest()
    assert artist.composition_id != derived.composition_id
    assert read_guide(root, artist.composition_id) == artist_png
    artist_read = read_composition(root, artist.composition_id)
    assert artist_read.approvals == ()
    assert approval_status(artist_read.composition, artist_read.approvals) == "unapproved"

    derived_read = read_composition(root, derived.composition_id)
    assert read_guide(root, derived.composition_id) == derived_guide
    assert approval_status(derived_read.composition, derived_read.approvals) == "approved"

    with pytest.raises(CompositionUnapprovedError):
        prepare_panel_render(
            root,
            _options(
                target,
                artist.composition_id,
                recipe=MANGA_COMPOSITION_RECIPE_ID,
                denoise=550,
            ),
            target,
        )
    approve_composition(
        root,
        composition_id=artist.composition_id,
        reviewer_id=support.REVIEWER_ID,
    )
    prepared = prepare_panel_render(
        root,
        _options(
            target,
            artist.composition_id,
            recipe=MANGA_COMPOSITION_RECIPE_ID,
            denoise=550,
        ),
        target,
    )
    guides = [item for item in prepared.references if item.role == "composition_guide"]
    assert len(guides) == 1
    assert guides[0].sha256 == artist.guide_sha256


def test_artist_sketch_dimensions_and_encoding_are_verified(tmp_path: Path) -> None:
    root, ctx, exported, page, panel, _target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    wrong_size = tmp_path / "wrong-size.png"
    wrong_size.write_bytes(support.make_png(120, 192))
    with pytest.raises(InvalidDataError):
        sketch_composition(
            root,
            CompositionSketchOptions(
                direction_id=ctx["direction_id"],
                structural_manifest_id=exported.manifest_id,
                page_number=3,
                panel_id=panel.id,
                input_path=input_path,
                guide_path=wrong_size,
                width=128,
                height=192,
            ),
        )
    not_png = tmp_path / "not-png.png"
    not_png.write_bytes(b"not a png")
    with pytest.raises(InvalidDataError):
        sketch_composition(
            root,
            CompositionSketchOptions(
                direction_id=ctx["direction_id"],
                structural_manifest_id=exported.manifest_id,
                page_number=3,
                panel_id=panel.id,
                input_path=input_path,
                guide_path=not_png,
                width=128,
                height=192,
            ),
        )


def test_composition_sketch_cli_publishes_an_artist_guide(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, ctx, exported, _page, panel, _target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    guide_path = tmp_path / "artist-sketch.png"
    guide_path.write_bytes(support.make_png(128, 192, color=(210, 210, 210)))
    code = main(
        [
            "composition",
            "sketch",
            "--project-root",
            str(root),
            "--direction-id",
            ctx["direction_id"],
            "--structural-manifest-id",
            exported.manifest_id,
            "--page",
            "3",
            "--panel-id",
            str(panel.id),
            "--composition-input",
            str(input_path),
            "--guide",
            str(guide_path),
            "--width",
            "128",
            "--height",
            "192",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["guide_kind"] == "artist_sketch"
    assert payload["guide_sha256"] == hashlib.sha256(guide_path.read_bytes()).hexdigest()


def test_published_media_is_the_backend_output_not_the_uploaded_guide(tmp_path: Path) -> None:
    root, target, proposal = _approved_composition(tmp_path)
    output = support.make_png(128, 192, color=(240, 20, 30))
    backend = support.FakeRenderJobBackend(output)
    service = RenderCommandService(root, backend=backend)
    result = service.start(
        _options(
            target,
            proposal.composition_id,
            recipe=MANGA_COMPOSITION_RECIPE_ID,
            denoise=550,
        )
    )
    assert result.manifest is not None
    media = service.media(result.job.draft_id, result.manifest.media_id)
    guide = read_guide(root, proposal.composition_id)
    assert media != guide
    assert result.manifest.response_sha256 == hashlib.sha256(output).hexdigest()
    assert result.manifest.png_sha256 == hashlib.sha256(media).hexdigest()
    with Image.open(io.BytesIO(media)).convert("RGB") as image:
        assert image.getpixel((64, 96)) == (240, 20, 30)
    with Image.open(io.BytesIO(guide)).convert("RGB") as image:
        assert image.getpixel((64, 96)) != (240, 20, 30)


def _approved_composition(tmp_path: Path):
    root, ctx, exported, page, panel, target = _context(tmp_path)
    input_path = _authoring(panel, tmp_path / "composition.json")
    proposal = propose_composition(
        root,
        CompositionProposeOptions(
            direction_id=ctx["direction_id"],
            structural_manifest_id=exported.manifest_id,
            page_number=3,
            panel_id=panel.id,
            input_path=input_path,
            width=128,
            height=192,
        ),
    )
    approve_composition(
        root,
        composition_id=proposal.composition_id,
        reviewer_id=support.REVIEWER_ID,
    )
    return root, target, proposal


def test_same_composition_draft_is_idempotent(tmp_path: Path) -> None:
    root, target, proposal = _approved_composition(tmp_path)
    backend = support.FakeRenderJobBackend(support.make_png(128, 192))
    service = RenderCommandService(root, backend=backend)
    options = _options(
        target,
        proposal.composition_id,
        recipe=MANGA_COMPOSITION_RECIPE_ID,
        denoise=550,
    )
    first = service.start(options)
    assert first.job.state == "published"
    second = service.start(options)
    assert second.job.state == "published"
    assert backend.calls["preflight"] == 1
    assert backend.calls["submit"] == 1


def test_failed_composition_output_can_recover_on_resume(tmp_path: Path) -> None:
    root, target, proposal = _approved_composition(tmp_path)
    bad = support.FakeRenderJobBackend(support.make_png(120, 192))
    service = RenderCommandService(root, backend=bad)
    options = _options(
        target,
        proposal.composition_id,
        recipe=MANGA_COMPOSITION_RECIPE_ID,
        denoise=550,
    )
    with pytest.raises(InvalidDataError):
        service.start(options)
    assert service.status(options.draft_id).state == "output_ready"

    good = support.FakeRenderJobBackend(support.make_png(128, 192))
    service._backend = good  # noqa: SLF001 - explicit test recovery backend
    recovered = service.resume(options.draft_id)
    assert recovered.job.state == "published"
    assert good.calls["fetch_output"] == 1


def test_bus_fixture_represents_doors_curb_and_road_as_objects() -> None:
    path = Path(__file__).resolve().parent / "fixtures" / "composition" / "bus-panel.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    elements = {item["key"]: item for item in payload["elements"]}
    assert elements["bus"]["type"] == "vehicle"
    assert elements["bus"]["label"] == "bus"
    assert elements["left_door"]["type"] == "door"
    assert elements["right_door"]["type"] == "door"
    assert elements["curb"]["type"] == "curb"
    assert elements["asphalt"]["type"] == "road"
    assert all(item["bbox"] is not None for item in elements.values())
