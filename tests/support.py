"""Shared builders for v2 domain and persistence tests."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from uuid import UUID

from nemu_graph.domain.assets import (
    AssetManifest,
    CatalogBlobRef,
    ConceptAsset,
    GenerationProvenance,
    PageArtifact,
    ReferenceAsset,
    RenderArtifact,
    VisualPrompt,
)
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import (
    SFX,
    CameraDirection,
    Canvas,
    Chapter,
    Dialogue,
    LayoutGeometry,
    Page,
    Panel,
    Project,
    ReadingOrder,
    Scene,
    SpatialState,
)
from nemu_graph.domain.project_codec import decode_project
from nemu_graph.domain.revision_bundle import Revision
from nemu_graph.domain.revisions import ArtifactRef, ProjectDescriptor
from nemu_graph.domain.values import SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    Character,
    ConceptBrief,
    DesignApproval,
    DesignVariant,
    EntrySubject,
    Location,
    SourceRecord,
    SubjectRef,
    VisualBible,
    VisualBibleEntry,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.visual_sources import load_visual_source
from nemu_graph.repositories.workspace import Workspace

PROJECT_ID = UUID("11111111-1111-4111-8111-111111111111")
CHAPTER_ID = UUID("10000000-0000-4000-8000-000000000001")
SCENE_ID = UUID("20000000-0000-4000-8000-000000000001")
BEAT_ID = UUID("30000000-0000-4000-8000-000000000001")
PAGE_1 = UUID("40000000-0000-4000-8000-000000000001")
PAGE_2 = UUID("40000000-0000-4000-8000-000000000002")
PANEL_LEFT = UUID("50000000-0000-4000-8000-000000000001")
PANEL_RIGHT = UUID("50000000-0000-4000-8000-000000000002")
PANEL_PAGE_2 = UUID("50000000-0000-4000-8000-000000000003")
DIALOGUE_ID = UUID("60000000-0000-4000-8000-000000000001")
DIALOGUE_2 = UUID("60000000-0000-4000-8000-000000000002")
DIALOGUE_3 = UUID("60000000-0000-4000-8000-000000000003")
SFX_ID = UUID("70000000-0000-4000-8000-000000000001")
CHARACTER_ID = UUID("80000000-0000-4000-8000-000000000001")
APPEARANCE_ID = UUID("80000000-0000-4000-8000-000000000002")
LOCATION_ID = UUID("80000000-0000-4000-8000-000000000003")
BRIEF_ID = UUID("90000000-0000-4000-8000-000000000001")
VARIANT_ID = UUID("90000000-0000-4000-8000-000000000002")
APPROVAL_ID = UUID("90000000-0000-4000-8000-000000000003")
ENTRY_ID = UUID("90000000-0000-4000-8000-000000000004")
REFERENCE_ID = UUID("a0000000-0000-4000-8000-000000000001")
CONCEPT_ID = UUID("a0000000-0000-4000-8000-000000000002")
RENDER_ID = UUID("a0000000-0000-4000-8000-000000000003")
PAGE_ARTIFACT_ID = UUID("a0000000-0000-4000-8000-000000000004")
REVISION_ID = UUID("b0000000-0000-4000-8000-000000000001")
REVISION_2 = UUID("b0000000-0000-4000-8000-000000000002")
REVIEWER_ID = UUID("c0000000-0000-4000-8000-000000000001")


def source() -> SourceProvenance:
    return SourceProvenance(kind="authored")


def legacy_source(digest: str, anchor: str = "/") -> SourceProvenance:
    return SourceProvenance(kind="legacy_v1", source_sha256=digest, anchor=anchor)


def dialogue(
    dialogue_id: UUID = DIALOGUE_ID,
    text: str = "「待った？」",
    kind: str = "speech",
    speaker_id: UUID | None = CHARACTER_ID,
) -> Dialogue:
    return Dialogue(
        id=dialogue_id,
        source=source(),
        text=text,
        kind=kind,  # type: ignore[arg-type]
        speaker_id=speaker_id,
    )


def sfx(sfx_id: UUID = SFX_ID, text: str = "ザアア") -> SFX:
    return SFX(id=sfx_id, source=source(), text=text, meaning="rain")


def panel(
    panel_id: UUID = PANEL_LEFT,
    *,
    intent: str = "雨のバス停で二人が向かい合う。",
    beat_id: UUID | None = BEAT_ID,
    geometry: LayoutGeometry | None = None,
    dialogue_lines: tuple[Dialogue, ...] = (),
    sfx_lines: tuple[SFX, ...] = (),
) -> Panel:
    return Panel(
        id=panel_id,
        source=source(),
        intent=intent,
        beat_id=beat_id,
        camera=CameraDirection(framing="medium", angle="eye level"),
        geometry=geometry,
        dialogue=dialogue_lines,
        sfx=sfx_lines,
    )


def page(
    *panels: Panel,
    page_id: UUID = PAGE_1,
    order: tuple[UUID, ...] | None = None,
    canvas: Canvas | None = None,
) -> Page:
    panel_ids = tuple(item.id for item in panels)
    return Page(
        id=page_id,
        source=source(),
        panels=panels,
        reading_order=ReadingOrder(
            direction="rtl",
            panel_ids=panel_ids if order is None else order,
        ),
        canvas=canvas,
    )


def scene(*, location_id: UUID | None = LOCATION_ID) -> Scene:
    from nemu_graph.domain.project import NarrativeBeat

    beat = NarrativeBeat(
        id=BEAT_ID,
        source=source(),
        intent="二人は雨の中で再会する。",
        spatial_state=SpatialState(
            location_id=location_id,
            placements=(),
        ),
    )
    return Scene(
        id=SCENE_ID,
        source=source(),
        intent="雨のバス停",
        beats=(beat,),
        location_id=location_id,
    )


def chapter(*pages: Page, scenes: tuple[Scene, ...] = ()) -> Chapter:
    return Chapter(
        id=CHAPTER_ID,
        source=source(),
        title="雨の日の約束",
        scenes=scenes,
        pages=pages,
    )


def project(*chapters: Chapter, title: str = "NemuGraph Example Project") -> Project:
    return Project(
        schema_version=2,
        id=PROJECT_ID,
        source=source(),
        title=title,
        chapters=chapters,
    )


def two_page_project() -> Project:
    left = panel(
        PANEL_LEFT,
        dialogue_lines=(dialogue(),),
        sfx_lines=(sfx(),),
        geometry=LayoutGeometry(x_px=0, y_px=0, width_px=400, height_px=300, z_index=1),
    )
    right = panel(
        PANEL_RIGHT,
        intent="右側のコマ。",
        dialogue_lines=(dialogue(DIALOGUE_2, "「ううん、今来たところ」"),),
        geometry=LayoutGeometry(x_px=400, y_px=0, width_px=400, height_px=300, z_index=0),
    )
    page_one = page(
        left,
        right,
        order=(PANEL_RIGHT, PANEL_LEFT),
        canvas=Canvas(width_px=800, height_px=1200),
    )
    second = panel(
        PANEL_PAGE_2,
        intent="ページ2のコマ。",
        dialogue_lines=(dialogue(DIALOGUE_3, "「また明日」"),),
    )
    page_two = page(second, page_id=PAGE_2)
    return project(chapter(page_one, page_two, scenes=(scene(),)))


def descriptor() -> ProjectDescriptor:
    return ProjectDescriptor(
        schema_version=1,
        project_id=PROJECT_ID,
        title="NemuGraph Example Project",
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def catalog_blob(
    data: bytes = b"blob",
    *,
    blob_id: UUID = REFERENCE_ID,
    suffix: str = ".png",
) -> CatalogBlobRef:
    return CatalogBlobRef(
        blob_id=blob_id,
        path=f".nemu/assets/{blob_id}{suffix}",
        sha256=sha256(data),
    )


def artifact(
    kind: str = "render",
    *,
    data: bytes = b"artifact",
    artifact_id: UUID = RENDER_ID,
) -> ArtifactRef:
    directories = {"render": "renders", "layered": "pages/layered", "export": "pages/exported"}
    suffixes = {"render": ".png", "layered": ".ora", "export": ".png"}
    path = f"{directories[kind]}/{artifact_id}{suffixes[kind]}"
    return ArtifactRef(
        artifact_id=artifact_id,
        kind=kind,  # type: ignore[arg-type]
        path=path,
        sha256=sha256(data),
    )


def generation() -> GenerationProvenance:
    return GenerationProvenance(
        prompt=VisualPrompt(positive="rainy bus stop, two people"),
        renderer="fake-renderer",
        renderer_version="1",
        width_px=1024,
        height_px=1536,
    )


def visual_bible_catalog() -> VisualBible:
    character = Character(
        id=CHARACTER_ID,
        version=1,
        source=source(),
        name="Aoi",
        description="Rain-soaked student.",
    )
    appearance = AppearanceVariant(
        id=APPEARANCE_ID,
        version=1,
        source=source(),
        character=VersionRef(id=CHARACTER_ID, version=1),
        label="School uniform",
        description="Navy blazer, wet hair.",
    )
    location = Location(
        id=LOCATION_ID,
        version=1,
        source=source(),
        name="Bus stop",
        description="A quiet stop in the rain.",
    )
    brief = ConceptBrief(
        id=BRIEF_ID,
        version=1,
        source=source(),
        kind="concept",
        subject=SubjectRef(kind="character", ref=VersionRef(id=CHARACTER_ID, version=1)),
        title="Rain reunion",
        description="Cold light, wet asphalt.",
        constraints=("no gore",),
    )
    variant = DesignVariant(
        id=VARIANT_ID,
        version=1,
        source=source(),
        brief=VersionRef(id=BRIEF_ID, version=1),
        label="Variant A",
        concept_assets=(VersionRef(id=CONCEPT_ID, version=1),),
    )
    approval = DesignApproval(
        id=APPROVAL_ID,
        version=1,
        source=source(),
        variant=VersionRef(id=VARIANT_ID, version=1),
        decision="approved",
        reviewer_id=REVIEWER_ID,
    )
    entry = VisualBibleEntry(
        id=ENTRY_ID,
        version=1,
        source=source(),
        subject=EntrySubject(kind="character", ref=VersionRef(id=CHARACTER_ID, version=1)),
        status="approved",
        approval=VersionRef(id=APPROVAL_ID, version=1),
    )
    return VisualBible(
        characters=(character,),
        appearances=(appearance,),
        locations=(location,),
        briefs=(brief,),
        variants=(variant,),
        approvals=(approval,),
        entries=(entry,),
    )


def reference_asset() -> ReferenceAsset:
    return ReferenceAsset(
        id=REFERENCE_ID,
        version=1,
        source=source(),
        blob=catalog_blob(b"reference", blob_id=REFERENCE_ID),
        label="Reference",
    )


def concept_asset() -> ConceptAsset:
    return ConceptAsset(
        id=CONCEPT_ID,
        version=1,
        source=source(),
        blob=catalog_blob(b"concept", blob_id=CONCEPT_ID),
        brief=VersionRef(id=BRIEF_ID, version=1),
        origin="generated",
        generation=generation(),
    )


def render_artifact(panel_id: UUID = PANEL_LEFT) -> RenderArtifact:
    return RenderArtifact(
        id=RENDER_ID,
        version=1,
        source=source(),
        panel_id=panel_id,
        artifact=artifact("render", data=b"render", artifact_id=RENDER_ID),
        generation=generation(),
    )


def page_artifact(page_id: UUID = PAGE_1) -> PageArtifact:
    return PageArtifact(
        id=PAGE_ARTIFACT_ID,
        version=1,
        source=source(),
        page_id=page_id,
        artifact=artifact("layered", data=b"ora", artifact_id=PAGE_ARTIFACT_ID),
        input_renders=(VersionRef(id=RENDER_ID, version=1),),
        composer="fake-composer",
        composer_version="1",
    )


def asset_manifest(
    project: Project,
    *,
    revision_id: UUID = REVISION_ID,
    sources: tuple[SourceRecord, ...] = (),
    references: tuple[ReferenceAsset, ...] | None = None,
    concepts: tuple[ConceptAsset, ...] | None = None,
    renders: tuple[RenderArtifact, ...] | None = None,
    pages: tuple[PageArtifact, ...] | None = None,
    visual_bible: VisualBible | None = None,
) -> AssetManifest:
    return AssetManifest(
        schema_version=1,
        project_id=project.id,
        revision_id=revision_id,
        sources=sources,
        references=(reference_asset(),) if references is None else references,
        concepts=(concept_asset(),) if concepts is None else concepts,
        renders=(render_artifact(),) if renders is None else renders,
        pages=(page_artifact(),) if pages is None else pages,
        visual_bible=visual_bible_catalog() if visual_bible is None else visual_bible,
    )


FIXTURES_V2 = Path(__file__).resolve().parent / "fixtures" / "example-project-v2"
FIXTURES_V1 = Path(__file__).resolve().parent / "fixtures" / "example-project"


def fixture_descriptor() -> ProjectDescriptor:
    return ProjectDescriptor.model_validate_json((FIXTURES_V2 / "project.json").read_text())


def fixture_workspace(tmp_path: Path) -> Workspace:
    workspace = Workspace(tmp_path / "project")
    workspace.initialize(fixture_descriptor())
    for source in (FIXTURES_V2 / "visual-bible").glob("*.md"):
        shutil.copyfile(source, workspace.root / "visual-bible" / source.name)
    return workspace


def fixture_storyboard_bytes() -> bytes:
    return (FIXTURES_V2 / "storyboard.json").read_bytes()


def bind_fixture_assets(
    workspace: Workspace,
    artifacts: FilesystemArtifactStore,
    *,
    revision_id: UUID = REVISION_ID,
) -> AssetManifest:
    template = json.loads((FIXTURES_V2 / "assets.json").read_text(encoding="utf-8"))
    reference_blob = artifacts.put_catalog_blob(b"reference-sentinel", ".png")
    concept_blob = artifacts.put_catalog_blob(b"concept-sentinel", ".png")
    render_ref = artifacts.put("render", ".png", b"render-sentinel")
    ora_one = artifacts.put("layered", ".ora", b"ora-one-sentinel")
    ora_two = artifacts.put("layered", ".ora", b"ora-two-sentinel")

    character = load_visual_source(workspace, "visual-bible/character.md")
    location = load_visual_source(workspace, "visual-bible/location.md")
    style = load_visual_source(workspace, "visual-bible/style.md")

    template["revision_id"] = str(revision_id)
    template["sources"] = [
        character.source_record.model_dump(mode="json"),
        location.source_record.model_dump(mode="json"),
        style.source_record.model_dump(mode="json"),
    ]
    template["references"][0]["blob"] = reference_blob.model_dump(mode="json")
    template["concepts"][0]["blob"] = concept_blob.model_dump(mode="json")
    template["renders"][0]["artifact"] = render_ref.model_dump(mode="json")
    template["pages"][0]["artifact"] = ora_one.model_dump(mode="json")
    template["pages"][1]["artifact"] = ora_two.model_dump(mode="json")
    template["visual_bible"]["characters"][0] = character.record.model_dump(mode="json")
    template["visual_bible"]["locations"][0] = location.record.model_dump(mode="json")
    template["visual_bible"]["briefs"][1] = style.record.model_dump(mode="json")
    return AssetManifest.model_validate(template)


def bind_fixture_editor(*, revision_id: UUID = REVISION_ID) -> EditorMap:
    template = json.loads((FIXTURES_V2 / "editor-map.json").read_text(encoding="utf-8"))
    template["revision_id"] = str(revision_id)
    return EditorMap.model_validate(template)


def write_krita_sentinel(workspace: Workspace, data: bytes = b"artist-owned") -> Path:
    path = workspace.root / "krita" / "page-001.kra"
    path.write_bytes(data)
    return path


def publish_fixture_revision(
    store: SQLiteProjectStore,
    artifacts: FilesystemArtifactStore,
    project: Project,
    assets: AssetManifest,
    editor: EditorMap,
    revision_id: UUID,
    expected_head: UUID | None,
    *,
    origin: str = "artist",
) -> Revision:
    return store.project_revision_transaction(expected_head, artifacts).commit(
        revision_id,
        project,
        assets,
        editor,
        origin=origin,  # type: ignore[arg-type]
    )


def publish_example_project(tmp_path: Path) -> tuple[Workspace, UUID]:
    """Materialize, bind, and publish the checked-in two-page v2 fixture."""

    workspace = fixture_workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(fixture_storyboard_bytes(), fixture_descriptor())
    assets = bind_fixture_assets(workspace, artifacts)
    editor = bind_fixture_editor()
    write_krita_sentinel(workspace)
    publish_fixture_revision(
        store,
        artifacts,
        project,
        assets,
        editor,
        REVISION_ID,
        None,
    )
    return workspace, REVISION_ID


def publish_example_project_with_svg(tmp_path: Path) -> tuple[Workspace, UUID]:
    """Publish the v2 fixture with one layered page artifact as an SVG."""

    from nemu_graph.domain.assets import AssetManifest

    workspace = fixture_workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(fixture_storyboard_bytes(), fixture_descriptor())
    assets = bind_fixture_assets(workspace, artifacts)
    payload = assets.model_dump(mode="json")
    svg = artifacts.put("layered", ".svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    payload["pages"].append(
        {
            "id": "a0000000-0000-4000-8000-000000000099",
            "version": 1,
            "source": {"kind": "authored"},
            "page_id": payload["pages"][0]["page_id"],
            "artifact": svg.model_dump(mode="json"),
            "input_renders": [],
            "composer": "fixture-composer",
            "composer_version": "1",
        }
    )
    assets = AssetManifest.model_validate(payload)
    editor = bind_fixture_editor()
    write_krita_sentinel(workspace)
    publish_fixture_revision(
        store,
        artifacts,
        project,
        assets,
        editor,
        REVISION_ID,
        None,
    )
    return workspace, REVISION_ID


def publish_example_project_without_approvals(tmp_path: Path) -> tuple[Workspace, UUID]:
    """Publish the v2 fixture with its catalog facts but no approval evidence."""

    from nemu_graph.domain.assets import AssetManifest

    workspace = fixture_workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(fixture_storyboard_bytes(), fixture_descriptor())
    assets = bind_fixture_assets(workspace, artifacts)
    payload = assets.model_dump(mode="json")
    visual_bible = payload["visual_bible"]
    visual_bible["approvals"] = []
    for entry in visual_bible["entries"]:
        entry["status"] = "draft"
        entry["approval"] = None
    assets = AssetManifest.model_validate(payload)
    editor = bind_fixture_editor()
    write_krita_sentinel(workspace)
    publish_fixture_revision(
        store,
        artifacts,
        project,
        assets,
        editor,
        REVISION_ID,
        None,
    )
    return workspace, REVISION_ID


def publish_example_project_with_mixed_approvals(tmp_path: Path) -> tuple[Workspace, UUID]:
    """Publish the v2 fixture with one approved and one draft visual-bible entry."""

    from nemu_graph.domain.assets import AssetManifest

    workspace = fixture_workspace(tmp_path)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    project = decode_project(fixture_storyboard_bytes(), fixture_descriptor())
    assets = bind_fixture_assets(workspace, artifacts)
    payload = assets.model_dump(mode="json")
    visual_bible = payload["visual_bible"]
    location = visual_bible["locations"][0]
    visual_bible["entries"].append(
        {
            "id": "90000000-0000-4000-8000-000000000006",
            "version": 1,
            "source": {"kind": "authored"},
            "subject": {
                "kind": "location",
                "ref": {"id": location["id"], "version": location["version"]},
            },
            "status": "draft",
            "approval": None,
        }
    )
    assets = AssetManifest.model_validate(payload)
    editor = bind_fixture_editor()
    write_krita_sentinel(workspace)
    publish_fixture_revision(
        store,
        artifacts,
        project,
        assets,
        editor,
        REVISION_ID,
        None,
    )
    return workspace, REVISION_ID


def structured_reply_factory(request, execution):
    """Deterministically derive a valid stage reply from the rendered input.

    The double never reads the network, follows no provider template, and only
    uses span/candidate identifiers that appear in the supplied context.
    """

    import json as _json

    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    del execution
    message = request.messages[-1].content
    start = message.index("<stage_input>") + len("<stage_input>")
    end = message.index("</stage_input>")
    context = _json.loads(message[start:end].strip())

    if "Stage: script_parse" in message:
        spans = context["spans"]
        scenes = []
        for span in spans:
            scenes.append(
                {
                    "intent": str(span["text"])[:80],
                    "source_span_ids": [span["span_id"]],
                    "beat_candidates": [
                        {
                            "intent": str(span["text"])[:80],
                            "source_span_ids": [span["span_id"]],
                        }
                    ],
                }
            )
        body = {"schema_version": 1, "scenes": scenes}
    elif "Stage: narrative_plan" in message:
        candidates = context["candidates"]
        beats = [
            {
                "candidate_key": candidate["candidate_key"],
                "objective": str(candidate["intent"])[:80],
                "character_ids": [item["id"] for item in context["characters"]],
                "location_id": (
                    None if not context["locations"] else context["locations"][0]["id"]
                ),
                "state_before": [],
                "state_after": [],
            }
            for candidate in candidates
        ]
        body = {"schema_version": 1, "beats": beats}
    else:
        body = {"schema_version": 1, "issues": []}

    return StructuredLLMResult(
        text=_json.dumps(body, ensure_ascii=False, separators=(",", ":")),
        finish_reason="stop",
        usage=TokenUsage(input_tokens=120, output_tokens=30, total_tokens=150),
        latency_ms=5,
    )


def _child_request(
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    mode: str,
    develop_concept: str,
    require_concept_approval: str,
    retry_budget: str,
):
    from nemu_graph.services.workflow_runs import StartWorkflow

    return StartWorkflow(
        run_id=UUID(run_id),
        project_id=UUID(project_id),
        chapter_id=UUID(chapter_id),
        revision_id=UUID(revision_id),
        mode=mode,  # type: ignore[arg-type]
        develop_concept=develop_concept == "1",
        require_concept_approval=require_concept_approval == "1",
        retry_budget=int(retry_budget),
    )


def _child_config(run_id: UUID) -> dict[str, object]:
    return {
        "configurable": {"thread_id": str(run_id), "checkpoint_ns": ""},
        "recursion_limit": 64,
    }


def _child_graph(root: Path, request, effect_store, producers):
    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore
    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
    from nemu_graph.repositories.workspace import Workspace
    from nemu_graph.workflows.chapter_workflow import build_chapter_graph
    from nemu_graph.workflows.workflow_nodes import StageDeps

    workspace = Workspace(root)
    repository = WorkflowRuntimeRepository(workspace.root)
    session_cm = repository.open(initialize=True)
    session = session_cm.__enter__()
    session.run_store.register(request)
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    deps = StageDeps(
        request=request,
        reader=reader,
        effects=effect_store(session.effect_store),
        producers=producers,
    )
    graph = build_chapter_graph(deps, session.checkpointer)
    return session_cm, session, graph


def _counting_producers(counter: Path, stages: tuple[str, ...]):
    from nemu_graph.workflows.workflow_nodes import default_stub_producers

    producers = default_stub_producers()
    for stage in stages:
        original = producers[stage]  # type: ignore[index]

        def counted(context, inputs, _original=original):
            with counter.open("a", encoding="utf-8") as handle:
                handle.write(f"produce:{context.stage}\n")
            return _original(context, inputs)

        producers[stage] = counted  # type: ignore[index]
    return producers


def restart_kill_after_render_commit(
    root: str,
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    counter: str,
) -> None:
    import os

    from nemu_graph.workflows.workflow_state import initialize_state

    counter_path = Path(counter)
    request = _child_request(run_id, project_id, chapter_id, revision_id, "comfyui", "0", "0", "1")

    class Effects:
        def __init__(self, real) -> None:
            self._real = real

        def get_by_key(self, key):
            return self._real.get_by_key(key)

        def get_by_artifact(self, run, revision, artifact):
            return self._real.get_by_artifact(run, revision, artifact)

        def has_receipts(self, run):
            return self._real.has_receipts(run)

        def put(self, receipt):
            stored = self._real.put(receipt)
            if receipt.stage == "render":
                with counter_path.open("a", encoding="utf-8") as handle:
                    handle.write("commit:render\n")
                os._exit(73)
            return stored

    cm, session, graph = _child_graph(
        Path(root),
        request,
        Effects,
        _counting_producers(counter_path, ("render",)),
    )
    try:
        graph.invoke(
            initialize_state(request),
            _child_config(request.run_id),
            durability="sync",
        )
    finally:
        session_cm_exit = getattr(cm, "__exit__", None)
        if session_cm_exit is not None:
            session_cm_exit(None, None, None)


def restart_kill_before_render_commit(
    root: str,
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    counter: str,
) -> None:
    import os
    import sqlite3

    from nemu_graph.workflows.workflow_state import initialize_state

    counter_path = Path(counter)
    request = _child_request(run_id, project_id, chapter_id, revision_id, "comfyui", "0", "0", "1")
    killing = [False]
    real_connect = sqlite3.connect

    class KillingConnection(sqlite3.Connection):
        def commit(self) -> None:
            if killing[0]:
                os._exit(74)
            super().commit()

    def connect(*args: object, **kwargs: object) -> object:
        kwargs["factory"] = KillingConnection
        return real_connect(*args, **kwargs)

    sqlite3.connect = connect  # type: ignore[assignment]

    class Effects:
        def __init__(self, real) -> None:
            self._real = real

        def get_by_key(self, key):
            return self._real.get_by_key(key)

        def get_by_artifact(self, run, revision, artifact):
            return self._real.get_by_artifact(run, revision, artifact)

        def has_receipts(self, run):
            return self._real.has_receipts(run)

        def put(self, receipt):
            if receipt.stage == "render":
                killing[0] = True
                try:
                    return self._real.put(receipt)
                finally:
                    killing[0] = False
            return self._real.put(receipt)

    cm, session, graph = _child_graph(
        Path(root),
        request,
        Effects,
        _counting_producers(counter_path, ("render",)),
    )
    try:
        graph.invoke(
            initialize_state(request),
            _child_config(request.run_id),
            durability="sync",
        )
    finally:
        session_cm_exit = getattr(cm, "__exit__", None)
        if session_cm_exit is not None:
            session_cm_exit(None, None, None)


def restart_kill_after_approval_decision(
    root: str,
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    counter: str,
) -> None:
    import os

    from nemu_graph.workflows import workflow_nodes

    counter_path = Path(counter)
    request = _child_request(run_id, project_id, chapter_id, revision_id, "comfyui", "1", "1", "1")
    real_interrupt = workflow_nodes.interrupt

    def killing_interrupt(value):
        decision = real_interrupt(value)
        if isinstance(decision, dict) and "decision" in decision:
            os._exit(75)
        return decision

    workflow_nodes.interrupt = killing_interrupt
    cm, session, graph = _child_graph(
        Path(root),
        request,
        lambda real: real,
        _counting_producers(counter_path, ("concept",)),
    )
    try:
        config = _child_config(request.run_id)
        snapshot = graph.get_state(config)
        interrupts = tuple(snapshot.interrupts)
        if not interrupts:
            raise SystemExit(76)
        from langgraph.types import Command

        graph.invoke(
            Command(resume={str(interrupts[0].id): {"decision": "approve"}}),
            config,
            durability="sync",
        )
    finally:
        session_cm_exit = getattr(cm, "__exit__", None)
        if session_cm_exit is not None:
            session_cm_exit(None, None, None)


def mvp_review_kill_after_requirement(root: str, run_id: str, requirement_id: str) -> None:
    """Commit a review render requirement, then die before the outer receipt."""

    import os

    from review_support import open_service

    from nemu_graph.repositories.revision_reviews import RevisionReviewRepository

    real = RevisionReviewRepository.record_requirement

    def killing(self, *args: object, **kwargs: object):
        result = real(self, *args, **kwargs)  # type: ignore[arg-type]
        os._exit(90)
        return result

    RevisionReviewRepository.record_requirement = killing  # type: ignore[method-assign]
    service, _repository = open_service(
        Workspace(Path(root)),
        render_policy="deferred",
        allow_fixture_render=True,
    )
    service.complete_render(UUID(run_id), UUID(requirement_id))


def mvp_review_kill_after_accept(
    root: str,
    run_id: str,
    interrupt_id: str,
    decision_path: str,
) -> None:
    """Commit the accepted review pointer, then die before the graph receipt."""

    import os

    from review_support import open_service

    from nemu_graph.domain.incremental_review import RevisionDecisionV1
    from nemu_graph.repositories.revision_reviews import RevisionReviewRepository

    real = RevisionReviewRepository.accept

    def killing(self, *args: object, **kwargs: object):
        result = real(self, *args, **kwargs)  # type: ignore[arg-type]
        os._exit(91)
        return result

    RevisionReviewRepository.accept = killing  # type: ignore[method-assign]
    decision = RevisionDecisionV1.model_validate_json(
        Path(decision_path).read_text(encoding="utf-8")
    )
    service, _repository = open_service(
        Workspace(Path(root)),
        render_policy="deferred",
        allow_fixture_render=True,
    )
    service.decide(UUID(run_id), interrupt_id, decision)


def restart_continue_with_counter(
    root: str,
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    counter: str,
) -> None:
    from nemu_graph.workflows.workflow_state import initialize_state

    counter_path = Path(counter)
    request = _child_request(run_id, project_id, chapter_id, revision_id, "comfyui", "0", "0", "1")
    cm, session, graph = _child_graph(
        Path(root),
        request,
        lambda real: real,
        _counting_producers(counter_path, ("render",)),
    )
    try:
        config = _child_config(request.run_id)
        snapshot = graph.get_state(config)
        values = dict(snapshot.values or {})
        graph.invoke(
            None if values else initialize_state(request),
            config,
            durability="sync",
        )
    finally:
        session_cm_exit = getattr(cm, "__exit__", None)
        if session_cm_exit is not None:
            session_cm_exit(None, None, None)


def _structured_policy():
    from nemu_graph.services.generation_gateway import GenerationPolicy

    return GenerationPolicy(
        backend="fixture",
        model="fixture-model",
        input_token_ceiling=4096,
        output_token_ceiling=256,
        stage_timeout_seconds=30.0,
        request_limit_per_minute=100,
        token_limit_per_minute=1_000_000,
        repair_credits=1,
        throttle_credits=1,
    )


def _structured_binding(request, source_digest):
    from nemu_graph.services.workflow_effects import GenerationBinding

    policy = _structured_policy()
    return GenerationBinding(
        run_id=request.run_id,
        generation_mode="structured",
        source_kind="revision",
        source_sha256=source_digest,
        policy_fingerprint=policy.fingerprint(),
        policy_json=policy.to_json(),
    )


def restart_structured_kill_after_result(
    root: str,
    run_id: str,
    project_id: str,
    chapter_id: str,
    revision_id: str,
    counter: str,
) -> None:
    """Dispatch one structured stage, commit its result, then die pre-receipt."""

    import os

    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.stages import spec_for
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore
    from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
    from nemu_graph.repositories.workspace import Workspace
    from nemu_graph.services.generation_context import build_script_parse_input
    from nemu_graph.services.generation_gateway import (
        GenerationContext,
        StructuredGenerationGateway,
    )
    from nemu_graph.services.workflow_runs import StartWorkflow
    from nemu_graph.workflows.chapter_workflow import build_chapter_graph
    from nemu_graph.workflows.workflow_nodes import (
        StageContext,
        StageDeps,
        default_stub_producers,
    )
    from nemu_graph.workflows.workflow_state import initialize_state

    request = StartWorkflow(
        run_id=UUID(run_id),
        project_id=UUID(project_id),
        chapter_id=UUID(chapter_id),
        revision_id=UUID(revision_id),
        generation_mode="structured",
    )
    counter_path = Path(counter)
    workspace = Workspace(root)
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    revision = reader.load_project_revision(request.revision_id)
    repository = WorkflowRuntimeRepository(workspace.root)
    session_cm = repository.open(initialize=True, migrate=True)
    session = session_cm.__enter__()
    session.run_store.register(request)
    binding = _structured_binding(request, revision.manifest.storyboard_sha256)
    session.generation_store.bind(binding)
    policy = _structured_policy()
    provider = FixtureLLMProvider(factory=structured_reply_factory)
    gateway = StructuredGenerationGateway(session.generation_store, provider, policy)

    def crashing(context: StageContext, inputs: tuple[dict[str, object], ...]):
        del inputs
        stage_input = build_script_parse_input(
            revision, context.chapter_id, None, input_ceiling=policy.input_token_ceiling
        )
        generation = GenerationContext(
            request=request,
            stage="script_parse",
            spec=spec_for("script_parse"),
            effect_key=context.effect_key,
            storyboard_sha256=context.storyboard_sha256,
            upstream=(),
            binding=binding,
            policy=policy,
            stage_input=stage_input,
        )
        gateway.generate(generation, ExecutionControl())
        with counter_path.open("a", encoding="utf-8") as handle:
            handle.write("generate:script_parse\n")
        os._exit(80)

    producers = dict(default_stub_producers())
    producers["script_parse"] = crashing
    deps = StageDeps(
        request=request,
        reader=reader,
        effects=session.effect_store,
        producers=producers,
    )
    graph = build_chapter_graph(deps, session.checkpointer)
    try:
        graph.invoke(
            initialize_state(request),
            _child_config(request.run_id),
            durability="sync",
        )
    finally:
        session_cm_exit = getattr(session_cm, "__exit__", None)
        if session_cm_exit is not None:
            session_cm_exit(None, None, None)


def restart_structured_continue(
    root: str,
    run_id: str,
    counter: str,
) -> None:
    """Resume through the normal service with a stage-recording fixture provider."""

    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.services.workflow_runs import ContinueRun
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    counter_path = Path(counter)

    def factory(request, execution):
        text = request.messages[-1].content if request.messages else ""
        stage = "unknown"
        for candidate in ("script_parse", "narrative_plan", "continuity"):
            if f"Stage: {candidate}" in text:
                stage = candidate
        with counter_path.open("a", encoding="utf-8") as handle:
            handle.write(f"dispatch:{stage}\n")
        return structured_reply_factory(request, execution)

    provider = FixtureLLMProvider(factory=factory)
    service = open_workflow_service(
        Path(root), provider_factory=lambda: provider, provider_backend="fixture"
    )
    service.resume(UUID(run_id), ContinueRun(), script_path=None)


def story_plan_reply_factory(request, execution):
    """Derive valid unit replies for the story-planning stages offline."""

    import json as _json

    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    del execution
    message, context = story_plan_stage_context(request)

    if "Stage: segment_unheaded_v1" in message:
        events = context["events"]
        ranges = []
        index = 0
        while index < len(events):
            first = events[index]["event_id"]
            last = events[min(index + 1, len(events) - 1)]["event_id"]
            ranges.append({"start_event": first, "end_event": last})
            index += 2
        body = {"schema_version": 1, "ranges": ranges, "ambiguous": []}
    else:
        events = context["events"]
        text = "\n".join(str(event["text"]) for event in events)
        beats = []
        for position, event in enumerate(events):
            dialogue_id = event.get("dialogue_id")
            beats.append(
                {
                    "event_ids": [event["event_id"]],
                    "dialogue_ids": [dialogue_id] if isinstance(dialogue_id, str) else [],
                    "emphasis": "high" if position == 0 else "normal",
                    "pacing_weight": 1,
                    "reveal_at_start": position == 1,
                }
            )
        mentions = []
        for fact in context.get("facts", []):
            name = str(fact.get("name"))
            if fact.get("kind") not in ("character", "location", "style"):
                continue
            if fact.get("kind") == "style" or name in text:
                mentions.append(
                    {
                        "kind": fact["kind"],
                        "event_ids": [events[0]["event_id"]],
                        "label": name,
                        "catalog_ref": f"{fact['id']}@{fact['version']}",
                    }
                )
        body = {
            "schema_version": 1,
            "beats": beats,
            "mentions": mentions,
            "speech_event_ids": [],
        }

    return StructuredLLMResult(
        text=_json.dumps(body, ensure_ascii=False, separators=(",", ":")),
        finish_reason="stop",
        usage=TokenUsage(input_tokens=60, output_tokens=20, total_tokens=80),
        latency_ms=2,
    )


def story_plan_stage_context(request):
    """Return the rendered stage message and decoded context across repairs."""

    import json as _json

    for message in reversed(request.messages):
        if "<stage_input>" not in message.content:
            continue
        text = message.content
        start = text.index("<stage_input>") + len("<stage_input>")
        end = text.index("</stage_input>")
        return text, _json.loads(text[start:end].strip())
    raise AssertionError("request has no stage input")


def story_plan_llm_result(body):
    import json as _json

    from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

    return StructuredLLMResult(
        text=_json.dumps(body, ensure_ascii=False, separators=(",", ":")),
        finish_reason="stop",
        usage=TokenUsage(input_tokens=60, output_tokens=20, total_tokens=80),
        latency_ms=2,
    )


def restart_story_plan_kill_after_publish(
    root: str,
    run_id: str,
    revision_id: str,
    counter: str,
) -> None:
    """Dispatch a full plan, commit publication, then die before the receipt."""

    import os

    from nemu_graph.domain.story_plan import StoryPlanOptions
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.repositories.workflow_sqlite import _StoryPlanStore
    from nemu_graph.services.workflow_runs import StartWorkflow
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    counter_path = Path(counter)

    def factory(request, execution):
        with counter_path.open("a", encoding="utf-8") as handle:
            handle.write("dispatch\n")
        return story_plan_reply_factory(request, execution)

    provider = FixtureLLMProvider(factory=factory)
    service = open_workflow_service(
        Path(root), provider_factory=lambda: provider, provider_backend="fixture"
    )
    real_publish = _StoryPlanStore.publish

    def killing_publish(self, run_id_value, effect_key, plan):
        reference = real_publish(self, run_id_value, effect_key, plan)
        os._exit(81)
        return reference

    _StoryPlanStore.publish = killing_publish  # type: ignore[method-assign]
    request = StartWorkflow(
        run_id=UUID(run_id),
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        revision_id=UUID(revision_id),
        generation_mode="story-plan",
        story_options=StoryPlanOptions(max_pages=4),
    )
    service.start(request, script_path="scripts/chapter.md")


CONTINUITY_TEMPLATE = FIXTURES_V2.parent / "chapter-continuity.json"


def publish_story_plan_fixture(
    tmp_path: Path,
    fixture: str = "chapter-story-plan.md",
    *,
    published_project=None,
    max_pages: int = 4,
    pacing_weight: int = 1,
):
    """Publish the checked-in chapter plan through the real story-plan route."""

    from nemu_graph.domain.story_plan import StoryPlanOptions
    from nemu_graph.integrations.fixtures import FixtureLLMProvider
    from nemu_graph.services.workflow_runs import StartWorkflow
    from nemu_graph.transport.workflow_runtime import (
        open_workflow_service,
        read_story_plan,
    )

    workspace, revision_id = published_project or publish_example_project(tmp_path)
    scripts = workspace.root / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(FIXTURES_V2.parent / fixture, scripts / "chapter.md")

    def factory(request, execution):
        result = story_plan_reply_factory(request, execution)
        if pacing_weight == 1:
            return result
        body = json.loads(result.text)
        for beat in body.get("beats", []):
            beat["pacing_weight"] = pacing_weight
        return story_plan_llm_result(body)

    provider = FixtureLLMProvider(factory=factory)
    service = open_workflow_service(
        workspace.root,
        provider_factory=lambda: provider,
        provider_backend="fixture",
    )
    request = StartWorkflow(
        run_id=UUID("12345678-1234-4234-8234-123456789012"),
        project_id=PROJECT_ID,
        chapter_id=CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="story-plan",
        story_options=StoryPlanOptions(max_pages=max_pages),
    )
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    return (
        workspace,
        revision_id,
        read_story_plan(workspace.root, run_id=request.run_id),
        request.run_id,
    )


def continuity_template() -> dict[str, object]:
    import copy
    import json as _json

    return copy.deepcopy(_json.loads(CONTINUITY_TEMPLATE.read_text(encoding="utf-8")))


def materialize_continuity_document(template, plan, plan_id: str):
    """Fill exact event digests into the authored fixture template."""

    import copy

    document = copy.deepcopy(template)
    document["story_plan_id"] = plan_id
    for fact in document["facts"]:
        event_id = int(fact["event_id"])
        fact["event_sha256"] = plan.events[event_id - 1].sha256
    return document


DIRECTION_CONTINUITY_RUN_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")


def direction_reply_for_seed(seed, *, combine: bool = True) -> dict[str, object]:
    """Build one compliant alias-only creative reply for a verified page seed."""

    from nemu_graph.services.panel_direction import direction_payload

    return direction_reply_for_payload(
        direction_payload(seed),
        page_number=seed.page_number,
        page_count=seed.page_count,
        reveal_event_ids=seed.reveal_event_ids,
        combine=combine,
    )


def direction_reply_for_payload(
    payload,
    *,
    page_number: int,
    page_count: int,
    reveal_event_ids,
    combine: bool = True,
) -> dict[str, object]:
    """Build one compliant reply from a bounded stage payload."""

    beats = payload["beats"]
    texts = payload["text"]
    segments = payload["segments"]
    assert isinstance(beats, list) and isinstance(texts, list) and isinstance(segments, list)
    aliases = [beat["a"] for beat in beats]
    beat_by_alias = {beat["a"]: beat for beat in beats}
    segments_by_beat: dict[int, list[dict[str, object]]] = {}
    for segment in segments:
        segments_by_beat.setdefault(int(segment["b"]), []).append(segment)
    for items in segments_by_beat.values():
        items.sort(key=lambda item: int(item["a"]))

    def beat_scenes(alias: int) -> set[str]:
        return {str(item["c"]) for item in segments_by_beat.get(alias, [])}

    groups: list[list[int]] = []
    for alias in aliases:
        scenes = beat_scenes(alias)
        if combine and groups:
            previous = groups[-1][-1]
            if beat_scenes(previous) == scenes and len(scenes) == 1:
                groups[-1].append(alias)
                continue
        groups.append([alias])
    panels: list[dict[str, object]] = []
    consumed: set[int] = set()
    for index, group in enumerate(groups):
        events = {event_id for alias in group for event_id in beat_by_alias[alias]["e"]}
        allocations = [text for text in texts if text["e"] in events and text["a"] not in consumed]
        for text in allocations:
            consumed.add(text["a"])
        # Placement advice follows the derived region order: visual focus first,
        # then the panel's text lines in source order.
        regions = ["u", *(["a"] * len(allocations))]
        segment = segments_by_beat[group[0]][0]
        subject_aliases = list(segment["u"])
        blocking = []
        for position, alias in enumerate(subject_aliases[:2]):
            if len(subject_aliases) > 1:
                lane = "left" if position == 0 else "right"
            else:
                lane = "center"
            blocking.append([alias, lane, "middle"])
        eyelines = []
        if len(blocking) == 2:
            eyelines = [
                [blocking[0][0], "r", blocking[1][0]],
                [blocking[1][0], "l", blocking[0][0]],
            ]
        elif len(blocking) == 1:
            eyelines = [[blocking[0][0], "o", None]]
        scenes = {scene for alias in group for scene in beat_scenes(alias)}
        previous_scenes = (
            set()
            if not panels
            else {scene for alias in groups[index - 1] for scene in beat_scenes(alias)}
        )
        axis = "establish" if index == 0 else ("maintain" if scenes == previous_scenes else "reset")
        if len(group) == 1 and len(beat_scenes(group[0])) > 1:
            axis = "reset"
        incoming = "start" if page_number == 1 else "page_turn"
        if index:
            incoming = "moment" if scenes == previous_scenes else "scene"
        panels.append(
            {
                "b": group,
                "r": "story",
                "f": "medium" if index % 2 == 0 else "wide",
                "a": "eye_level" if index % 2 == 0 else "low",
                "c": blocking,
                "e": eyelines,
                "x": "A quiet beat with readable action.",
                "m": "restrained tension",
                "h": "high" if index == 0 else "normal",
                "p": "quick" if index % 2 else "steady",
                "t": incoming,
                "i": axis,
                "o": ("hold" if index == len(groups) - 1 and page_number < page_count else "none"),
                "g": regions,
            }
        )
    if len(groups) > 1:
        panels.insert(
            1,
            {
                "b": [groups[0][-1]],
                "r": "reaction",
                "f": "close",
                "a": "high",
                "c": [],
                "e": [],
                "x": "A held reaction.",
                "m": "restrained tension",
                "h": "low",
                "p": "hold",
                "t": "moment",
                "i": "neutral",
                "o": "none",
                "g": [],
            },
        )
    return {"schema_version": 1, "b": panels}


def publish_direction_context_fixture(
    tmp_path: Path,
    fixture: str = "chapter-story-plan.md",
    *,
    published_project=None,
    max_pages: int = 4,
    pacing_weight: int = 1,
):
    """Publish plan and continuity fixtures through the real verified routes."""

    import json as _json

    from nemu_graph.domain.continuity import decode_continuity_input
    from nemu_graph.repositories.filesystem import FilesystemArtifactStore
    from nemu_graph.repositories.sqlite import SQLiteProjectStore
    from nemu_graph.services.workflow_runs import StartWorkflow
    from nemu_graph.transport.workflow_runtime import (
        build_continuity_run_inputs,
        open_workflow_service,
        read_continuity,
        read_story_plan,
    )

    workspace, revision_id, plan_result, plan_run_id = publish_story_plan_fixture(
        tmp_path,
        fixture,
        published_project=published_project,
        max_pages=max_pages,
        pacing_weight=pacing_weight,
    )
    document = materialize_continuity_document(
        continuity_template(), plan_result.plan, plan_result.plan_id
    )
    path = workspace.root / "scripts" / "chapter-continuity.json"
    path.write_bytes(_json.dumps(document, ensure_ascii=False).encode("utf-8"))
    inputs = build_continuity_run_inputs(
        workspace.root,
        story_plan_run_id=plan_run_id,
        continuity_input_path="scripts/chapter-continuity.json",
    )
    service = open_workflow_service(workspace.root)
    status = service.start(
        StartWorkflow(
            run_id=DIRECTION_CONTINUITY_RUN_ID,
            project_id=PROJECT_ID,
            chapter_id=CHAPTER_ID,
            revision_id=revision_id,
            generation_mode="visual-continuity",
            continuity=inputs,
        ),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    if status.status != "completed":
        raise AssertionError("continuity fixture did not complete")
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    revision = reader.load_project_revision(revision_id)
    plan = read_story_plan(workspace.root, run_id=plan_run_id).plan
    continuity = read_continuity(workspace.root, run_id=DIRECTION_CONTINUITY_RUN_ID)
    return {
        "workspace": workspace,
        "revision": revision,
        "plan": plan,
        "plan_id": read_story_plan(workspace.root, run_id=plan_run_id).plan_id,
        "continuity": continuity.artifact,
        "continuity_id": continuity.continuity_id,
        "raw": path.read_bytes(),
        "document": decode_continuity_input(path.read_bytes()),
        "plan_run_id": plan_run_id,
    }


STRUCTURAL_DIRECTION_RUN_ID = UUID("eeeeeeee-1111-4111-8111-eeeeeeeeeeee")
STRUCTURAL_REDIRECT_RUN_ID = UUID("eeeeeeee-2222-4222-8222-eeeeeeeeeeee")


def _structural_direction_provider(redirect: bool):
    from nemu_graph.domain.execution import ExecutionControl
    from nemu_graph.generation.models import (
        StructuredLLMRequest,
        StructuredLLMResult,
        TokenUsage,
    )
    from nemu_graph.integrations.fixtures import FixtureLLMProvider

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        text = request.messages[-1].content
        start = text.index("<stage_input>") + len("<stage_input>")
        end = text.index("</stage_input>")
        payload = json.loads(text[start:end].strip())
        page = payload["page"]
        body = direction_reply_for_payload(
            payload,
            page_number=int(page["n"]),
            page_count=int(page["c"]),
            reveal_event_ids=page["r"],
        )
        if redirect:
            first = next((panel for panel in body["b"] if panel["r"] == "story"), None)
            if first is not None:
                first["f"] = "close"
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=2,
        )

    return FixtureLLMProvider(factory=factory)


def publish_structural_direction_fixture(
    tmp_path: Path,
    fixture: str = "chapter-story-plan.md",
    *,
    published_project=None,
    redirect_page: int | None = None,
):
    """Publish one completed structural direction, optionally page-redirected."""

    from nemu_graph.transport.workflow_runtime import (
        DirectionRedirectOptions,
        DirectionStartOptions,
        open_workflow_service,
        read_direction,
        redirect_panel_direction,
        start_panel_direction,
    )

    ctx = publish_direction_context_fixture(tmp_path, fixture, published_project=published_project)
    root = ctx["workspace"].root
    env_file = root / ".structural-direction.env"
    env_file.write_text(
        "NEMU_GENERATION_INPUT_TOKEN_CEILING=32768\n"
        "NEMU_GENERATION_OUTPUT_TOKEN_CEILING=4096\n"
        "NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE=60\n"
        "NEMU_GENERATION_TOKEN_LIMIT_PER_MINUTE=1000000\n",
        encoding="utf-8",
    )
    provider = _structural_direction_provider(False)
    service = open_workflow_service(
        root,
        env_file=env_file,
        provider_factory=lambda: provider,
        provider_backend="fixture",
    )
    options = DirectionStartOptions(
        run_id=STRUCTURAL_DIRECTION_RUN_ID,
        continuity_run_id=DIRECTION_CONTINUITY_RUN_ID,
        script_input="scripts/chapter.md",
        continuity_input="scripts/chapter-continuity.json",
    )
    status = start_panel_direction(root, options, service)
    if status.status != "completed":
        raise AssertionError("structural direction fixture did not complete")
    direction = read_direction(root, run_id=STRUCTURAL_DIRECTION_RUN_ID)
    ctx["direction_id"] = direction.direction_id
    ctx["direction"] = direction
    if redirect_page is not None:
        redirect_service = open_workflow_service(
            root,
            env_file=env_file,
            provider_factory=lambda: _structural_direction_provider(True),
            provider_backend="fixture",
        )
        child = redirect_panel_direction(
            root,
            DirectionRedirectOptions(
                run_id=STRUCTURAL_REDIRECT_RUN_ID,
                parent_direction_id=direction.direction_id,
                page=redirect_page,
                note="Push the reaction closer and hold the rain.",
            ),
            redirect_service,
        )
        if child.status != "completed":
            raise AssertionError("structural redirect fixture did not complete")
        redirected = read_direction(root, run_id=STRUCTURAL_REDIRECT_RUN_ID)
        ctx["redirected_direction_id"] = redirected.direction_id
    return ctx


def make_png(width: int, height: int, *, color: tuple[int, int, int] = (10, 20, 30)) -> bytes:
    """Build a minimal valid RGB PNG without external codecs."""

    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    row = b"\x00" + bytes(color) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class FakeRenderJobBackend:
    """Scripted durable backend used by offline render tests."""

    def __init__(
        self,
        png: bytes,
        *,
        observations: tuple[str, ...] = ("queued", "running", "output_ready"),
        cancel_ack: bool = True,
        submit_uncertain: bool = False,
    ) -> None:
        self.png = png
        self.submit_uncertain = submit_uncertain
        self.endpoint_digest = "e" * 64
        self._observations = list(observations)
        self.cancel_ack = cancel_ack
        self.calls: dict[str, int] = {}
        self.submitted: list[str] = []
        self.cancelled: list[str] = []
        self.preflight_inputs: list[object] = []

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    async def preflight(self, prepared, recipe, prompt_id):
        import hashlib

        from nemu_graph.domain.render_recipes import materialize_graph
        from nemu_graph.integrations.comfyui import canonical_workflow
        from nemu_graph.services.ports import RenderPreflight

        self._count("preflight")
        self.preflight_inputs.append(prepared)
        graph = materialize_graph(
            recipe,
            checkpoint=prepared.parameters.model,
            positive=prepared.positive,
            negative=prepared.negative,
            seed=prepared.parameters.seed,
            width=prepared.parameters.width,
            height=prepared.parameters.height,
            output_prefix=f"nemu/{prompt_id}",
            reference_names={
                key: f"nemu-references/{prompt_id}/{item.sha256}.png"
                for item in prepared.references
                for key in (
                    f"{item.asset.id}@{item.asset.version}",
                    str(item.asset.id),
                    f"role:{item.role}",
                )
            },
            denoise=(
                None
                if prepared.parameters.denoise_permille is None
                else prepared.parameters.denoise_permille / 1000.0
            ),
        )
        digest = hashlib.sha256(canonical_workflow(graph)).hexdigest()
        return RenderPreflight(
            bound_workflow=graph,
            workflow_sha256=digest,
            endpoint_digest=self.endpoint_digest,
        )

    async def submit(self, preflight, prompt_id, draft_id):
        from nemu_graph.services.ports import RenderSubmission

        self._count("submit")
        self.submitted.append(str(prompt_id))
        if self.submit_uncertain:
            return RenderSubmission(accepted=False, uncertain=True)
        return RenderSubmission(accepted=True)

    async def observe(self, prompt_id):
        from nemu_graph.services.ports import RenderObservation, RenderOutputRef

        self._count("observe")
        state = self._observations.pop(0) if self._observations else "unknown"
        if state == "output_ready":
            return RenderObservation(
                state=state,
                output=RenderOutputRef(
                    filename=f"{prompt_id}_00001_.png",
                    subfolder="nemu",
                ),
            )
        return RenderObservation(state=state)

    async def fetch_output(self, prompt_id, output):
        self._count("fetch_output")
        return self.png

    async def cancel(self, prompt_id):
        self._count("cancel")
        self.cancelled.append(str(prompt_id))
        return self.cancel_ack


PAGE_EXPORT_FONT = (
    Path(__file__).resolve().parent / "fixtures" / "page-export" / "NotoSubset-Regular.ttf"
)


def page_export_font_bytes() -> bytes:
    return PAGE_EXPORT_FONT.read_bytes()


def make_alpha_png(
    width: int,
    height: int,
    *,
    color: tuple[int, int, int, int] = (200, 30, 30, 128),
) -> bytes:
    """Build a static RGBA PNG with a visible alpha channel."""

    from io import BytesIO

    from PIL import Image

    image = Image.new("RGBA", (width, height), color)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def write_page_export_request(
    workspace: Workspace,
    *,
    font: bool = True,
    pages: tuple[dict[str, object], ...] = (),
    relative: str = "scripts/page-export.json",
) -> str:
    payload: dict[str, object] = {"schema_version": 1, "font": None, "pages": list(pages)}
    if font:
        data = page_export_font_bytes()
        target = workspace.root / "scripts" / "page-export-font.ttf"
        target.write_bytes(data)
        payload["font"] = {
            "path": "scripts/page-export-font.ttf",
            "sha256": hashlib.sha256(data).hexdigest(),
            "index": 0,
        }
    path = workspace.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return relative


def publish_bound_draft(
    workspace: Workspace,
    *,
    draft_id: UUID,
    provenance,
    references: tuple[object, ...],
    png: bytes,
    expected_head: UUID = REVISION_ID,
    width: int = 64,
    height: int = 64,
):
    """Publish one verified generated draft through the real render journal."""

    from nemu_graph.domain.render_drafts import RenderParametersV1, value_digest
    from nemu_graph.repositories.render_artifacts import FilesystemRenderArtifactStore
    from nemu_graph.repositories.render_jobs import SQLiteRenderJobStore

    store = SQLiteRenderJobStore(workspace)
    job, _ = store.reserve(
        draft_id=draft_id,
        prompt_id=UUID(f"00000000-0000-4000-8000-{draft_id.int % 10**12:012d}"),
        parent_draft_id=None,
        selector_fingerprint="3" * 64,
        request_fingerprint="4" * 64,
        provenance=provenance,
        parameters=RenderParametersV1(
            recipe_id="baseline-v1",
            recipe_version=1,
            model="fixture.safetensors",
            model_version="fixture-1",
            seed=7,
            width=width,
            height=height,
        ),
        references=references,
        endpoint_digest="5" * 64,
    )
    job = store.claim_dispatch(draft_id, expected_revision=job.revision, workflow_sha256="6" * 64)
    job = store.record_observation(draft_id, expected_revision=job.revision, state="output_ready")
    manifest = FilesystemRenderArtifactStore(workspace).stage_candidate(job, png)
    return store.publish(
        draft_id,
        expected_revision=job.revision,
        manifest_id=value_digest(manifest),
        media_sha256=manifest.media_id,
        expected_head=expected_head,
    )
