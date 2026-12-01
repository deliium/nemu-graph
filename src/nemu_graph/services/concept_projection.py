"""Scoped visual overlays and exact-slot freshness over immutable continuity."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.concept_png import concept_png_dimensions
from nemu_graph.domain.concepts import (
    ApplicableConceptV1,
    ConceptDependencyV1,
    ConceptReferenceV1,
    VisualProjectionV1,
    VisualPropBindingsV1,
    VisualSnapshotKeyV1,
    VisualSnapshotV1,
    concept_digest,
    dependency_key,
    encode_concept,
    resolve_dependency,
    version_key,
)
from nemu_graph.domain.continuity import ContinuityArtifactV1, ContinuitySnapshotV1
from nemu_graph.domain.panel_direction import DirectionBeatSnapshotV1
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import EntrySubject
from nemu_graph.errors import InvalidDataError, NemuError, NotFoundError, StorageError
from nemu_graph.generation.models import (
    CONCEPT_FIXTURE_DIMENSIONS,
    ConceptReferencePackageV1,
    RenderRequest,
    concept_reference_key,
)
from nemu_graph.generation.stages import canonical_json_bytes
from nemu_graph.services.concept_media import verify_concept_references
from nemu_graph.services.continuity import confirmed_present_characters, confirmed_visual_location
from nemu_graph.services.generation_context import bounded_snapshot_text
from nemu_graph.services.ports import ConceptBlobStore, RenderBackend, VisualRenderStore
from nemu_graph.services.workflow_effects import VisualProjectionStore

_LOGGER = logging.getLogger("nemu_graph.services.concept_projection")
_SLOT_LIMIT = 8
_RECORD_LIMIT = 192
_GUIDANCE_LIMIT = 2048


@dataclass(frozen=True, slots=True)
class VisualSelector:
    panel_id: UUID | None = None
    scene_id: str | None = None

    def __post_init__(self) -> None:
        if (self.panel_id is None) == (self.scene_id is None):
            raise InvalidDataError("select exactly one visual panel or scene")


def _verify_scope(
    revision: ProjectRevision,
    project_id: UUID,
    chapter_id: UUID,
    base: UUID,
    verify_ancestry: Callable[[UUID, UUID], bool],
) -> None:
    if revision.project.id != project_id or not any(
        chapter.id == chapter_id for chapter in revision.project.chapters
    ):
        raise InvalidDataError("visual revision does not match the continuity scope")
    if revision.manifest.revision_id != base and not verify_ancestry(
        base, revision.manifest.revision_id
    ):
        raise InvalidDataError("visual revision does not match the continuity base")


def _snapshots(
    continuity: ContinuityArtifactV1, selector: VisualSelector
) -> tuple[ContinuitySnapshotV1, ...]:
    if selector.panel_id is not None:
        found = tuple(
            item
            for item in continuity.snapshots
            if item.phase == "panel" and item.panel_id == selector.panel_id
        )
        if len(found) == 1:
            return found
    else:
        found = tuple(
            item
            for item in continuity.snapshots
            if item.scene_id == selector.scene_id and item.phase in ("entry", "exit")
        )
        if len(found) == 2:
            return tuple(sorted(found, key=lambda item: item.phase))
    raise NotFoundError("visual selector is not bound in continuity")


def _prop_refs(
    snapshots: tuple[ContinuitySnapshotV1, ...],
    manifest: AssetManifest,
    bindings: VisualPropBindingsV1 | None,
) -> dict[UUID, VersionRef]:
    if bindings is None:
        return {}
    available = {
        subject.id
        for snapshot in snapshots
        for subject in snapshot.scope_subjects
        if subject.kind == "prop"
    }
    props = {(item.id, item.version) for item in manifest.visual_bible.props}
    if any(
        item.prop_id not in available or version_key(item.catalog) not in props
        for item in bindings.props
    ):
        raise InvalidDataError("visual prop binding does not match the selected scope or catalog")
    return {item.prop_id: item.catalog for item in bindings.props}


def _subject_slots(
    snapshot: ContinuitySnapshotV1 | DirectionBeatSnapshotV1,
    props: Mapping[UUID, VersionRef],
) -> list[tuple[EntrySubject, ...]]:
    slots: list[tuple[EntrySubject, ...]] = [(EntrySubject(kind="project_style"),)]
    confirmed = {item.slot.identity(): item.slot for item in snapshot.state.confirmed}
    disputed = {item.identity() for item in snapshot.state.disputed}
    at_location = (
        confirmed_visual_location(snapshot)
        and (location := confirmed.get(("scene_location",))) is not None
        and location.location_id == snapshot.location_id
    )
    if at_location and snapshot.location_catalog_ref is not None:
        slots.append((EntrySubject(kind="location", ref=snapshot.location_catalog_ref),))
    in_scope = {item.id for item in snapshot.scope_subjects if item.kind == "character"}
    present = confirmed_present_characters(snapshot) & in_scope
    characters = []
    objects = []
    for subject in snapshot.scope_subjects:
        if subject.kind == "character":
            if subject.id not in present or ("costume", str(subject.id)) in disputed:
                continue
            sequence: list[EntrySubject] = []
            if subject.costume_catalog_ref is not None:
                sequence.append(EntrySubject(kind="appearance", ref=subject.costume_catalog_ref))
            if subject.catalog_ref is not None:
                sequence.append(EntrySubject(kind="character", ref=subject.catalog_ref))
            if sequence:
                characters.append(tuple(sequence))
        elif subject.id in props:
            key = ("prop_custody", str(subject.id))
            custody = confirmed.get(key)
            if (
                custody is not None
                and key not in disputed
                and (
                    (custody.availability == "held" and custody.holder_id in present)
                    or (
                        custody.availability == "at_location"
                        and at_location
                        and custody.location_id == snapshot.location_id
                    )
                )
            ):
                objects.append((EntrySubject(kind="prop", ref=props[subject.id]),))
    for group in (characters, objects):
        group.sort(key=lambda chain: str(chain[0].ref.id) if chain[0].ref is not None else "")
        for chain in group:
            if chain not in slots:
                slots.append(chain)
    return slots


def _direction_records(
    manifest: AssetManifest, applicable: ApplicableConceptV1
) -> tuple[dict[str, str], ...]:
    bible = manifest.visual_bible
    variant = next(
        (
            item
            for item in bible.variants
            if (item.id, item.version) == version_key(applicable.variant)
        ),
        None,
    )
    brief = (
        None
        if variant is None
        else next(
            (
                item
                for item in bible.briefs
                if (item.id, item.version) == version_key(variant.brief)
            ),
            None,
        )
    )
    if brief is None:
        raise StorageError("visual design has a missing brief")
    records: list[dict[str, str]] = [{"field": "brief", "text": brief.description}]
    records.extend({"field": "constraint", "text": value} for value in brief.constraints)
    guide = applicable.style_guide
    if guide is not None:
        records = [
            {"field": field, "text": value}
            for field, rules in (
                ("ink", guide.ink),
                ("contrast", guide.contrast),
                ("screentone", guide.screentone),
                ("mood", guide.mood),
                ("avoid", guide.avoid),
            )
            for value in rules
        ] + records
    kept: list[dict[str, str]] = []
    for record in records:
        if len(canonical_json_bytes([*kept, record])) <= _RECORD_LIMIT:
            kept.append(record)
    return tuple(kept)


@dataclass(frozen=True, slots=True)
class ResolvedDesign:
    """One exact approval-only slot resolution shared by projections."""

    dependency: ConceptDependencyV1
    applicable: ApplicableConceptV1 | None


def resolve_design(manifest: AssetManifest, subject: EntrySubject) -> ResolvedDesign:
    """Resolve one exact slot; absent approval is a normal fallback outcome."""

    try:
        dependency, applicable = resolve_dependency(manifest, subject)
    except ValueError:
        raise StorageError("visual design dependencies could not be resolved") from None
    return ResolvedDesign(dependency=dependency, applicable=applicable)


def direction_records(
    manifest: AssetManifest, applicable: ApplicableConceptV1
) -> tuple[dict[str, str], ...]:
    """Expose the bounded approved-design guidance used by renderer handoff."""

    return _direction_records(manifest, applicable)


def direction_subject_chains(
    snapshot: ContinuitySnapshotV1 | DirectionBeatSnapshotV1,
) -> tuple[tuple[EntrySubject, ...], ...]:
    """Return the ordered style/location/character slots for one snapshot."""

    return tuple(_subject_slots(snapshot, {}))


def _project_snapshot(
    snapshot: ContinuitySnapshotV1, manifest: AssetManifest, prop_refs: Mapping[UUID, VersionRef]
) -> VisualSnapshotV1:
    slots = _subject_slots(snapshot, prop_refs)
    dependencies = {}
    references: dict[tuple[str, UUID, int], ConceptReferenceV1] = {}
    guidance = []
    for chain in slots[:_SLOT_LIMIT]:
        for subject in chain:
            resolved = resolve_design(manifest, subject)
            dependency = resolved.dependency
            applicable = resolved.applicable
            dependencies[dependency_key(dependency)] = dependency
            if applicable is None:
                continue
            asset = applicable.media[0]
            item = ConceptReferenceV1(
                role="approved_design",
                asset=asset.asset,
                blob_id=asset.blob_id,
                sha256=asset.sha256,
                entry=applicable.applicable_entry,
                approval=applicable.approval,
            )
            references.setdefault(concept_reference_key(item), item)
            guidance.append(
                {
                    "slot": subject.kind,
                    "records": _direction_records(manifest, applicable),
                    "variant": applicable.variant.model_dump(mode="json"),
                }
            )
            break
    omitted_subjects = max(0, len(slots) - _SLOT_LIMIT)
    text = canonical_json_bytes({"designs": guidance, "omitted_subjects": omitted_subjects})
    omitted_records = 0
    while len(text) > _GUIDANCE_LIMIT:
        guidance.pop()
        omitted_records += 1
        text = canonical_json_bytes(
            {
                "designs": guidance,
                "omitted_subjects": omitted_subjects,
                "omitted_guidance": omitted_records,
            }
        )
    return VisualSnapshotV1(
        snapshot=VisualSnapshotKeyV1(
            scene_id=snapshot.scene_id,
            phase=snapshot.phase,
            event_id=snapshot.event_id,
            panel_id=snapshot.panel_id,
        ),
        base_context=bounded_snapshot_text(snapshot),
        guidance=text.decode("utf-8"),
        references=tuple(references[key] for key in sorted(references)),
        dependencies=tuple(dependencies[key] for key in sorted(dependencies)),
        omitted_subjects=omitted_subjects,
    )


def _resolve(
    manifest: AssetManifest, subject: EntrySubject
) -> tuple[ConceptDependencyV1, ApplicableConceptV1 | None]:
    try:
        return resolve_dependency(manifest, subject)
    except ValueError:
        raise StorageError("visual design dependencies could not be resolved") from None


def build_visual_context(
    continuity: ContinuityArtifactV1,
    visual_revision: ProjectRevision,
    selector: VisualSelector,
    bindings: VisualPropBindingsV1 | None,
    include_references: bool,
    *,
    continuity_id: str,
    verify_ancestry: Callable[[UUID, UUID], bool],
) -> VisualProjectionV1:
    _verify_scope(
        visual_revision,
        continuity.project_id,
        continuity.chapter_id,
        continuity.base_revision_id,
        verify_ancestry,
    )
    snapshots = _snapshots(continuity, selector)
    prop_refs = _prop_refs(snapshots, visual_revision.assets, bindings)
    projected = tuple(
        _project_snapshot(item, visual_revision.assets, prop_refs) for item in snapshots
    )
    dependencies = {
        dependency_key(item): item for snapshot in projected for item in snapshot.dependencies
    }
    return VisualProjectionV1(
        kind="scene" if selector.scene_id is not None else "panel_direction",
        project_id=continuity.project_id,
        chapter_id=continuity.chapter_id,
        continuity_id=continuity_id,
        continuity_base=continuity.base_revision_id,
        snapshots=projected,
        dependencies=tuple(dependencies[key] for key in sorted(dependencies)),
        include_references=include_references,
    )


def check_visual_freshness(
    artifact_id: str,
    artifact: VisualProjectionV1,
    revision: ProjectRevision,
    verify_ancestry: Callable[[UUID, UUID], bool],
) -> dict[str, object]:
    _verify_scope(
        revision,
        artifact.project_id,
        artifact.chapter_id,
        artifact.continuity_base,
        verify_ancestry,
    )
    changed = []
    for dependency in artifact.dependencies:
        current, _ = _resolve(
            revision.assets, EntrySubject(kind=dependency.slot.kind, ref=dependency.subject)
        )
        if current.fingerprint != dependency.fingerprint:
            changed.append(dependency.slot.model_dump(mode="json"))
    unique = list({(item["kind"], item["id"]): item for item in changed}.values())
    status = "stale" if unique else "fresh"
    _LOGGER.info(
        "visual freshness checked",
        extra={
            "event": "visual_freshness_checked",
            "artifact_id": artifact_id,
            "status": status,
            "omitted_count": len(unique),
        },
    )
    return {"artifact_id": artifact_id, "status": status, "changed_slots": unique}


def verify_visual_render(artifact: VisualProjectionV1, files: VisualRenderStore) -> None:
    if artifact.render is not None:
        try:
            files.verify(artifact.render)
        except NemuError:
            raise StorageError("visual render failed immutable byte verification") from None


def publish_fixture_render(
    direction: VisualProjectionV1,
    revision: ProjectRevision,
    store: VisualProjectionStore,
    renderer: RenderBackend,
    blobs: ConceptBlobStore,
    files: VisualRenderStore,
) -> tuple[str, VisualProjectionV1]:
    if direction.kind != "panel_direction":
        raise InvalidDataError("fixture render requires a bound panel")
    revision_id = revision.manifest.revision_id
    direction_id = concept_digest(encode_concept(direction))
    view = direction.snapshots[0]
    pins = view.references if direction.include_references else ()
    verify_concept_references(ConceptReferencePackageV1(items=pins), revision.assets, blobs)
    width, height = CONCEPT_FIXTURE_DIMENSIONS
    prompt = f"{view.base_context}\n{view.guidance}"
    seed = int(direction_id[:8], 16)
    digest = concept_digest(
        canonical_json_bytes(
            {
                "recipe": "fixture-visual-render-v1",
                "direction_id": direction_id,
                "include_references": direction.include_references,
                "width": width,
                "height": height,
                "seed": seed,
                "prompt_sha256": concept_digest(prompt.encode("utf-8")),
                "references": [item.model_dump(mode="json") for item in pins],
            }
        )
    )
    cached = store.find_render(digest)
    if cached is not None:
        artifact_id, render = cached
        if render.direction_id != direction_id:
            raise StorageError("fixture render was rebound to a different direction")
        verify_visual_render(render, files)
        store.put_visual(revision_id, render)
        _LOGGER.debug(
            "visual projection reused",
            extra={
                "event": "visual_projection_reused",
                "artifact_id": artifact_id,
                "kind": "panel_render",
            },
        )
        return artifact_id, render
    request = RenderRequest(prompt, width, height, seed, concept_references=pins)
    png = renderer.render(request).png
    try:
        if concept_png_dimensions(png) != (width, height):
            raise ValueError("incorrect fixture dimensions")
    except ValueError:
        raise StorageError("fixture visual render output is invalid") from None
    ref = files.stage_visual_render(png, digest)
    render = direction.model_copy(
        update={
            "kind": "panel_render",
            "direction_id": direction_id,
            "render": ref,
            "render_request_sha256": digest,
        }
    )
    return store.put_visual(revision_id, render), render
