"""Shared builders for v2 domain and persistence tests."""

from __future__ import annotations

import hashlib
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
