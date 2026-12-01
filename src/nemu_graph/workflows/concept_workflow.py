"""The standalone, checkpointed human concept workflow."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from nemu_graph.domain.concepts import (
    CandidatePackageV1,
    ConceptFeedbackV1,
    ConceptRoundInputV1,
    PlannedBriefV1,
    concept_digest,
    concept_review_id,
    encode_concept,
)
from nemu_graph.domain.execution import CancellationToken, ExecutionControl
from nemu_graph.domain.project_codec import encode_json, encode_project
from nemu_graph.errors import (
    ConceptMediaRequiredError,
    NemuError,
    StorageError,
    WorkflowInterruptedError,
)
from nemu_graph.services.concept_media import FixtureConceptMedia, stage_candidates
from nemu_graph.services.concept_planning import (
    plan_brief,
    prepare_concept_round,
    recover_concept_context,
)
from nemu_graph.services.concept_review import ConceptReviewService
from nemu_graph.services.generation_gateway import StructuredGenerationGateway
from nemu_graph.services.ports import ConceptBlobStore
from nemu_graph.services.workflow_effects import (
    ConceptStore,
    GenerationBinding,
    WorkflowProjectReader,
)
from nemu_graph.services.workflow_runs import Stage, StageStatus, StartWorkflow, canonical_uuid
from nemu_graph.workflows.workflow_state import WorkflowState

_LOGGER = logging.getLogger("nemu_graph.workflows.concept_workflow")


@dataclass(frozen=True, slots=True)
class ConceptWorkflowDeps:
    reader: WorkflowProjectReader
    store: ConceptStore
    review: ConceptReviewService
    blobs: ConceptBlobStore
    generation_binding: GenerationBinding
    gateway: Callable[[int], StructuredGenerationGateway]
    media: Callable[[], FixtureConceptMedia]
    cancellation: CancellationToken | None = None


def _updated_status(
    state: WorkflowState, stage: Stage, status: StageStatus, **values: Any
) -> dict[str, object]:
    return {"stage_statuses": {**state["stage_statuses"], stage: status}, **values}


class _ConceptNodes:
    def __init__(self, run: StartWorkflow, deps: ConceptWorkflowDeps) -> None:
        self.run = run
        self.deps = deps

    def load(self, state: WorkflowState) -> dict[str, object]:
        selectors = self.run.concept
        assert selectors is not None
        revision = self.deps.reader.load_project_revision(self.run.revision_id)
        if concept_digest(encode_project(revision.project)) != selectors.storyboard_sha256:
            raise StorageError("concept revision storyboard does not match")
        self.deps.store.get_seed(self.run.run_id)
        return _updated_status(state, "load", "done")

    def _feedback(self, round: int) -> ConceptFeedbackV1 | None:
        if round == 0:
            return None
        previous = self.deps.store.find_round_decision(self.run.run_id, round - 1)
        published = self.deps.store.get_round(self.run.run_id, round - 1, "candidates")
        if (
            previous is None
            or previous.result is None
            or previous.result.outcome != "applied"
            or previous.command.action != "revise"
            or previous.command.note is None
            or published is None
            or not isinstance(published.package, CandidatePackageV1)
        ):
            raise StorageError("concept revision predecessor is missing")
        package = published.package
        selection = next(
            (item for item in package.review_set() if item.ref == previous.command.candidate), None
        )
        if selection is None:
            raise StorageError("concept revision predecessor candidate is missing")
        choice = next(
            (item for item in package.alternatives if item.key == selection.alternative_key), None
        )
        if choice is None:
            raise StorageError("concept revision predecessor description is missing")
        return ConceptFeedbackV1(
            decision_sha256=concept_digest(encode_concept(previous.command)),
            candidate_sha256=concept_digest(encode_json(selection)),
            candidate=selection.ref,
            summary=choice.description,
            note=previous.command.note,
        )

    def _plan(self, round: int) -> PlannedBriefV1:
        seed = self.deps.store.get_seed(self.run.run_id).seed
        gateway = self.deps.gateway(round)
        policy = gateway.policy
        binding = self.deps.generation_binding
        record: ConceptRoundInputV1 | None = self.deps.store.get_round_input(self.run.run_id, round)
        if record is None:
            record, context = prepare_concept_round(
                self.run, seed, round, self._feedback(round), policy, binding
            )
            self.deps.store.put_round_input(self.run.run_id, record)
        else:
            context = recover_concept_context(self.run, seed, record, policy, binding)
        return plan_brief(
            record,
            context,
            gateway,
            ExecutionControl(cancellation=self.deps.cancellation or CancellationToken()),
        )

    def brief(self, state: WorkflowState) -> dict[str, object]:
        round = state["concept_round"]
        published = self.deps.store.get_round(self.run.run_id, round, "brief")
        if published is None:
            published = self.deps.store.put_round(self.run.run_id, round, self._plan(round))
        return _updated_status(
            state,
            "concept_brief",
            "done",
            concept_packages={"brief": published.package_id},
        )

    def candidates(self, state: WorkflowState) -> dict[str, object]:
        round = state["concept_round"]
        planned = self.deps.store.get_round(self.run.run_id, round, "brief")
        if (
            planned is None
            or planned.package_id != state["concept_packages"].get("brief")
            or not isinstance(planned.package, PlannedBriefV1)
        ):
            raise StorageError("concept brief checkpoint does not match the package")
        published = self.deps.store.get_round(self.run.run_id, round, "candidates")
        if published is None:
            binding = self.deps.store.get_seed(self.run.run_id).artist_media
            feedback = self._feedback(round)
            package = stage_candidates(
                planned.package,
                self.deps.media() if binding is None else binding,
                round,
                blobs=self.deps.blobs,
                predecessor=None if feedback is None else feedback.candidate,
            )
            published = self.deps.store.put_round(self.run.run_id, round, package)
        if not isinstance(published.package, CandidatePackageV1):
            raise StorageError("concept media package has the wrong kind")
        packages = {**state["concept_packages"], "candidates": published.package_id}
        if not published.package.review_set():
            return _updated_status(
                state,
                "concept_candidates",
                "failed",
                concept_packages=packages,
                outcome="failed",
                error_code=ConceptMediaRequiredError.code,
            )
        return _updated_status(state, "concept_candidates", "done", concept_packages=packages)

    def review(self, state: WorkflowState) -> dict[str, object]:
        run_id = self.run.run_id
        round = state["concept_round"]
        published = self.deps.store.get_round(run_id, round, "candidates")
        if (
            published is None
            or published.package_id != state["concept_packages"].get("candidates")
            or not isinstance(published.package, CandidatePackageV1)
            or not published.package.review_set()
        ):
            raise StorageError("concept review package does not match the checkpoint")
        review_id = concept_review_id(run_id, round, published.package_id)
        value = interrupt(
            {
                "kind": "visual_development_review",
                "review_id": str(review_id),
                "round": round,
                "package_id": published.package_id,
            }
        )
        if not isinstance(value, dict) or set(value) != {"decision_id"}:
            raise StorageError("concept review resume payload is invalid")
        record = self.deps.store.get_decision(canonical_uuid(value["decision_id"]))
        if record is None or (record.run_id, record.round, record.command.review_id) != (
            run_id,
            round,
            review_id,
        ):
            raise StorageError("concept review decision does not match the checkpoint")
        result = self.deps.review.apply(record)
        if result.outcome == "conflict":
            return _updated_status(
                state,
                "concept_review",
                "failed",
                outcome="failed",
                error_code="workflow_conflict",
                concept_decision_id=str(result.decision_id),
            )
        if result.action == "revise":
            return {
                "concept_round": round + 1,
                "concept_packages": {},
                "concept_decision_id": str(result.decision_id),
                "stage_statuses": {
                    "load": "done",
                    "concept_brief": "pending",
                    "concept_candidates": "pending",
                    "concept_review": "pending",
                },
            }
        approved = result.action == "approve"
        return _updated_status(
            state,
            "concept_review",
            "done" if approved else "rejected",
            outcome="completed" if approved else "rejected",
            concept_decision_id=str(result.decision_id),
        )

    def guard(
        self, stage: Stage, node: Callable[[WorkflowState], dict[str, object]]
    ) -> Callable[[WorkflowState], dict[str, object]]:
        def execute(state: WorkflowState) -> dict[str, object]:
            try:
                return node(state)
            except (StorageError, WorkflowInterruptedError):
                raise
            except NemuError as error:
                _LOGGER.warning(
                    "concept stage failed",
                    extra={
                        "event": "concept_stage_failed",
                        "run_id": str(self.run.run_id),
                        "stage": stage,
                        "error_code": error.code,
                    },
                )
                return _updated_status(
                    state, stage, "failed", outcome="failed", error_code=error.code
                )

        return execute


def _route(state: WorkflowState, next_stage: Stage) -> str:
    return next_stage if state["outcome"] == "running" else END


def build_concept_graph(run: StartWorkflow, deps: ConceptWorkflowDeps, checkpointer: object) -> Any:
    nodes = _ConceptNodes(run, deps)
    graph = StateGraph(WorkflowState)
    graph.add_node("load", cast(Any, nodes.guard("load", nodes.load)))
    graph.add_node("concept_brief", cast(Any, nodes.guard("concept_brief", nodes.brief)))
    graph.add_node(
        "concept_candidates", cast(Any, nodes.guard("concept_candidates", nodes.candidates))
    )
    graph.add_node("concept_review", cast(Any, nodes.review))
    graph.add_edge(START, "load")
    graph.add_conditional_edges(
        "load", lambda state: _route(state, "concept_brief"), ["concept_brief", END]
    )
    graph.add_conditional_edges(
        "concept_brief",
        lambda state: _route(state, "concept_candidates"),
        ["concept_candidates", END],
    )
    graph.add_conditional_edges(
        "concept_candidates", lambda state: _route(state, "concept_review"), ["concept_review", END]
    )
    graph.add_conditional_edges(
        "concept_review", lambda state: _route(state, "concept_brief"), ["concept_brief", END]
    )
    return graph.compile(checkpointer=checkpointer)  # type: ignore[arg-type]
