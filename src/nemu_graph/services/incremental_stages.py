"""Scoped review materialization for offline and fixture-backed runs.

The materializer is transport-neutral. It consumes an already verified semantic
snapshot, applies exactly one typed edit, plans the smallest affected node set,
and seals an immutable candidate preview through the review store port.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from nemu_graph.domain.incremental_review import (
    ArtistPaintEditV1,
    CandidateManifestV1,
    CandidateMemberV1,
    GenerationRequirementV1,
    OverlaySnapshotV1,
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


def _member(member_id: str, kind: str, data: bytes) -> CandidateMemberV1:
    return CandidateMemberV1(
        member_id=member_id,
        kind=kind,  # type: ignore[arg-type]
        sha256=_sha(data),
        size_bytes=len(data),
        media_type="application/json" if kind == "json" else "image/png",
    )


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
    ) -> None:
        if render_policy not in {"fixture", "deferred"}:
            raise InvalidDataError("render policy is unsupported")
        self._baseline = baseline
        self._target = target
        self._baseline_digest = baseline_digest
        self._overlay_bytes = dict(overlay_bytes or {})
        self._render_policy = render_policy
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
                overlays = tuple(
                    item for item in overlays if item.slot != overlay.slot
                ) + (overlay,)
            snapshot = apply_edit(snapshot, edit)
        previous_graph = None if previous is None else previous.plan.graph
        plan = plan_revision(previous_graph, snapshot)
        requirement = None
        if self._render_policy == "deferred":
            required_generation = [
                node for node in plan.required if node.stage == "generation"
            ]
            if required_generation:
                effect = hashlib.sha256(
                    f"{run.run_id}:{round}:{required_generation[0].scope_id}".encode()
                ).hexdigest()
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
                        f"nemu:review-draft:{run.run_id}:{round}:"
                        f"{required_generation[0].scope_id}",
                    ),
                    binding=_json_member(
                        {
                            "run_id": str(run.run_id),
                            "round": round,
                            "creative_head": str(run.creative_head),
                            "accepted_parent": (
                                None
                                if run.accepted_parent is None
                                else str(run.accepted_parent)
                            ),
                            "node": node_label(required_generation[0]),
                            "content_key": plan.graph.refs[
                                required_generation[0]
                            ].content_key,
                        }
                    ).decode("utf-8"),
                    status="waiting",
                )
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
        manifest = CandidateManifestV1(
            candidate_id=candidate_id,
            run_id=run.run_id,
            round=round,
            project_id=run.project_id,
            chapter_id=run.chapter_id,
            creative_head=run.creative_head,
            accepted_parent=run.accepted_parent,
            materialization_parent=(
                None if previous is None else previous.manifest.candidate_id
            ),
            baseline_digest=self._baseline_digest,
            target_kind=self._target.kind,
            target_digest=_sha(
                _json_member(self._target.model_dump(mode="json"))
            ),
            required_nodes=tuple(node_label(node) for node in plan.required),
            reused_nodes=tuple(node_label(node) for node in plan.reused),
            removed_nodes=tuple(node_label(node) for node in plan.removed),
            members=tuple(member_records),
            overlays=overlays,
            preview_member_id="preview",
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
            artifact_id=uuid5(
                NAMESPACE_URL, f"nemu:review-overlay:{edit.png_sha256}"
            ),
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
    "candidate_from_store",
]
