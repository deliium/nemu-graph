"""Opt-in LangGraph for durable human review and incremental revision."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from nemu_graph.domain.incremental_review import (
    DecisionRecordV1,
    ReviewRunRecordV1,
    RevisionEditV1,
    StageReceiptV1,
)
from nemu_graph.errors import StorageError, WorkflowConflictError
from nemu_graph.services.incremental_stages import (
    PreparedCandidate,
    ReviewMaterializer,
    candidate_from_store,
)
from nemu_graph.services.ports import RevisionReviewStore
from nemu_graph.services.revision_dependencies import NodeKey, node_label

_LOGGER = logging.getLogger("nemu_graph.workflows.incremental_review")

INCREMENTAL_REVIEW_STATE_VERSION = 1
ReviewStatus = Literal["running", "interrupted", "completed", "rejected", "failed"]


class IncrementalReviewState(TypedDict, total=False):
    """Checkpoint state: identifiers, statuses, and bounded node labels only."""

    schema_version: int
    run_id: str
    round: int
    review_id: str
    candidate_id: str
    candidate_digest: str
    status: ReviewStatus
    outcome: str | None
    error_code: str | None
    decision_id: str | None
    required_nodes: list[str]
    reused_nodes: list[str]
    removed_nodes: list[str]
    render_requirement_id: str | None


@dataclass(frozen=True, slots=True)
class IncrementalReviewDeps:
    run: ReviewRunRecordV1
    store: RevisionReviewStore
    materializer: ReviewMaterializer


def initial_review_state(run: ReviewRunRecordV1) -> IncrementalReviewState:
    return IncrementalReviewState(
        schema_version=INCREMENTAL_REVIEW_STATE_VERSION,
        run_id=str(run.run_id),
        round=0,
        review_id=_review_id(run.run_id, 0),
        status="running",
        outcome=None,
        error_code=None,
        decision_id=None,
        required_nodes=[],
        reused_nodes=[],
        removed_nodes=[],
        render_requirement_id=None,
    )


def _updated(state: IncrementalReviewState, **values: object) -> IncrementalReviewState:
    payload = dict(state)
    payload.update(values)
    return cast(IncrementalReviewState, payload)


class _ReviewNodes:
    def __init__(self, deps: IncrementalReviewDeps) -> None:
        self.run = deps.run
        self.store = deps.store
        self.materializer = deps.materializer

    def _previous(self, round: int) -> PreparedCandidate | None:
        if round == 0:
            if self.run.accepted_parent is None:
                return None
            candidate = self.store.get_candidate(self.run.accepted_parent)
            if candidate is None:
                raise StorageError("accepted review predecessor candidate is missing")
        else:
            prior = self.store.get_round(self.run.run_id, round - 1)
            if prior is None:
                raise StorageError("review predecessor round is missing")
            candidate = self.store.get_candidate(prior.candidate_id)
            if candidate is None:
                raise StorageError("review predecessor candidate is missing")
        manifest, _ = candidate
        members = {
            member.member_id: self.store.read_member(manifest.candidate_id, member.member_id)
            for member in manifest.members
        }
        return candidate_from_store(manifest, members)

    def _edit(self, round: int) -> RevisionEditV1 | None:
        if round == 0:
            return None
        record = self.store.find_round_decision(self.run.run_id, round - 1)
        if (
            record is None
            or record.outcome != "applied"
            or record.action != "revise"
            or record.edit is None
        ):
            raise StorageError("review revision intent is missing")
        return record.edit

    def _seal(
        self, prepared: PreparedCandidate, state: IncrementalReviewState
    ) -> IncrementalReviewState:
        manifest = prepared.manifest
        self.store.put_candidate(manifest, prepared.members)
        self.store.start_round(
            run_id=self.run.run_id,
            round=state["round"],
            review_id=UUID(state["review_id"]),
            candidate_id=manifest.candidate_id,
            candidate_digest=prepared.digest,
            materialization_parent=manifest.materialization_parent,
            accepted_parent=manifest.accepted_parent,
        )
        for node in prepared.plan.required:
            self.store.record_stage(
                _stage_receipt(self.run, state["round"], node, "required", prepared)
            )
        for node in prepared.plan.reused:
            self.store.record_stage(
                _stage_receipt(self.run, state["round"], node, "reused", prepared)
            )
        return _updated(
            state,
            candidate_id=str(manifest.candidate_id),
            candidate_digest=prepared.digest,
            required_nodes=[node_label(node) for node in prepared.plan.required],
            reused_nodes=[node_label(node) for node in prepared.plan.reused],
            removed_nodes=[node_label(node) for node in prepared.plan.removed],
            render_requirement_id=None,
            status="running",
        )

    def _build(self, state: IncrementalReviewState) -> PreparedCandidate:
        round = state["round"]
        previous = self._previous(round)
        edit = self._edit(round)
        return self.materializer.prepare(self.run, round, previous, edit)

    def prepare(self, state: IncrementalReviewState) -> IncrementalReviewState:
        prepared = self._build(state)
        requirement = prepared.requirement
        if requirement is not None:
            stored = self.store.get_requirement(requirement.requirement_id)
            if stored is None:
                self.store.record_requirement(requirement)
                stored = requirement
            if stored.status == "waiting":
                _LOGGER.info(
                    "review render required",
                    extra={
                        "event": "revision_render_required",
                        "run_id": str(self.run.run_id),
                        "stage": "generation",
                        "entity_id": requirement.requirement_id,
                    },
                )
                return _updated(
                    state,
                    status="interrupted",
                    render_requirement_id=str(requirement.requirement_id),
                    candidate_id=str(prepared.manifest.candidate_id),
                    candidate_digest=prepared.digest,
                )
            if stored.status in {"failed", "cancelled", "stale"}:
                code = "retry_exhausted" if stored.status == "failed" else "workflow_conflict"
                return _updated(
                    state,
                    status="failed" if stored.status == "failed" else "rejected",
                    outcome="failed",
                    error_code=code,
                )
        return _updated(
            state,
            candidate_id=str(prepared.manifest.candidate_id),
            candidate_digest=prepared.digest,
            required_nodes=[node_label(node) for node in prepared.plan.required],
            reused_nodes=[node_label(node) for node in prepared.plan.reused],
            removed_nodes=[node_label(node) for node in prepared.plan.removed],
            status="running",
        )

    def materialize(self, state: IncrementalReviewState) -> IncrementalReviewState:
        if state.get("status") != "running":
            return state
        candidate_id = state.get("candidate_id")
        if candidate_id is None:
            raise StorageError("review candidate is missing")
        if self.store.get_candidate(UUID(candidate_id)) is None:
            prepared = self._build(state)
            if prepared.manifest.candidate_id != UUID(candidate_id):
                raise StorageError("review candidate identity changed")
            sealed = self._seal(prepared, state)
            stored_round = self.store.get_round(self.run.run_id, state["round"])
            if stored_round is not None and stored_round.status == "prepared":
                self.store.close_round(self.run.run_id, state["round"], "reviewing")
            return sealed
        return state

    def preview_ready(self, state: IncrementalReviewState) -> IncrementalReviewState:
        candidate_id = state.get("candidate_id")
        if candidate_id is None:
            raise StorageError("review candidate is missing")
        if self.store.get_candidate(UUID(candidate_id)) is None:
            raise StorageError("review candidate preview is missing")
        return state

    def review(self, state: IncrementalReviewState) -> IncrementalReviewState:
        if state.get("candidate_id") is None:
            raise StorageError("review candidate is missing")
        value = interrupt(
            {
                "kind": "revision_review",
                "review_id": state["review_id"],
                "round": state["round"],
                "candidate_id": state["candidate_id"],
                "candidate_digest": state["candidate_digest"],
            }
        )
        if not isinstance(value, dict) or set(value) != {"decision_id"}:
            raise StorageError("review resume payload is invalid")
        decision_id = UUID(str(value["decision_id"]))
        record = self.store.get_decision(decision_id)
        if record is None or (record.run_id, record.round) != (
            self.run.run_id,
            state["round"],
        ):
            raise StorageError("review decision does not match the checkpoint")
        return _updated(state, decision_id=str(decision_id))

    def apply_decision(self, state: IncrementalReviewState) -> IncrementalReviewState:
        decision_id = state.get("decision_id")
        if decision_id is None:
            raise StorageError("review decision is missing")
        record = self.store.get_decision(UUID(decision_id))
        if record is None:
            raise StorageError("review decision is missing")
        if record.outcome == "applied":
            return self._settle(record, state)
        try:
            if record.action == "revise":
                self.store.record_outcome(record.decision_id, "applied")
                self.store.close_round(self.run.run_id, record.round, "superseded")
                return _updated(
                    state,
                    round=record.round + 1,
                    review_id=_review_id(self.run.run_id, record.round + 1),
                    status="running",
                    decision_id=None,
                    candidate_id=None,
                    candidate_digest=None,
                    required_nodes=[],
                    reused_nodes=[],
                    removed_nodes=[],
                )
            if record.action == "reject":
                self.store.reject(record)
                return _updated(
                    state,
                    status="rejected",
                    outcome="rejected",
                    decision_id=str(record.decision_id),
                )
            candidate = self.store.get_candidate(record.candidate_id)
            if candidate is None:
                raise StorageError("review candidate is missing")
            manifest, _ = candidate
            self.store.accept(record, manifest)
        except WorkflowConflictError:
            self.store.record_outcome(record.decision_id, "conflict")
            _LOGGER.warning(
                "review write conflict",
                extra={
                    "event": "revision_write_conflict",
                    "run_id": str(self.run.run_id),
                    "revision_id": str(record.candidate_id),
                    "error_code": "workflow_conflict",
                },
            )
            return _updated(
                state,
                status="failed",
                outcome="failed",
                error_code="workflow_conflict",
                decision_id=str(record.decision_id),
            )
        stored = self.store.get_decision(record.decision_id)
        return self._settle(stored if stored is not None else record, state)

    def _settle(
        self, record: DecisionRecordV1, state: IncrementalReviewState
    ) -> IncrementalReviewState:
        if record.action == "approve":
            return _updated(
                state,
                status="completed",
                outcome="completed",
                decision_id=str(record.decision_id),
            )
        if record.action == "reject":
            return _updated(
                state,
                status="rejected",
                outcome="rejected",
                decision_id=str(record.decision_id),
            )
        return _updated(
            state,
            round=record.round + 1,
            review_id=_review_id(self.run.run_id, record.round + 1),
            status="running",
            decision_id=None,
            candidate_id=None,
            candidate_digest=None,
            required_nodes=[],
            reused_nodes=[],
            removed_nodes=[],
        )


def _stage_receipt(
    run: ReviewRunRecordV1,
    round: int,
    node: NodeKey,
    disposition: str,
    prepared: PreparedCandidate,
) -> StageReceiptV1:
    ref = prepared.plan.graph.refs[node]
    return StageReceiptV1(
        run_id=run.run_id,
        round=round,
        node_stage=node.stage,
        node_scope=node.scope_id,
        content_key=ref.content_key,
        artifact_id=ref.artifact_id,
        digest=ref.digest,
        disposition=cast(Any, disposition),
    )


def _review_id(run_id: UUID, round: int) -> str:
    from uuid import NAMESPACE_URL, uuid5

    return str(uuid5(NAMESPACE_URL, f"nemu:revision-review:{run_id}:{round}"))


def build_incremental_review_graph(
    deps: IncrementalReviewDeps,
    checkpointer: object,
) -> Any:
    nodes = _ReviewNodes(deps)
    graph = StateGraph(IncrementalReviewState)
    graph.add_node("prepare", cast(Any, nodes.prepare))
    graph.add_node("materialize", cast(Any, nodes.materialize))
    graph.add_node("preview_ready", cast(Any, nodes.preview_ready))
    graph.add_node("review", cast(Any, nodes.review))
    graph.add_node("apply_decision", cast(Any, nodes.apply_decision))
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges(
        "prepare",
        lambda state: (
            END if state.get("status") in {"failed", "rejected", "interrupted"} else "materialize"
        ),
        ["materialize", END],
    )
    graph.add_conditional_edges(
        "materialize",
        lambda state: (
            END if state.get("status") in {"failed", "rejected", "interrupted"} else "preview_ready"
        ),
        ["preview_ready", END],
    )
    graph.add_edge("preview_ready", "review")
    graph.add_edge("review", "apply_decision")
    graph.add_conditional_edges(
        "apply_decision",
        lambda state: "prepare" if state.get("status") == "running" else END,
        ["prepare", END],
    )
    return graph.compile(checkpointer=checkpointer)  # type: ignore[arg-type]


__all__ = [
    "INCREMENTAL_REVIEW_STATE_VERSION",
    "IncrementalReviewDeps",
    "IncrementalReviewState",
    "build_incremental_review_graph",
    "initial_review_state",
]
