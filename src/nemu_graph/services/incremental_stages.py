"""Scoped review materialization for offline and fixture-backed runs.

The materializer is transport-neutral. It consumes an already verified semantic
snapshot, applies exactly one typed edit, plans the smallest affected node set,
and seals an immutable candidate preview through the review store port.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    CandidateManifestV1,
    CandidateMemberV1,
    GenerationRequirementV1,
    OverlaySnapshotV1,
    PanelReviewTargetV1,
    ReviewRunRecordV1,
    ReviewTargetV1,
    RevisionEditV1,
    review_digest,
)
from nemu_graph.errors import InvalidDataError
from nemu_graph.services.revision_dependencies import (
    InvalidationPlan,
    RevisionSnapshot,
    apply_edit,
    build_graph,
    node_label,
    plan_revision,
    scope_plan_to_panel,
    snapshot_from_payload,
    snapshot_payload,
)


@dataclass(frozen=True)
class PreparedCandidate:
    """One in-memory candidate before its immutable seal is published."""

    manifest: CandidateManifestV1
    members: Mapping[str, bytes]
    snapshot: RevisionSnapshot
    plan: InvalidationPlan
    overlays: tuple[OverlaySnapshotV1, ...]
    requirement: GenerationRequirementV1 | None = None

    @property
    def digest(self) -> str:
        return review_digest(self.manifest)


@dataclass(frozen=True)
class StageExecutionResult:
    """A rebuilt snapshot plus an optional verified preview raster."""

    snapshot: RevisionSnapshot
    preview_png: bytes | None = None


StageExecutor = Callable[
    [ReviewRunRecordV1, int, RevisionSnapshot, RevisionEditV1],
    RevisionSnapshot | StageExecutionResult,
]


class ReviewMaterializer(Protocol):
    """Build a candidate for one round from a verified parent."""

    def prepare(
        self,
        run: ReviewRunRecordV1,
        round: int,
        previous: PreparedCandidate | None,
        edit: RevisionEditV1 | None,
    ) -> PreparedCandidate: ...

    def reconcile(self, requirement: GenerationRequirementV1) -> str | None: ...


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_member(payload: dict[str, object]) -> bytes:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _with_generation_digest(
    snapshot: RevisionSnapshot, panel_id: str, digest: str
) -> RevisionSnapshot:
    pages = []
    for page in snapshot.pages:
        panels = tuple(
            replace(panel, generation_digest=digest) if panel.panel_id == panel_id else panel
            for panel in page.panels
        )
        pages.append(replace(page, panels=panels))
    return replace(
        snapshot,
        pages=tuple(pages),
        revision_digest=_sha(f"{snapshot.revision_digest}:{panel_id}:{digest}".encode()),
    )


def _member(member_id: str, kind: str, data: bytes) -> CandidateMemberV1:
    return CandidateMemberV1(
        member_id=member_id,
        kind=kind,  # type: ignore[arg-type]
        sha256=_sha(data),
        size_bytes=len(data),
        media_type="application/json" if kind == "json" else "image/png",
    )


def _delivery_selection(
    *,
    previous: PreparedCandidate | None,
    snapshot: RevisionSnapshot,
    requirement: GenerationRequirementV1 | None,
    rendered_digest: str | None,
) -> bytes | None:
    """Pin the verified baseline plus accepted panel draft choices for export."""

    baseline_export_id = next(
        (item.split(":", 1)[1] for item in snapshot.pins if item.startswith("export:")),
        None,
    )
    if baseline_export_id is None:
        return None
    payload: dict[str, object] = {
        "schema_version": 1,
        "baseline_export_id": baseline_export_id,
        "baseline_structural_manifest_id": next(
            (item.split(":", 1)[1] for item in snapshot.pins if item.startswith("structural:")),
            None,
        ),
        "changed": [],
    }
    changed_entries: list[object] = []
    if previous is not None and "delivery-selection" in previous.members:
        try:
            inherited = json.loads(previous.members["delivery-selection"])
        except (TypeError, ValueError):
            raise InvalidDataError("inherited delivery selection is invalid") from None
        if isinstance(inherited, dict) and isinstance(inherited.get("changed"), list):
            payload["baseline_export_id"] = inherited.get("baseline_export_id", baseline_export_id)
            payload["baseline_structural_manifest_id"] = inherited.get(
                "baseline_structural_manifest_id", payload["baseline_structural_manifest_id"]
            )
            changed_entries = list(inherited["changed"])
    if requirement is not None and rendered_digest is not None:
        try:
            binding = json.loads(requirement.binding)
        except (TypeError, ValueError):
            raise InvalidDataError("render requirement binding is invalid") from None
        if not isinstance(binding, dict):
            raise InvalidDataError("render requirement binding is invalid")
        panel_id = binding.get("panel_id")
        page_number = binding.get("page_number")
        if not isinstance(panel_id, str) or not isinstance(page_number, int):
            raise InvalidDataError("render requirement scope is invalid")
        page_id = next(
            (
                page.page_id
                for page in snapshot.pages
                if page.page_number == page_number
                and any(panel.panel_id == panel_id for panel in page.panels)
            ),
            None,
        )
        if page_id is None:
            raise InvalidDataError("render requirement page is not in the snapshot")
        changed_entries = [
            item
            for item in changed_entries
            if not (
                isinstance(item, dict)
                and item.get("page_id") == page_id
                and item.get("panel_id") == panel_id
            )
        ]
        changed_entries.append(
            {
                "page_id": page_id,
                "panel_id": panel_id,
                "requirement_id": str(requirement.requirement_id),
                "draft_id": str(requirement.draft_id),
                "render_manifest_id": None,
                "media_id": rendered_digest,
                "media_sha256": rendered_digest,
            }
        )
    payload["changed"] = changed_entries
    return _json_member(payload)


class DeterministicReviewMaterializer:
    """Fixture-backed materializer that never calls a provider.

    A ``deferred_render`` policy records one bounded external generation
    requirement for required generation nodes instead of fabricating media.
    """

    def __init__(
        self,
        *,
        baseline: RevisionSnapshot,
        target: ReviewTargetV1,
        baseline_digest: str,
        overlay_bytes: Mapping[str, bytes] | None = None,
        render_policy: str = "fixture",
        stage_executor: StageExecutor | None = None,
        preview_loader: Callable[[ReviewTargetV1], bytes | None] | None = None,
        published_media: Callable[[UUID], tuple[str, bytes] | None] | None = None,
    ) -> None:
        if render_policy not in {"fixture", "deferred"}:
            raise InvalidDataError("render policy is unsupported")
        self._baseline = baseline
        self._target = target
        self._baseline_digest = baseline_digest
        self._overlay_bytes = dict(overlay_bytes or {})
        self._render_policy = render_policy
        self._stage_executor = stage_executor
        self._preview_loader = preview_loader
        self._published_media = published_media
        self._published: dict[UUID, str] = {}

    @property
    def target(self) -> ReviewTargetV1:
        return self._target

    def prepare(
        self,
        run: ReviewRunRecordV1,
        round: int,
        previous: PreparedCandidate | None,
        edit: RevisionEditV1 | None,
    ) -> PreparedCandidate:
        if round > 0 and edit is None:
            raise InvalidDataError("a later round requires one typed edit")
        if round == 0 and edit is not None:
            raise InvalidDataError("the first round cannot apply an edit")
        snapshot = self._baseline if previous is None else previous.snapshot
        overlays = () if previous is None else previous.overlays
        if edit is not None:
            if isinstance(edit, ArtistPaintEditV1):
                overlay = self._overlay(edit)
                overlays = tuple(item for item in overlays if item.slot != overlay.slot) + (
                    overlay,
                )
            staged_preview: bytes | None = None
            if self._stage_executor is not None and not isinstance(edit, ArtistPaintEditV1):
                executed = self._stage_executor(run, round, snapshot, edit)
                if isinstance(executed, StageExecutionResult):
                    snapshot = executed.snapshot
                    staged_preview = executed.preview_png
                else:
                    snapshot = executed
            else:
                snapshot = apply_edit(snapshot, edit)
        else:
            staged_preview = None
        previous_graph = None if previous is None else previous.plan.graph
        plan = plan_revision(previous_graph, snapshot)
        if isinstance(self._target, PanelReviewTargetV1):
            plan = scope_plan_to_panel(
                plan,
                page_id=str(self._target.page_id),
                panel_id=str(self._target.panel_id),
            )
        requirement = None
        rendered_png: bytes | None = None
        rendered_digest: str | None = None
        if self._render_policy == "deferred":
            required_generation = [node for node in plan.required if node.stage == "generation"]
            if required_generation:
                panel_scope = required_generation[0].scope_id
                page_number = next(
                    (
                        page.page_number
                        for page in snapshot.pages
                        if any(panel.panel_id == panel_scope for panel in page.panels)
                    ),
                    None,
                )
                effect = hashlib.sha256(f"{run.run_id}:{round}:{panel_scope}".encode()).hexdigest()
                requirement = GenerationRequirementV1(
                    requirement_id=uuid5(
                        NAMESPACE_URL,
                        f"nemu:review-render:{run.run_id}:{round}:"
                        f"{required_generation[0].scope_id}",
                    ),
                    run_id=run.run_id,
                    round=round,
                    effect_key=effect,
                    panel_scope=required_generation[0].scope_id,
                    draft_id=uuid5(
                        NAMESPACE_URL,
                        f"nemu:review-draft:{run.run_id}:{round}:{required_generation[0].scope_id}",
                    ),
                    binding=_json_member(
                        {
                            "run_id": str(run.run_id),
                            "round": round,
                            "creative_head": str(run.creative_head),
                            "accepted_parent": (
                                None if run.accepted_parent is None else str(run.accepted_parent)
                            ),
                            "node": node_label(required_generation[0]),
                            "content_key": plan.graph.refs[required_generation[0]].content_key,
                            "page_number": page_number,
                            "panel_id": panel_scope,
                            "direction_id": next(
                                (
                                    item.split(":", 1)[1]
                                    for item in snapshot.pins
                                    if item.startswith("direction:")
                                ),
                                None,
                            ),
                            "structural_manifest_id": next(
                                (
                                    item.split(":", 1)[1]
                                    for item in snapshot.pins
                                    if item.startswith("structural:")
                                ),
                                None,
                            ),
                            "render": (
                                None if run.render is None else run.render.model_dump(mode="json")
                            ),
                        }
                    ).decode("utf-8"),
                    status="waiting",
                )
                if self._published_media is not None:
                    published = self._published_media(requirement.requirement_id)
                    if published is not None:
                        rendered_digest, rendered_png = published
        if rendered_digest is not None and requirement is not None:
            snapshot = _with_generation_digest(snapshot, requirement.panel_scope, rendered_digest)
            plan = plan_revision(previous_graph, snapshot)
        snapshot_payload_bytes = _json_member(snapshot_payload(snapshot))
        preview_payload = _json_member(
            {
                "schema_version": 1,
                "run_id": str(run.run_id),
                "round": round,
                "target": self._target.model_dump(mode="json"),
                "candidate_digest": snapshot.revision_digest,
                "required": [node_label(node) for node in plan.required],
                "reused": [node_label(node) for node in plan.reused],
                "removed": [node_label(node) for node in plan.removed],
                "render_requirement": (
                    None if requirement is None else str(requirement.requirement_id)
                ),
                "overlays": [overlay.model_dump(mode="json") for overlay in overlays],
            }
        )
        candidate_id = uuid5(
            NAMESPACE_URL,
            f"nemu:review-candidate:{run.run_id}:{round}:{snapshot.revision_digest}",
        )
        members: dict[str, bytes] = {
            "preview": preview_payload,
            "snapshot": snapshot_payload_bytes,
        }
        member_records = [
            _member("preview", "preview", preview_payload),
            _member("snapshot", "json", snapshot_payload_bytes),
        ]
        preview_member_id = "preview"
        if round == 0 and self._preview_loader is not None:
            page_png = self._preview_loader(self._target)
            if page_png is not None:
                members["page"] = page_png
                member_records.append(_member("page", "png", page_png))
                preview_member_id = "page"
        elif staged_preview is not None:
            members["page"] = staged_preview
            member_records.append(_member("page", "png", staged_preview))
            preview_member_id = "page"
        if rendered_png is not None and requirement is not None:
            member_id = f"draft:{requirement.panel_scope}"
            members[member_id] = rendered_png
            member_records.append(_member(member_id, "png", rendered_png))
            if preview_member_id == "preview":
                preview_member_id = member_id
        for overlay in overlays:
            data = self._overlay_bytes.get(overlay.slot)
            if data is None and previous is not None:
                data = previous.members.get(f"overlay:{overlay.slot}")
            if data is None:
                raise InvalidDataError("inherited overlay bytes are missing")
            if _sha(data) != overlay.sha256:
                raise InvalidDataError("inherited overlay digest is invalid")
            member_id = f"overlay:{overlay.slot}"
            members[member_id] = data
            member_records.append(_member(member_id, "png", data))
        delivery = _delivery_selection(
            previous=previous,
            snapshot=snapshot,
            requirement=requirement,
            rendered_digest=rendered_digest,
        )
        if delivery is not None:
            members["delivery-selection"] = delivery
            member_records.append(_member("delivery-selection", "json", delivery))
        manifest = CandidateManifestV1(
            candidate_id=candidate_id,
            run_id=run.run_id,
            round=round,
            project_id=run.project_id,
            chapter_id=run.chapter_id,
            creative_head=run.creative_head,
            accepted_parent=run.accepted_parent,
            materialization_parent=(None if previous is None else previous.manifest.candidate_id),
            baseline_digest=self._baseline_digest,
            target_kind=self._target.kind,
            target_digest=_sha(_json_member(self._target.model_dump(mode="json"))),
            required_nodes=tuple(node_label(node) for node in plan.required),
            reused_nodes=tuple(node_label(node) for node in plan.reused),
            removed_nodes=tuple(node_label(node) for node in plan.removed),
            members=tuple(member_records),
            overlays=overlays,
            preview_member_id=preview_member_id,
        )
        return PreparedCandidate(
            manifest=manifest,
            members=members,
            snapshot=snapshot,
            plan=plan,
            overlays=overlays,
            requirement=requirement,
        )

    def _overlay(self, edit: ArtistPaintEditV1) -> OverlaySnapshotV1:
        data = self._overlay_bytes.get(edit.page_slot)
        if data is None:
            raise InvalidDataError("artist overlay snapshot is missing")
        if _sha(data) != edit.png_sha256:
            raise InvalidDataError("artist overlay digest is invalid")
        return OverlaySnapshotV1(
            slot=edit.page_slot,
            scope=edit.scope,
            page_id=edit.page_id,
            panel_id=edit.panel_id,
            owner="artist",
            artifact_id=uuid5(NAMESPACE_URL, f"nemu:review-overlay:{edit.png_sha256}"),
            sha256=edit.png_sha256,
            artist_save_id=edit.artist_save_id,
            artist_layer_tag=edit.artist_layer_tag,
        )

    def reconcile(self, requirement: GenerationRequirementV1) -> str | None:
        return self._published.get(requirement.requirement_id)

    def publish_requirement(self, requirement: GenerationRequirementV1, digest: str) -> None:
        """Fixture-only completion of one explicit render requirement."""

        self._published[requirement.requirement_id] = digest


def candidate_from_store(
    manifest: CandidateManifestV1, members: Mapping[str, bytes]
) -> PreparedCandidate:
    """Reconstruct a candidate from sealed store members."""

    snapshot_data = members.get("snapshot")
    if snapshot_data is None:
        raise InvalidDataError("candidate snapshot member is missing")
    try:
        payload = json.loads(snapshot_data)
    except (TypeError, ValueError):
        raise InvalidDataError("candidate snapshot is invalid") from None
    if not isinstance(payload, dict):
        raise InvalidDataError("candidate snapshot is invalid")
    snapshot = snapshot_from_payload(payload)
    graph = build_graph(snapshot)
    plan = InvalidationPlan(
        graph=graph,
        required=tuple(graph.nodes),
        reused=(),
        added=(),
        removed=(),
        reasons={},
    )
    return PreparedCandidate(
        manifest=manifest,
        members=members,
        snapshot=snapshot,
        plan=plan,
        overlays=manifest.overlays,
    )


__all__ = [
    "DeterministicReviewMaterializer",
    "PreparedCandidate",
    "ReviewMaterializer",
    "StageExecutionResult",
    "StageExecutor",
    "candidate_from_store",
]
