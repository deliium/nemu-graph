"""Scoped dependency planning and cross-revision content keys.

The planner is pure: it diffs the semantic projections consumed by each stage
node, orders work topologically, and reports the smallest reusable/required set.
It never executes a provider, touches storage, or embeds a run identity in a
cross-revision cache key.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    DialoguePlacementEditV1,
    LayoutEditV1,
    PanelRegenerationEditV1,
    RevisionEditV1,
    StoryBeatEditV1,
)
from nemu_graph.errors import InvalidDataError, StorageError

STAGE_ORDER: tuple[str, ...] = (
    "concept",
    "narrative",
    "continuity",
    "direction",
    "geometry",
    "lettering",
    "generation",
    "composition",
    "export",
)
_DEPENDENCY_CONTRACT_VERSION = 1
_STAGE_IMPLEMENTATION_VERSION = 1
_STAGE_INDEX = {stage: index for index, stage in enumerate(STAGE_ORDER)}
_DISPOSITION_DIRECT = "direct_edit"
_DISPOSITION_INPUT = "input_changed"
_DISPOSITION_ADDED = "added"
_DISPOSITION_REMOVED = "removed"
_DISPOSITION_IDENTICAL = "projection_unchanged"


def _digest(*parts: object) -> str:
    payload = json.dumps(
        parts,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text(value: str) -> str:
    return "" if value == "" else value


@dataclass(frozen=True, order=True)
class NodeKey:
    """One stage unit addressable by a review-local scope identity."""

    stage: str
    scope_id: str

    def __post_init__(self) -> None:
        if self.stage not in _STAGE_INDEX:
            raise InvalidDataError("revision stage is unsupported")
        if not self.scope_id:
            raise InvalidDataError("revision node scope is invalid")


@dataclass(frozen=True)
class NodeInputs:
    """Every semantic input that can change one node's content key."""

    contract_version: int
    implementation_version: int
    direct_projection_digest: str
    ordered_links: tuple[tuple[str, NodeKey, str], ...] = ()

    def canonical(self) -> dict[str, object]:
        return {
            "contract_version": self.contract_version,
            "implementation_version": self.implementation_version,
            "direct_projection_digest": self.direct_projection_digest,
            "links": [
                {"role": role, "stage": node.stage, "scope": node.scope_id, "digest": digest}
                for role, node, digest in self.ordered_links
            ],
        }


@dataclass(frozen=True)
class StageRef:
    """A verified immutable stage output with producer provenance."""

    producer_revision_id: UUID
    node: NodeKey
    content_key: str
    artifact_id: UUID
    digest: str
    projection_digest: str


@dataclass(frozen=True)
class ConceptSlotState:
    slot: str
    version: str
    digest: str
    consumers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SceneState:
    scene_id: str
    event_ids: tuple[int, ...]
    beat_ids: tuple[str, ...]
    narrative_digest: str
    incoming_continuity_digest: str
    outgoing_continuity_digest: str
    concept_slots: tuple[str, ...] = ()


@dataclass(frozen=True)
class PanelState:
    panel_id: str
    page_id: str
    page_number: int
    beat_ids: tuple[str, ...]
    direction_digest: str
    prompt_digest: str
    generation_digest: str | None
    crop_digest: str | None
    overlay_digest: str | None = None


@dataclass(frozen=True)
class PageState:
    page_id: str
    page_number: int
    scene_id: str
    template_id: str
    layout_digest: str
    lettering_digest: str
    panels: tuple[PanelState, ...]
    overlay_digest: str | None = None


@dataclass(frozen=True)
class RevisionSnapshot:
    """A verified semantic inventory of one incremental revision."""

    project_id: UUID
    chapter_id: UUID
    creative_head: UUID
    incremental_revision_id: UUID | None
    source_digest: str
    revision_digest: str
    scenes: tuple[SceneState, ...]
    pages: tuple[PageState, ...]
    concept_slots: tuple[ConceptSlotState, ...] = ()
    pins: tuple[str, ...] = ()
    stale_nodes: tuple[NodeKey, ...] = ()


@dataclass(frozen=True)
class InvalidationPlan:
    """Deterministic required/reused/added/removed node sets."""

    graph: DependencyGraph
    required: tuple[NodeKey, ...]
    reused: tuple[NodeKey, ...]
    added: tuple[NodeKey, ...]
    removed: tuple[NodeKey, ...]
    reasons: Mapping[NodeKey, str] = field(default_factory=dict)

    @property
    def touched(self) -> tuple[NodeKey, ...]:
        return tuple(sorted({*self.required, *self.removed}, key=_node_sort_key))


@dataclass(frozen=True)
class DependencyGraph:
    """The candidate inventory with content keys and immutable stage refs."""

    project_id: UUID
    chapter_id: UUID
    nodes: tuple[NodeKey, ...]
    inputs: Mapping[NodeKey, NodeInputs]
    refs: Mapping[NodeKey, StageRef]
    projections: Mapping[NodeKey, str]
    pins: tuple[str, ...] = ()


def _node_sort_key(node: NodeKey) -> tuple[int, str]:
    return (_STAGE_INDEX.get(node.stage, len(STAGE_ORDER)), node.scope_id)


def node_label(node: NodeKey) -> str:
    """Stable checkpoint-safe node label."""

    return f"{node.stage}:{node.scope_id}"


def snapshot_payload(snapshot: RevisionSnapshot) -> dict[str, object]:
    """Canonical JSON payload for an immutable candidate snapshot member."""

    return {
        "schema_version": 1,
        "project_id": str(snapshot.project_id),
        "chapter_id": str(snapshot.chapter_id),
        "creative_head": str(snapshot.creative_head),
        "incremental_revision_id": (
            None
            if snapshot.incremental_revision_id is None
            else str(snapshot.incremental_revision_id)
        ),
        "source_digest": snapshot.source_digest,
        "revision_digest": snapshot.revision_digest,
        "pins": list(snapshot.pins),
        "stale_nodes": [node_label(node) for node in snapshot.stale_nodes],
        "concept_slots": [
            {
                "slot": slot.slot,
                "version": slot.version,
                "digest": slot.digest,
                "consumers": list(slot.consumers),
            }
            for slot in snapshot.concept_slots
        ],
        "scenes": [
            {
                "scene_id": scene.scene_id,
                "event_ids": list(scene.event_ids),
                "beat_ids": list(scene.beat_ids),
                "narrative_digest": scene.narrative_digest,
                "incoming_continuity_digest": scene.incoming_continuity_digest,
                "outgoing_continuity_digest": scene.outgoing_continuity_digest,
                "concept_slots": list(scene.concept_slots),
            }
            for scene in snapshot.scenes
        ],
        "pages": [
            {
                "page_id": page.page_id,
                "page_number": page.page_number,
                "scene_id": page.scene_id,
                "template_id": page.template_id,
                "layout_digest": page.layout_digest,
                "lettering_digest": page.lettering_digest,
                "overlay_digest": page.overlay_digest,
                "panels": [
                    {
                        "panel_id": panel.panel_id,
                        "page_id": panel.page_id,
                        "page_number": panel.page_number,
                        "beat_ids": list(panel.beat_ids),
                        "direction_digest": panel.direction_digest,
                        "prompt_digest": panel.prompt_digest,
                        "generation_digest": panel.generation_digest,
                        "crop_digest": panel.crop_digest,
                        "overlay_digest": panel.overlay_digest,
                    }
                    for panel in page.panels
                ],
            }
            for page in snapshot.pages
        ],
    }


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidDataError("revision snapshot is invalid")
    return value


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    return _str(value)


def _str_list(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidDataError("revision snapshot is invalid")
    return list(value)


def snapshot_from_payload(payload: Mapping[str, object]) -> RevisionSnapshot:
    """Reconstruct a verified snapshot member or fail closed."""

    try:
        scenes = tuple(
            SceneState(
                scene_id=_str(item["scene_id"]),
                event_ids=tuple(_ints(item["event_ids"])),
                beat_ids=tuple(_str_list(item["beat_ids"])),
                narrative_digest=_str(item["narrative_digest"]),
                incoming_continuity_digest=_str(item["incoming_continuity_digest"]),
                outgoing_continuity_digest=_str(item["outgoing_continuity_digest"]),
                concept_slots=tuple(_str_list(item.get("concept_slots", []))),
            )
            for item in _objects(payload["scenes"])
        )
        pages = tuple(
            PageState(
                page_id=_str(item["page_id"]),
                page_number=_int(item["page_number"]),
                scene_id=_str(item["scene_id"]),
                template_id=_str(item["template_id"]),
                layout_digest=_str(item["layout_digest"]),
                lettering_digest=_str(item["lettering_digest"]),
                overlay_digest=_opt_str(item.get("overlay_digest")),
                panels=tuple(
                    PanelState(
                        panel_id=_str(panel["panel_id"]),
                        page_id=_str(panel["page_id"]),
                        page_number=_int(panel["page_number"]),
                        beat_ids=tuple(_str_list(panel["beat_ids"])),
                        direction_digest=_str(panel["direction_digest"]),
                        prompt_digest=_str(panel["prompt_digest"]),
                        generation_digest=_opt_str(panel.get("generation_digest")),
                        crop_digest=_opt_str(panel.get("crop_digest")),
                        overlay_digest=_opt_str(panel.get("overlay_digest")),
                    )
                    for panel in _objects(item["panels"])
                ),
            )
            for item in _objects(payload["pages"])
        )
        slots = tuple(
            ConceptSlotState(
                slot=_str(item["slot"]),
                version=_str(item["version"]),
                digest=_str(item["digest"]),
                consumers=tuple(_str_list(item.get("consumers", []))),
            )
            for item in _objects(payload.get("concept_slots", []))
        )
        stale = tuple(
            _node_from_label(label) for label in _str_list(payload.get("stale_nodes", []))
        )
        project_id = UUID(_str(payload["project_id"]))
        chapter_id = UUID(_str(payload["chapter_id"]))
        creative_head = UUID(_str(payload["creative_head"]))
        incremental = _opt_str(payload.get("incremental_revision_id"))
    except (KeyError, TypeError, ValueError):
        raise InvalidDataError("revision snapshot is invalid") from None
    return RevisionSnapshot(
        project_id=project_id,
        chapter_id=chapter_id,
        creative_head=creative_head,
        incremental_revision_id=None if incremental is None else UUID(incremental),
        source_digest=_str(payload["source_digest"]),
        revision_digest=_str(payload["revision_digest"]),
        scenes=scenes,
        pages=pages,
        concept_slots=slots,
        pins=tuple(_str_list(payload.get("pins", []))),
        stale_nodes=stale,
    )


def _objects(value: object) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, list):
        raise InvalidDataError("revision snapshot is invalid")
    result: list[Mapping[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise InvalidDataError("revision snapshot is invalid")
        result.append(item)
    return tuple(result)


def _int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise InvalidDataError("revision snapshot is invalid")
    return value


def _ints(value: object) -> list[int]:
    if not isinstance(value, list) or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in value
    ):
        raise InvalidDataError("revision snapshot is invalid")
    return list(value)


def _node_from_label(value: str) -> NodeKey:
    stage, separator, scope = value.partition(":")
    if not separator or not scope:
        raise InvalidDataError("revision node label is invalid")
    return NodeKey(stage, scope)


def content_key(
    *,
    namespace_version: int,
    project_id: UUID,
    chapter_id: UUID,
    node: NodeKey,
    inputs: NodeInputs,
) -> str:
    """Cross-revision identity: no run, head, revision, or artifact UUIDs."""

    payload = {
        "namespace_version": namespace_version,
        "project_id": str(project_id),
        "chapter_id": str(chapter_id),
        "stage": node.stage,
        "scope": node.scope_id,
        "inputs": inputs.canonical(),
    }
    return _digest(payload)


def _concept_nodes(snapshot: RevisionSnapshot) -> Iterable[tuple[NodeKey, NodeInputs, str]]:
    for slot in snapshot.concept_slots:
        node = NodeKey("concept", slot.slot)
        inputs = NodeInputs(
            contract_version=_DEPENDENCY_CONTRACT_VERSION,
            implementation_version=_STAGE_IMPLEMENTATION_VERSION,
            direct_projection_digest=_digest("concept", slot.slot, slot.version, slot.digest),
        )
        yield node, inputs, slot.digest


def _scene_nodes(
    snapshot: RevisionSnapshot,
) -> Iterable[tuple[NodeKey, NodeInputs, str, tuple[NodeKey, ...]]]:
    for scene in snapshot.scenes:
        narrative = NodeKey("narrative", scene.scene_id)
        yield (
            narrative,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest(
                    "narrative",
                    scene.scene_id,
                    scene.narrative_digest,
                    scene.event_ids,
                    scene.beat_ids,
                    snapshot.source_digest,
                ),
            ),
            scene.narrative_digest,
            (),
        )
        continuity = NodeKey("continuity", scene.scene_id)
        links = (("narrative", narrative, scene.narrative_digest),)
        yield (
            continuity,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest(
                    "continuity",
                    scene.scene_id,
                    scene.incoming_continuity_digest,
                    scene.event_ids,
                ),
                ordered_links=links,
            ),
            scene.outgoing_continuity_digest,
            (),
        )


def _page_nodes(
    snapshot: RevisionSnapshot,
    scene_by_id: Mapping[str, SceneState],
    slots: Mapping[str, ConceptSlotState],
) -> Iterable[tuple[NodeKey, NodeInputs, str, tuple[NodeKey, ...]]]:
    for page in snapshot.pages:
        scene = scene_by_id.get(page.scene_id)
        if scene is None:
            raise StorageError("revision page references a missing scene")
        direction = NodeKey("direction", page.page_id)
        panel_direction = _digest(
            "direction",
            page.page_id,
            [(panel.panel_id, panel.beat_ids, panel.direction_digest) for panel in page.panels],
        )
        links: list[tuple[str, NodeKey, str]] = [
            (
                "narrative",
                NodeKey("narrative", page.scene_id),
                _page_narrative_projection(scene, page),
            ),
            (
                "continuity",
                NodeKey("continuity", page.scene_id),
                scene.outgoing_continuity_digest,
            ),
        ]
        for slot_name in page_slots(page, scene, slots):
            slot = slots[slot_name]
            if page.page_id not in slot.consumers:
                continue
            links.append(("concept", NodeKey("concept", slot_name), slot.digest))
        yield (
            direction,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=panel_direction,
                ordered_links=tuple(links),
            ),
            panel_direction,
            (direction,),
        )

        geometry = NodeKey("geometry", page.page_id)
        geometry_projection = _digest(
            "geometry",
            page.page_id,
            page.template_id,
            page.layout_digest,
            [(panel.panel_id, panel.crop_digest) for panel in page.panels],
        )
        yield (
            geometry,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest("geometry", page.template_id, page.layout_digest),
                ordered_links=(("direction", direction, _geometry_direction_projection(page)),),
            ),
            geometry_projection,
            (geometry,),
        )

        lettering = NodeKey("lettering", page.page_id)
        yield (
            lettering,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest(
                    "lettering", page.page_id, page.lettering_digest, page.layout_digest
                ),
                ordered_links=(("geometry", geometry, geometry_projection),),
            ),
            page.lettering_digest,
            (lettering,),
        )

        for panel in page.panels:
            generation = NodeKey("generation", panel.panel_id)
            prompt_projection = _digest("generation", panel.panel_id, panel.prompt_digest)
            yield (
                generation,
                NodeInputs(
                    contract_version=_DEPENDENCY_CONTRACT_VERSION,
                    implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                    direct_projection_digest=_digest(
                        "generation",
                        panel.panel_id,
                        panel.prompt_digest,
                        panel.direction_digest,
                    ),
                    ordered_links=(
                        ("direction", direction, panel.direction_digest),
                        ("crop", geometry, _crop_consumed(panel)),
                    ),
                ),
                prompt_projection,
                (generation,),
            )

        composition = NodeKey("composition", page.page_id)
        composition_projection = _digest(
            "composition",
            page.page_id,
            page.layout_digest,
            page.lettering_digest,
            page.overlay_digest,
            [(panel.panel_id, panel.generation_digest) for panel in page.panels],
        )
        composition_links: list[tuple[str, NodeKey, str]] = [
            ("geometry", geometry, geometry_projection),
            ("lettering", lettering, page.lettering_digest),
        ]
        for panel in page.panels:
            composition_links.append(
                (
                    "generation",
                    NodeKey("generation", panel.panel_id),
                    _generation_projection(panel),
                )
            )
        yield (
            composition,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest(
                    "composition",
                    page.page_id,
                    panel_direction,
                    page.overlay_digest,
                    [panel.overlay_digest for panel in page.panels],
                ),
                ordered_links=tuple(composition_links),
            ),
            composition_projection,
            (composition,),
        )

        export = NodeKey("export", page.page_id)
        yield (
            export,
            NodeInputs(
                contract_version=_DEPENDENCY_CONTRACT_VERSION,
                implementation_version=_STAGE_IMPLEMENTATION_VERSION,
                direct_projection_digest=_digest("export", page.page_id, snapshot.pins),
                ordered_links=(("composition", composition, composition_projection),),
            ),
            composition_projection,
            (export,),
        )


def _page_narrative_projection(scene: SceneState, page: PageState) -> str:
    """Only the scene slice this page actually consumes."""

    return _digest(
        "page-narrative",
        scene.scene_id,
        tuple(panel.beat_ids for panel in page.panels),
    )


def page_slots(
    page: PageState,
    scene: SceneState,
    slots: Mapping[str, ConceptSlotState],
) -> tuple[str, ...]:
    """Names of concept slots this page's verified scene actually consumes."""

    return tuple(name for name in scene.concept_slots if name in slots)


def _crop_consumed(panel: PanelState) -> str:
    return panel.crop_digest or _digest("crop", "contain", panel.panel_id)


def _generation_projection(panel: PanelState) -> str:
    return _digest("generation-projection", panel.prompt_digest, panel.generation_digest)


def _geometry_direction_projection(page: PageState) -> str:
    """Only the direction facts that constrain page geometry."""

    return _digest(
        "geometry-direction",
        page.page_id,
        [(panel.panel_id, panel.beat_ids) for panel in page.panels],
    )


def build_graph(snapshot: RevisionSnapshot) -> DependencyGraph:
    """Build the candidate DAG in stable topological order."""

    scene_by_id = {scene.scene_id: scene for scene in snapshot.scenes}
    slots = {slot.slot: slot for slot in snapshot.concept_slots}
    nodes: list[NodeKey] = []
    inputs: dict[NodeKey, NodeInputs] = {}
    projections: dict[NodeKey, str] = {}

    def record(node: NodeKey, node_inputs: NodeInputs, projection: str, _parents: object) -> None:
        if node in inputs:
            raise StorageError("revision graph contains a duplicate node")
        ordered_links = tuple(
            sorted(node_inputs.ordered_links, key=lambda item: (item[0], item[1]))
        )
        resolved = replace(node_inputs, ordered_links=ordered_links)
        inputs[node] = resolved
        projections[node] = projection
        nodes.append(node)

    for node, node_inputs, projection in _concept_nodes(snapshot):
        record(node, node_inputs, projection, ())
    for node, node_inputs, projection, parents in _scene_nodes(snapshot):
        _require_parents(inputs, parents)
        record(node, node_inputs, projection, parents)
    for node, node_inputs, projection, parents in _page_nodes(snapshot, scene_by_id, slots):
        record(node, node_inputs, projection, parents)

    for node in nodes:
        for _role, parent, _digest_value in inputs[node].ordered_links:
            if parent not in inputs:
                raise StorageError("revision graph edge references a missing node")

    ordered = tuple(sorted(nodes, key=_node_sort_key))
    base = {
        node: StageRef(
            producer_revision_id=snapshot.incremental_revision_id or snapshot.creative_head,
            node=node,
            content_key=content_key(
                namespace_version=_DEPENDENCY_CONTRACT_VERSION,
                project_id=snapshot.project_id,
                chapter_id=snapshot.chapter_id,
                node=node,
                inputs=inputs[node],
            ),
            artifact_id=uuid5(NAMESPACE_URL, f"nemu:revision-node:{node.stage}:{node.scope_id}"),
            digest=_digest("artifact", node.stage, node.scope_id, projections[node]),
            projection_digest=projections[node],
        )
        for node in ordered
    }
    return DependencyGraph(
        project_id=snapshot.project_id,
        chapter_id=snapshot.chapter_id,
        nodes=ordered,
        inputs=inputs,
        refs=base,
        projections=projections,
        pins=snapshot.pins,
    )


def _require_parents(inputs: Mapping[NodeKey, NodeInputs], parents: tuple[NodeKey, ...]) -> None:
    for parent in parents:
        if parent not in inputs:
            raise StorageError("revision graph edge references a missing node")


def plan_revision(
    previous: DependencyGraph | None,
    candidate: RevisionSnapshot,
) -> InvalidationPlan:
    """Compare a verified prior graph with the candidate inventory."""

    graph = build_graph(candidate)
    previous_nodes = set(previous.nodes) if previous is not None else set()
    removed = tuple(sorted(previous_nodes - set(graph.nodes), key=_node_sort_key))
    reasons: dict[NodeKey, str] = {}
    required: list[NodeKey] = []
    reused: list[NodeKey] = []
    added: list[NodeKey] = []

    for node in graph.nodes:
        prior = None if previous is None else previous.refs.get(node)
        current = graph.refs[node]
        if prior is not None and prior.content_key == current.content_key:
            reused.append(node)
            reasons[node] = _DISPOSITION_IDENTICAL
            continue
        if prior is None or previous is None:
            required.append(node)
            added.append(node)
            reasons[node] = _DISPOSITION_ADDED
        elif graph.inputs[node].direct_projection_digest != (
            previous.inputs[node].direct_projection_digest
        ):
            required.append(node)
            reasons[node] = _DISPOSITION_DIRECT
        else:
            required.append(node)
            reasons[node] = _DISPOSITION_INPUT
    for node in removed:
        reasons[node] = _DISPOSITION_REMOVED
    return InvalidationPlan(
        graph=graph,
        required=tuple(sorted(required, key=_node_sort_key)),
        reused=tuple(sorted(reused, key=_node_sort_key)),
        added=tuple(sorted(added, key=_node_sort_key)),
        removed=removed,
        reasons=reasons,
    )


def scope_plan_to_panel(
    plan: InvalidationPlan,
    *,
    page_id: str,
    panel_id: str,
) -> InvalidationPlan:
    """Restrict one review plan to the target panel and its owning page.

    A panel review must not claim unrelated generations or pages as required.
    Nodes outside the target scope stay available as reused inventory.
    """

    page_scope = str(page_id)
    panel_scope = str(panel_id)

    def affected(node: NodeKey) -> bool:
        if node.stage == "generation":
            return node.scope_id == panel_scope
        if node.stage in {"direction", "geometry", "lettering", "composition", "export"}:
            return node.scope_id == page_scope
        return False

    always_required = tuple(
        node
        for node in plan.graph.nodes
        if (node.stage == "generation" and node.scope_id == panel_scope)
        or (node.stage in {"composition", "export"} and node.scope_id == page_scope)
    )
    required = tuple(
        sorted(
            {*(node for node in plan.required if affected(node)), *always_required},
            key=_node_sort_key,
        )
    )
    removed = tuple(node for node in plan.removed if affected(node))
    added = tuple(node for node in plan.added if affected(node))
    reused = tuple(
        sorted(
            set(plan.reused) | (set(plan.graph.nodes) - set(required) - set(removed) - set(added)),
            key=_node_sort_key,
        )
    )
    retained = set(required) | set(reused) | set(removed) | set(added)
    reasons = {node: reason for node, reason in plan.reasons.items() if node in retained}
    return InvalidationPlan(
        graph=plan.graph,
        required=required,
        reused=reused,
        added=added,
        removed=removed,
        reasons=reasons,
    )


def _replace_page(snapshot: RevisionSnapshot, page: PageState) -> RevisionSnapshot:
    pages = tuple(page if item.page_id == page.page_id else item for item in snapshot.pages)
    return replace(
        snapshot,
        pages=pages,
        revision_digest=_digest(
            "snapshot",
            snapshot.source_digest,
            [(item.page_id, item.layout_digest, item.lettering_digest) for item in pages],
            [
                (item.scene_id, item.narrative_digest, item.outgoing_continuity_digest)
                for item in snapshot.scenes
            ],
            [(slot.slot, slot.digest) for slot in snapshot.concept_slots],
        ),
    )


def _replace_panel(
    page: PageState, panel: PanelState, snapshot: RevisionSnapshot
) -> RevisionSnapshot:
    panels = tuple(panel if item.panel_id == panel.panel_id else item for item in page.panels)
    return _replace_page(snapshot, replace(page, panels=panels))


def apply_edit(snapshot: RevisionSnapshot, edit: RevisionEditV1) -> RevisionSnapshot:
    """Apply one typed edit to a copy of the verified snapshot."""

    if isinstance(edit, DialoguePlacementEditV1):
        return _apply_dialogue(snapshot, edit)
    if isinstance(edit, LayoutEditV1):
        return _apply_layout(snapshot, edit)
    if isinstance(edit, PanelRegenerationEditV1):
        return _apply_panel_regeneration(snapshot, edit)
    if isinstance(edit, StoryBeatEditV1):
        return _apply_story_beat(snapshot, edit)
    if isinstance(edit, ArtistPaintEditV1):
        return _apply_artist_paint(snapshot, edit)
    raise InvalidDataError("revision edit is unsupported")


def _page(snapshot: RevisionSnapshot, page_id: UUID) -> PageState:
    for page in snapshot.pages:
        if page.page_id == str(page_id):
            return page
    raise InvalidDataError("revision edit page is not in scope")


def _panel(page: PageState, panel_id: UUID) -> PanelState:
    for panel in page.panels:
        if panel.panel_id == str(panel_id):
            return panel
    raise InvalidDataError("revision edit panel is not in scope")


def _apply_dialogue(snapshot: RevisionSnapshot, edit: DialoguePlacementEditV1) -> RevisionSnapshot:
    page = _page(snapshot, edit.page_id)
    _panel(page, edit.panel_id)
    lettering = _digest(
        "lettering",
        page.lettering_digest,
        str(edit.text_id),
        edit.box.model_dump(mode="json"),
        edit.anchor,
    )
    return _replace_page(snapshot, replace(page, lettering_digest=lettering))


def _apply_layout(snapshot: RevisionSnapshot, edit: LayoutEditV1) -> RevisionSnapshot:
    page = _page(snapshot, edit.page_id)
    crops = {str(crop.panel_id): crop for crop in edit.crops}
    missing = set(crops) - {panel.panel_id for panel in page.panels}
    if missing:
        raise InvalidDataError("revision crop references a foreign panel")
    panels: list[PanelState] = []
    for panel in page.panels:
        crop = crops.get(panel.panel_id)
        if crop is None:
            panels.append(panel)
            continue
        crop_digest = _digest("crop", crop.edges.model_dump(mode="json"))
        if crop_digest == panel.crop_digest:
            panels.append(panel)
            continue
        panels.append(
            replace(
                panel,
                crop_digest=crop_digest,
                generation_digest=None,
                prompt_digest=_digest(panel.prompt_digest, crop_digest),
            )
        )
    layout = _digest(
        "layout",
        edit.template_id,
        [(panel.panel_id, panel.crop_digest) for panel in panels],
    )
    lettering = _digest("lettering", page.lettering_digest, layout)
    return _replace_page(
        snapshot,
        replace(
            page,
            template_id=edit.template_id,
            layout_digest=layout,
            lettering_digest=lettering,
            panels=tuple(panels),
        ),
    )


def _apply_panel_regeneration(
    snapshot: RevisionSnapshot, edit: PanelRegenerationEditV1
) -> RevisionSnapshot:
    page = _page(snapshot, edit.page_id)
    panel = _panel(page, edit.panel_id)
    overrides = [(override.field, override.value) for override in edit.overrides]
    prompt = _digest(
        "prompt",
        panel.prompt_digest,
        overrides,
        edit.seed,
    )
    updated = replace(panel, prompt_digest=prompt, generation_digest=None)
    return _replace_panel(page, updated, snapshot)


def _apply_story_beat(snapshot: RevisionSnapshot, edit: StoryBeatEditV1) -> RevisionSnapshot:
    scene = next((item for item in snapshot.scenes if item.scene_id == edit.scene_id), None)
    if scene is None:
        raise InvalidDataError("revision beat scene is not in scope")
    if edit.emphasis is not None:
        beat_ids = scene.beat_ids
        narrative = _digest("narrative", scene.narrative_digest, edit.beat_id, edit.emphasis)
        outgoing = scene.outgoing_continuity_digest
        changed_beats = {edit.beat_id}
    else:
        beat_ids = tuple(entry.beat_id for entry in edit.partition)
        narrative = _digest(
            "narrative",
            scene.narrative_digest,
            [(entry.beat_id, entry.event_ids, entry.emphasis) for entry in edit.partition],
        )
        outgoing = _digest("continuity", scene.outgoing_continuity_digest, narrative)
        changed_beats = set(beat_ids)
    updated_scene = replace(
        scene,
        beat_ids=beat_ids,
        narrative_digest=narrative,
        outgoing_continuity_digest=outgoing,
    )
    scene_index = next(
        index for index, item in enumerate(snapshot.scenes) if item.scene_id == scene.scene_id
    )
    scenes_list: list[SceneState] = list(snapshot.scenes[: scene_index + 1])
    scenes_list[scene_index] = updated_scene
    forward_digest = outgoing
    for item in snapshot.scenes[scene_index + 1 :]:
        # A changed outgoing state is the next scene's verified incoming state.
        # Stop as soon as the fold converges so unaffected suffixes stay reused.
        if item.incoming_continuity_digest == forward_digest:
            break
        forwarded = replace(item, incoming_continuity_digest=forward_digest)
        scenes_list.append(forwarded)
        forward_digest = forwarded.outgoing_continuity_digest
    consumed = len(scenes_list)
    if consumed <= len(snapshot.scenes):
        scenes_list.extend(snapshot.scenes[consumed:])
    scenes = tuple(scenes_list)
    pages: list[PageState] = []
    for page in snapshot.pages:
        if page.scene_id != scene.scene_id:
            pages.append(page)
            continue
        panels = tuple(
            _beat_panel(panel, changed_beats, narrative, edit.beat_id, edit.emphasis)
            for panel in page.panels
        )
        pages.append(replace(page, panels=panels))
    return replace(snapshot, scenes=scenes, pages=tuple(pages))


def _beat_panel(
    panel: PanelState,
    changed_beats: set[str],
    narrative: str,
    beat_id: str,
    emphasis: str | None,
) -> PanelState:
    if not changed_beats.intersection(panel.beat_ids):
        return panel
    direction = _digest(panel.direction_digest, beat_id, emphasis, narrative)
    return replace(
        panel,
        direction_digest=direction,
        prompt_digest=_digest(panel.prompt_digest, direction),
        generation_digest=None,
    )


def _apply_artist_paint(snapshot: RevisionSnapshot, edit: ArtistPaintEditV1) -> RevisionSnapshot:
    page = _page(snapshot, edit.page_id)
    if edit.scope == "page":
        return _replace_page(snapshot, replace(page, overlay_digest=edit.png_sha256))
    if edit.panel_id is None:
        raise InvalidDataError("revision paint panel is missing")
    panel = _panel(page, edit.panel_id)
    updated = replace(panel, overlay_digest=edit.png_sha256)
    return _replace_panel(page, updated, snapshot)


def apply_concept_change(
    snapshot: RevisionSnapshot, slot: str, *, version: str, digest: str
) -> RevisionSnapshot:
    """Model one approved concept-slot change and only its consumers."""

    if not any(item.slot == slot for item in snapshot.concept_slots):
        raise InvalidDataError("revision concept slot is not in scope")
    slots = tuple(
        replace(item, version=version, digest=digest) if item.slot == slot else item
        for item in snapshot.concept_slots
    )
    consumers = {item.slot: set(item.consumers) for item in slots if item.slot == slot}
    pages: list[PageState] = []
    for page in snapshot.pages:
        if not consumers.get(slot) or page.page_id not in consumers[slot]:
            pages.append(page)
            continue
        panels = tuple(
            replace(
                panel,
                direction_digest=_digest(panel.direction_digest, slot, digest),
                generation_digest=None,
            )
            for panel in page.panels
        )
        pages.append(replace(page, panels=panels))
    return replace(snapshot, concept_slots=slots, pages=tuple(pages))


__all__ = [
    "DependencyGraph",
    "InvalidationPlan",
    "NodeInputs",
    "NodeKey",
    "PageState",
    "PanelState",
    "RevisionSnapshot",
    "STAGE_ORDER",
    "SceneState",
    "StageRef",
    "apply_concept_change",
    "apply_edit",
    "build_graph",
    "content_key",
    "node_label",
    "plan_revision",
    "scope_plan_to_panel",
    "snapshot_from_payload",
    "snapshot_payload",
]
