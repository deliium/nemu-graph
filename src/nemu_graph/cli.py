"""Installed ``nemu`` command-line entry point."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import signal
import sys
import threading
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import FrameType
from uuid import UUID

from nemu_graph.errors import (
    CompositionInvalidError,
    ConfigError,
    GenerationInputError,
    InvalidDataError,
    NemuError,
    PageExportError,
    ProviderCancelledError,
    StoryPlanFailedError,
    StoryPlanNotReadyError,
    StructuralLayoutInvalidError,
    WorkflowInterruptedError,
)
from nemu_graph.logging import configure_logging
from nemu_graph.settings import load_settings
from nemu_graph.transport.composition_runtime import (
    MANGA_COMPOSITION_RECIPE_ID,
    CompositionProposeOptions,
    CompositionSketchOptions,
    approval_status,
    approve_composition,
    propose_composition,
    read_composition,
    read_guide,
    sketch_composition,
)
from nemu_graph.transport.workflow_runtime import (
    ApprovalResume,
    BuildOptions,
    CancellationToken,
    ConceptRenderSourceV1,
    ConceptRenderTargetV1,
    ConceptStartOptions,
    ContinueRun,
    DirectionRedirectOptions,
    DirectionStartOptions,
    EditorPrepareOptions,
    PanelRenderTargetV1,
    PlanOptions,
    RenderJobV1,
    RenderStartOptions,
    ReviewStatus,
    ReviewUsage,
    StartWorkflow,
    StoryPlanOptions,
    VisualSelector,
    WorkflowStatus,
    WorkflowUsage,
    bootstrap_catalog,
    build_continuity_run_inputs,
    build_project,
    export_accepted_pages,
    export_pages,
    export_structural_nemu,
    initialize_project,
    local_api_openapi,
    open_workflow_service,
    plan_chapter,
    prepare_editor,
    publish_visual_context,
    read_concept_command,
    read_concept_media,
    read_concept_package,
    read_continuity,
    read_direction,
    read_planned_concept_brief,
    read_story_plan,
    read_visual_freshness,
    redirect_panel_direction,
    render_cancel,
    render_media,
    render_resume,
    render_start,
    render_status,
    review_continue,
    review_decide,
    review_preview,
    review_render,
    review_status,
    review_usage,
    revise_project,
    serve_local_api,
    start_concept_workflow,
    start_panel_direction,
    start_review,
)

_LOGGER = logging.getLogger("nemu_graph.cli")

_VALIDATION_CODES = frozenset(
    {
        "invalid_data",
        "not_found",
        "workflow_conflict",
        "concept_media_required",
        "concept_revision_limit",
        "concept_ancestry_unverified",
        "story_plan_not_ready",
        "continuity_not_ready",
        "direction_not_ready",
        "continuity_output_limit",
        "generation_input_too_large",
        "render_unavailable",
        "render_rejected",
        "render_failed",
        "render_unresolved",
        "render_cancel_unsupported",
        "composition_invalid",
        "composition_unapproved",
        "composition_stale",
        "composition_required",
    }
)
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def _distribution_version() -> str:
    return importlib.metadata.version("nemu-graph")


def _uuid(value: str) -> UUID:
    parsed = UUID(value)
    if str(parsed) != value:
        raise ValueError("identifier is not canonical")
    return parsed


def _build_workflow_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    workflow = subparsers.add_parser(
        "workflow",
        help="run and inspect durable chapter workflows",
    )
    workflow.add_argument(
        "--log-level",
        choices=_LOG_LEVELS,
        default="INFO",
        help="stderr log level for this command (default: INFO)",
    )
    commands = workflow.add_subparsers(dest="workflow_command")

    start = commands.add_parser("start", help="register and run a chapter workflow")
    start.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    start.add_argument("--run-id", required=True, metavar="UUID")
    start.add_argument("--project-id", required=True, metavar="UUID")
    start.add_argument("--chapter-id", required=True, metavar="UUID")
    start.add_argument("--revision-id", required=True, metavar="UUID")
    start.add_argument(
        "--mode",
        choices=("structural", "comfyui"),
        default="structural",
        help="structural composition only or the offline comfyui stub path",
    )
    start.add_argument("--concept", action="store_true", help="develop a concept")
    start.add_argument(
        "--require-concept-approval",
        action="store_true",
        help="pause for explicit concept approval",
    )
    start.add_argument(
        "--retry-budget",
        type=int,
        default=1,
        metavar="N",
        help="bounded safe-retry budget (0-3, default: 1)",
    )
    start.add_argument(
        "--generation",
        choices=("offline", "structured", "story-plan", "visual-continuity", "visual-development"),
        default="offline",
        help=(
            "offline stubs, bounded structured LLM stages, a planning-only story plan, "
            "or deterministic visual continuity over a published story plan"
        ),
    )
    start.add_argument(
        "--script-path",
        default=None,
        metavar="PATH",
        help="explicit script under scripts/ for structured or story-plan generation",
    )
    start.add_argument(
        "--scene-boundaries",
        choices=("hybrid", "explicit"),
        default=None,
        help="story-plan boundary policy (default: hybrid)",
    )
    start.add_argument(
        "--scene-boundary-line",
        type=int,
        action="append",
        default=None,
        metavar="N",
        help="story-plan hard scene boundary at a one-based source line (repeatable)",
    )
    start.add_argument(
        "--max-pages",
        type=int,
        default=None,
        metavar="N",
        help="story-plan page budget 1-100 (default: 12)",
    )
    start.add_argument(
        "--story-plan-run",
        default=None,
        metavar="UUID",
        help="published story-planning run selected by visual continuity",
    )
    start.add_argument(
        "--continuity-input",
        default=None,
        metavar="PATH",
        help="explicit continuity evidence JSON under scripts/",
    )
    start.add_argument(
        "--env-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="explicit dotenv file for structured provider settings",
    )
    start.add_argument("--story-plan-id", metavar="SHA256")
    start.add_argument("--concept-input", metavar="PATH")
    start.add_argument("--planner", choices=("structured", "fixture"))
    start.add_argument("--media", choices=("artist", "fixture"))
    start.add_argument("--fixture-replies", metavar="PATH")
    start.add_argument("--media-input", metavar="PATH")
    start.add_argument("--concept-input-sha256", metavar="SHA256")
    start.add_argument("--fixture-replies-sha256", metavar="SHA256")
    start.add_argument("--media-input-sha256", metavar="SHA256")

    concepts = commands.add_parser("concepts", help="compare immutable concept alternatives")
    concepts.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    concepts.add_argument("run_id", metavar="RUN_ID")
    concepts.add_argument("--round", type=int, choices=(0, 1, 2))
    concepts.add_argument("--visual-revision", metavar="UUID")

    media = commands.add_parser("concept-media", help="read an exact PNG on stdout")
    media.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    media.add_argument("run_id", metavar="RUN_ID")
    media.add_argument("--round", type=int, choices=(0, 1, 2), required=True)
    media.add_argument("--asset", required=True, metavar="UUID")
    media.add_argument("--asset-version", type=int, required=True, metavar="N")

    decide = commands.add_parser("concept-decide", help="apply an explicit human review decision")
    decide.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    decide.add_argument("run_id", metavar="RUN_ID")
    decide.add_argument("--interrupt-id", required=True, metavar="ID")
    decide.add_argument("--decision-file", required=True, metavar="PATH")
    decide.add_argument("--env-file", type=Path, metavar="PATH")

    visual = commands.add_parser(
        "visual-context", help="project approved design guidance over continuity"
    )
    visual.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    visual.add_argument("run_id", metavar="CONTINUITY_RUN_ID")
    visual.add_argument("--visual-revision", required=True, metavar="UUID")
    selection = visual.add_mutually_exclusive_group(required=True)
    selection.add_argument("--panel", metavar="UUID")
    selection.add_argument("--scene", metavar="ID")
    visual.add_argument("--prop-bindings", metavar="PATH")
    visual.add_argument("--include-references", action="store_true")
    visual.add_argument("--fixture-render", action="store_true")

    freshness = commands.add_parser("visual-freshness", help="check exact visual dependency pins")
    freshness.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    freshness.add_argument("artifact_id", metavar="ARTIFACT_SHA256")
    freshness.add_argument("--against", required=True, metavar="UUID")

    direction_start = commands.add_parser(
        "direction-start", help="start a durable panel-direction chapter run"
    )
    direction_start.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    direction_start.add_argument("--run-id", required=True, metavar="UUID")
    direction_start.add_argument("--continuity-run-id", required=True, metavar="UUID")
    direction_start.add_argument("--script-input", required=True, metavar="PATH")
    direction_start.add_argument("--continuity-input", required=True, metavar="PATH")
    direction_start.add_argument("--visual-revision-id", metavar="UUID")
    direction_start.add_argument("--retry-budget", type=int, default=1, metavar="N")
    direction_start.add_argument("--env-file", type=Path, metavar="PATH")

    direction_redirect = commands.add_parser(
        "direction-redirect", help="recompute one page from a published direction"
    )
    direction_redirect.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    direction_redirect.add_argument("--run-id", required=True, metavar="UUID")
    direction_redirect.add_argument("--parent-direction-id", required=True, metavar="SHA256")
    direction_redirect.add_argument("--page", type=int, required=True, metavar="N")
    direction_redirect.add_argument("--note", required=True, metavar="TEXT")
    direction_redirect.add_argument("--retry-budget", type=int, default=1, metavar="N")
    direction_redirect.add_argument("--env-file", type=Path, metavar="PATH")

    direction_read = commands.add_parser(
        "direction", help="read one verified direction manifest or page"
    )
    direction_read.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    direction_selection = direction_read.add_mutually_exclusive_group(required=True)
    direction_selection.add_argument("--run-id", metavar="UUID")
    direction_selection.add_argument("--direction-id", metavar="SHA256")
    direction_read.add_argument("--page", type=int, metavar="N")

    status = commands.add_parser("status", help="inspect a workflow run")
    status.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    status.add_argument("--run-id", required=True, metavar="UUID")
    status.add_argument(
        "--history",
        type=int,
        default=0,
        metavar="N",
        help="include up to N latest checkpoints (0-20)",
    )

    resume = commands.add_parser("resume", help="explicitly resume a workflow run")
    resume.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    resume.add_argument("--run-id", required=True, metavar="UUID")
    choice = resume.add_mutually_exclusive_group(required=True)
    choice.add_argument(
        "--continue",
        dest="continue_run",
        action="store_true",
        help="continue pending work without a human decision",
    )
    choice.add_argument("--interrupt-id", metavar="ID", help="approval interrupt to answer")
    resume.add_argument(
        "--decision",
        choices=("approve", "reject"),
        default=None,
        help="explicit decision for --interrupt-id",
    )
    resume.add_argument(
        "--script-path",
        default=None,
        metavar="PATH",
        help="explicit script under scripts/ when parsing is still unresolved",
    )
    resume.add_argument(
        "--continuity-input",
        default=None,
        metavar="PATH",
        help="explicit continuity evidence JSON under scripts/ for uncommitted analysis",
    )
    resume.add_argument(
        "--env-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="explicit dotenv file for structured provider settings",
    )

    usage = commands.add_parser("usage", help="report per-stage generation usage")
    usage.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    usage.add_argument("--run-id", required=True, metavar="UUID")

    story_plan = commands.add_parser(
        "story-plan",
        help="read one published story plan without a provider or saver",
    )
    story_plan.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    selection = story_plan.add_mutually_exclusive_group(required=True)
    selection.add_argument("--run-id", metavar="UUID")
    selection.add_argument("--plan-id", metavar="SHA256")

    continuity = commands.add_parser(
        "continuity",
        help="read one published continuity artifact without a provider or saver",
    )
    continuity.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    continuity.add_argument("--run-id", required=True, metavar="UUID")

    brief = commands.add_parser(
        "concept-brief",
        help="read one exact planned concept brief without a provider",
    )
    brief.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    brief.add_argument("run_id", metavar="RUN_ID")
    brief.add_argument("--round", type=int, choices=(0, 1, 2), required=True)

    review_start = commands.add_parser(
        "review-start", help="register and run one version-bound review"
    )
    review_start.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_start.add_argument("--request-file", required=True, metavar="RELATIVE_JSON")
    review_start.add_argument(
        "--render-policy",
        choices=("fixture", "deferred"),
        default="fixture",
        help="fixture media or an explicit deferred render requirement",
    )

    review_status_parser = commands.add_parser(
        "review-status", help="read one review thread without advancing it"
    )
    review_status_parser.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_status_parser.add_argument("run_id", metavar="RUN_ID")

    review_usage_parser = commands.add_parser(
        "review-usage", help="report scoped stage and token accounting"
    )
    review_usage_parser.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_usage_parser.add_argument("run_id", metavar="RUN_ID")

    review_preview_parser = commands.add_parser(
        "review-preview", help="read one sealed candidate manifest or member"
    )
    review_preview_parser.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_preview_parser.add_argument("run_id", metavar="RUN_ID")
    review_preview_parser.add_argument("--candidate", required=True, metavar="UUID")
    review_preview_parser.add_argument("--member", metavar="MEMBER_ID")

    review_resume = commands.add_parser(
        "review-resume", help="resume a pending review or recorded decision"
    )
    review_resume.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_resume.add_argument("run_id", metavar="RUN_ID")
    review_choice = review_resume.add_mutually_exclusive_group(required=True)
    review_choice.add_argument("--interrupt-id", metavar="ID")
    review_choice.add_argument(
        "--continue", dest="continue_run", action="store_true", help="resume pending work"
    )
    review_resume.add_argument("--decision-file", metavar="RELATIVE_JSON")

    review_render_parser = commands.add_parser(
        "review-render", help="explicitly complete one render requirement"
    )
    review_render_parser.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_render_parser.add_argument("run_id", metavar="RUN_ID")
    review_render_parser.add_argument("--requirement", required=True, metavar="UUID")


def _build_render_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    render = subparsers.add_parser(
        "render",
        help="render one exact panel or concept brief through an optional backend",
    )
    render.add_argument(
        "--log-level",
        choices=_LOG_LEVELS,
        default="WARNING",
        help="stderr log level for this command (default: WARNING)",
    )
    commands = render.add_subparsers(dest="render_command")

    def start_common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--project-root", type=Path, required=True, metavar="PATH")
        parser.add_argument("--draft-id", required=True, metavar="UUID")
        parser.add_argument("--recipe", default="baseline-v1", metavar="ID")
        parser.add_argument("--model", required=True, metavar="CHECKPOINT")
        parser.add_argument("--model-version", required=True, metavar="LABEL")
        parser.add_argument("--seed", type=int, required=True, metavar="N")
        parser.add_argument("--width", type=int, required=True, metavar="N")
        parser.add_argument("--height", type=int, required=True, metavar="N")
        parser.add_argument("--regenerate-from", metavar="UUID")
        parser.add_argument("--env-file", type=Path, metavar="PATH")

    panel = commands.add_parser("panel", help="render one panel of a published direction")
    start_common(panel)
    panel.add_argument("--direction-id", required=True, metavar="SHA256")
    panel.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    panel.add_argument("--page", type=int, required=True, metavar="N")
    panel.add_argument("--panel-id", required=True, metavar="UUID")
    panel.add_argument("--composition-id", default=None, metavar="SHA256")
    panel.add_argument(
        "--denoise",
        default=None,
        metavar="0..1",
        help="explicit img2img denoise for the composition recipe (e.g. 0.55)",
    )

    concept = commands.add_parser("concept", help="render one exact concept brief")
    start_common(concept)
    concept.add_argument("--brief-id", required=True, metavar="UUID")
    concept.add_argument("--brief-version", type=int, required=True, metavar="N")
    concept.add_argument(
        "--sheet",
        required=True,
        choices=(
            "general",
            "turnaround",
            "expressions",
            "costume",
            "environment",
            "object",
            "style_sample",
        ),
    )
    source = concept.add_mutually_exclusive_group(required=True)
    source.add_argument("--visual-revision-id", metavar="UUID")
    source.add_argument("--concept-run-id", metavar="UUID")
    concept.add_argument("--round", type=int, choices=(0, 1, 2), metavar="N")
    concept.add_argument("--planned-brief-package-id", metavar="SHA256")

    status = commands.add_parser("status", help="inspect one render draft")
    status.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    status.add_argument("--draft-id", required=True, metavar="UUID")

    resume = commands.add_parser("resume", help="resume one existing render draft")
    resume.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    resume.add_argument("--draft-id", required=True, metavar="UUID")
    resume.add_argument("--env-file", type=Path, metavar="PATH")

    cancel = commands.add_parser("cancel", help="request local cancellation of one draft")
    cancel.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    cancel.add_argument("--draft-id", required=True, metavar="UUID")
    cancel.add_argument("--env-file", type=Path, metavar="PATH")

    media = commands.add_parser("media", help="stream one published PNG to stdout")
    media.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    media.add_argument("--draft-id", required=True, metavar="UUID")
    media.add_argument("--media-id", required=True, metavar="SHA256")


def _build_composition_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    composition = subparsers.add_parser(
        "composition",
        help="propose, inspect, sketch, and approve one panel composition",
    )
    commands = composition.add_subparsers(dest="composition_command")

    propose = commands.add_parser("propose", help="validate and publish one composition plan")
    propose.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    propose.add_argument("--direction-id", required=True, metavar="SHA256")
    propose.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    propose.add_argument("--page", type=int, required=True, metavar="N")
    propose.add_argument("--panel-id", required=True, metavar="UUID")
    propose.add_argument(
        "--composition-input",
        type=Path,
        required=True,
        metavar="PATH",
        help="operator-authored semantic composition JSON",
    )
    propose.add_argument("--width", type=int, required=True, metavar="N")
    propose.add_argument("--height", type=int, required=True, metavar="N")

    sketch = commands.add_parser(
        "sketch",
        help="publish a new plan bound to an artist-exported composition PNG",
    )
    sketch.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    sketch.add_argument("--direction-id", required=True, metavar="SHA256")
    sketch.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    sketch.add_argument("--page", type=int, required=True, metavar="N")
    sketch.add_argument("--panel-id", required=True, metavar="UUID")
    sketch.add_argument(
        "--composition-input",
        type=Path,
        required=True,
        metavar="PATH",
        help="operator-authored semantic composition JSON",
    )
    sketch.add_argument(
        "--guide",
        type=Path,
        required=True,
        metavar="PATH",
        help="artist-exported PNG at the exact render dimensions",
    )
    sketch.add_argument("--width", type=int, required=True, metavar="N")
    sketch.add_argument("--height", type=int, required=True, metavar="N")

    guide = commands.add_parser("guide", help="write the composed guide PNG to stdout")
    guide.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    guide.add_argument("--composition-id", required=True, metavar="SHA256")

    approve = commands.add_parser("approve", help="record one explicit human approval")
    approve.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    approve.add_argument("--composition-id", required=True, metavar="SHA256")
    approve.add_argument("--reviewer-id", required=True, metavar="UUID")
    approve.add_argument("--note", default=None, metavar="TEXT")

    show = commands.add_parser("show", help="read one plan, its guide, and approvals")
    show.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    show.add_argument("--composition-id", required=True, metavar="SHA256")


def _build_mvp_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    init = subparsers.add_parser(
        "init",
        help="initialize one durable project and empty chapter",
    )
    init.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    init.add_argument("--title", required=True, metavar="TEXT")
    init.add_argument("--chapter-title", required=True, metavar="TEXT")
    init.add_argument("--project-id", type=UUID, default=None, metavar="UUID")
    init.add_argument("--chapter-id", type=UUID, default=None, metavar="UUID")

    catalog = subparsers.add_parser(
        "catalog",
        help="inspect or bootstrap the optional Visual Bible catalog",
    )
    catalog_commands = catalog.add_subparsers(dest="catalog_command")
    bootstrap = catalog_commands.add_parser(
        "bootstrap",
        help="publish the first authoring catalog as one exact child",
    )
    bootstrap.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    bootstrap.add_argument("--expected-head", type=UUID, required=True, metavar="UUID")
    bootstrap.add_argument("--assets", required=True, metavar="scripts/PATH.json")

    plan = subparsers.add_parser(
        "plan",
        help="plan one Markdown chapter into verified scenes, pages, and panels",
    )
    plan.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    plan.add_argument("--chapter-id", type=UUID, required=True, metavar="UUID")
    plan.add_argument("--revision-id", type=UUID, required=True, metavar="UUID")
    plan.add_argument("--run-id", type=UUID, required=True, metavar="UUID")
    plan.add_argument("--script", required=True, metavar="PATH")
    plan.add_argument("--story-only", action="store_true")
    plan.add_argument("--continuity-input", default=None, metavar="PATH")
    plan.add_argument("--visual-revision-id", type=UUID, default=None, metavar="UUID")
    plan.add_argument(
        "--scene-boundaries",
        choices=("hybrid", "explicit"),
        default="hybrid",
    )
    plan.add_argument(
        "--scene-boundary-line",
        type=int,
        action="append",
        default=None,
        metavar="N",
    )
    plan.add_argument("--max-pages", type=int, default=12, metavar="N")
    plan.add_argument("--env-file", type=Path, default=None, metavar="PATH")

    build = subparsers.add_parser(
        "build",
        help="publish structural RTL pages or one optional visual draft",
    )
    build.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    build.add_argument("--mode", choices=("structural", "visual"), required=True)
    build.add_argument("--direction-id", metavar="SHA256")
    build.add_argument("--preset", choices=("manga", "compact"), default="manga")
    build.add_argument("--structural-manifest-id", metavar="SHA256")
    build.add_argument("--page", type=int, metavar="N")
    build.add_argument("--panel-id", type=UUID, metavar="UUID")
    build.add_argument("--draft-id", type=UUID, metavar="UUID")
    build.add_argument("--recipe", default="baseline-v1", metavar="ID")
    build.add_argument("--model", metavar="CHECKPOINT")
    build.add_argument("--model-version", metavar="LABEL")
    build.add_argument("--seed", type=int, metavar="N")
    build.add_argument("--width", type=int, metavar="N")
    build.add_argument("--height", type=int, metavar="N")
    build.add_argument("--regenerate-from", type=UUID, metavar="UUID")
    build.add_argument("--env-file", type=Path, default=None, metavar="PATH")
    build.add_argument("--log-level", choices=_LOG_LEVELS, default="WARNING")

    revise = subparsers.add_parser(
        "revise",
        help="start one exact panel revision review",
    )
    revise.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    revise.add_argument("--request-file", required=True, metavar="RELATIVE_JSON")
    revise.add_argument("--env-file", type=Path, default=None, metavar="PATH")

    review = subparsers.add_parser(
        "review",
        help="inspect, preview, decide, or render one revision review",
    )
    review_commands = review.add_subparsers(dest="review_command")
    review_status_cmd = review_commands.add_parser("status")
    review_status_cmd.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_status_cmd.add_argument("--run-id", type=UUID, required=True, metavar="UUID")
    review_preview_cmd = review_commands.add_parser("preview")
    review_preview_cmd.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_preview_cmd.add_argument("--run-id", type=UUID, required=True, metavar="UUID")
    review_preview_cmd.add_argument("--candidate", type=UUID, required=True, metavar="UUID")
    review_preview_cmd.add_argument("--member", default=None, metavar="ID")
    review_decide_cmd = review_commands.add_parser("decide")
    review_decide_cmd.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_decide_cmd.add_argument("--run-id", type=UUID, required=True, metavar="UUID")
    review_decide_cmd.add_argument("--interrupt-id", required=True, metavar="ID")
    review_decide_cmd.add_argument("--decision-file", required=True, metavar="RELATIVE_JSON")
    review_decide_cmd.add_argument("--env-file", type=Path, default=None, metavar="PATH")
    review_render_cmd = review_commands.add_parser("render")
    review_render_cmd.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_render_cmd.add_argument("--run-id", type=UUID, required=True, metavar="UUID")
    review_render_cmd.add_argument("--requirement", type=UUID, required=True, metavar="UUID")
    review_render_cmd.add_argument("--env-file", type=Path, default=None, metavar="PATH")
    review_usage_cmd = review_commands.add_parser("usage")
    review_usage_cmd.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    review_usage_cmd.add_argument("--run-id", type=UUID, required=True, metavar="UUID")

    export = subparsers.add_parser(
        "export",
        help="publish layered OpenRaster, PNG, and PDF page deliveries",
    )
    export.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    export.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    export.add_argument("--inputs", required=True, metavar="scripts/PATH.json")
    export.add_argument("--page", type=int, default=None, metavar="N")
    export.add_argument("--accepted-review-id", type=UUID, default=None, metavar="UUID")
    export.add_argument("--accepted-manifest-sha256", default=None, metavar="SHA256")
    export.add_argument("--log-level", choices=_LOG_LEVELS, default="WARNING")

    resume = subparsers.add_parser(
        "resume",
        help="resume one existing workflow, review, or render run",
    )
    resume.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    resume.add_argument("--kind", choices=("workflow", "review", "render"), required=True)
    resume.add_argument("--id", type=UUID, required=True, metavar="UUID")
    resume.add_argument("--env-file", type=Path, default=None, metavar="PATH")
    resume.add_argument("--script", default=None, metavar="PATH")
    resume.add_argument("--continuity-input", default=None, metavar="PATH")

    editor = subparsers.add_parser(
        "editor",
        help="prepare exact structural-to-creative editor bindings",
    )
    editor_commands = editor.add_subparsers(dest="editor_command")
    prepare = editor_commands.add_parser("prepare")
    prepare.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    prepare.add_argument("--expected-head", type=UUID, required=True, metavar="UUID")
    prepare.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    prepare.add_argument("--export-id", required=True, metavar="SHA256")
    prepare.add_argument("--bindings-out", required=True, metavar="RELATIVE_JSON")
    prepare.add_argument("--presets", default=None, metavar="RELATIVE_JSON")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nemu",
        description="Local-first AI-assisted manga nemu harness.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"nemu {_distribution_version()}",
    )
    subparsers = parser.add_subparsers(dest="command")
    config_check = subparsers.add_parser(
        "config-check",
        help="validate runtime configuration without contacting services",
    )
    config_check.add_argument(
        "--env-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="explicit dotenv file to read before process environment overrides",
    )
    structural = subparsers.add_parser(
        "structural-nemu",
        help="publish a deterministic structural page layout for a completed direction",
    )
    structural.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    structural.add_argument("--direction-id", required=True, metavar="SHA256")
    structural.add_argument(
        "--preset",
        choices=("manga", "compact"),
        default="manga",
        help="page geometry preset (default: manga)",
    )
    structural.add_argument(
        "--log-level",
        choices=_LOG_LEVELS,
        default="WARNING",
        help="stderr log level for this command (default: WARNING)",
    )
    page_export = subparsers.add_parser(
        "page-export",
        help="publish layered OpenRaster and PNG/PDF previews for published pages",
    )
    page_export.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    page_export.add_argument("--structural-manifest-id", required=True, metavar="SHA256")
    page_export.add_argument("--inputs", required=True, metavar="scripts/PATH.json")
    page_export.add_argument("--page", type=int, default=None, metavar="N")
    page_export.add_argument(
        "--log-level",
        choices=_LOG_LEVELS,
        default="WARNING",
        help="stderr log level for this command (default: WARNING)",
    )
    _build_workflow_parser(subparsers)
    _build_render_parser(subparsers)
    _build_composition_parser(subparsers)
    _build_serve_parser(subparsers)
    _build_mvp_parser(subparsers)
    return parser


def _build_serve_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    serve = subparsers.add_parser(
        "serve",
        help="run the authenticated loopback editor API for one project",
    )
    serve.add_argument("--project-root", type=Path, required=True, metavar="PATH")
    serve.add_argument("--port", type=int, default=8765, metavar="N")
    serve.add_argument(
        "--commands",
        action="store_true",
        help="enable the negotiated editor command extension",
    )
    serve.add_argument("--reviewer-id", type=UUID, default=None, metavar="UUID")
    serve.add_argument(
        "--bindings-file",
        default=None,
        metavar="RELATIVE_JSON",
        help="operator-authored editor bindings inside the project workspace",
    )
    serve.add_argument(
        "--print-openapi",
        action="store_true",
        help="print the reproducible OpenAPI document without listening",
    )
    serve.add_argument(
        "--log-level",
        choices=_LOG_LEVELS,
        default="INFO",
        help="stderr log level for this command (default: INFO)",
    )


def _structural_diagnostic(
    error: NemuError,
    log_level: str,
    *,
    failed_pages: tuple[dict[str, object], ...] = (),
    log_failure: bool = True,
) -> int:
    configure_logging(log_level)
    if log_failure:
        _LOGGER.error(
            "structural nemu command failed",
            extra={
                "event": "structural_nemu_failed",
                "command": "structural-nemu",
                "error_code": error.code,
            },
        )
    if failed_pages:
        payload: dict[str, object] = {
            "error_code": "invalid_data",
            "message": error.message,
            "failed_pages": list(failed_pages),
        }
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
        return 2
    print(f"nemu: {error.code}: {error.message}", file=sys.stderr)
    return 2 if error.code in {"invalid_data", "not_found", "direction_not_ready"} else 1


def _structural_nemu(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    try:
        result = export_structural_nemu(
            args.project_root,
            direction_id=args.direction_id,
            preset=args.preset,
        )
    except StructuralLayoutInvalidError as error:
        return _structural_diagnostic(
            error,
            args.log_level,
            failed_pages=error.failed_pages,
            log_failure=False,
        )
    except NemuError as error:
        return _structural_diagnostic(error, args.log_level)
    except ValueError:
        return _structural_diagnostic(
            InvalidDataError("structural request is invalid"),
            args.log_level,
        )
    print(
        json.dumps(
            {
                "manifest_id": result.manifest_id,
                "manifest_path": result.manifest_path,
                "page_count": len(result.manifest.pages),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _page_export_failure(error: PageExportError, log_level: str) -> int:
    configure_logging(log_level)
    exit_code = 2 if error.code in {"invalid_data", "not_found"} else 1
    level = logging.WARNING if exit_code == 2 else logging.ERROR
    _LOGGER.log(
        level,
        "page export command failed",
        extra={
            "event": "page_export_failed",
            "command": "page-export",
            "error_code": error.code,
            "omitted_count": error.omitted_count,
        },
    )
    print(
        json.dumps(
            {
                "error_code": error.code,
                "message": error.message,
                "findings": list(error.findings),
                "omitted_count": error.omitted_count,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        file=sys.stderr,
    )
    return exit_code


def _page_export(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    if args.page is not None and (type(args.page) is not int or args.page < 1):
        return _page_export_failure(
            PageExportError("invalid_data", "page export selector is invalid"),
            args.log_level,
        )
    try:
        result = export_pages(
            args.project_root,
            structural_manifest_id=args.structural_manifest_id,
            inputs_path=args.inputs,
            page_number=args.page,
        )
    except PageExportError as error:
        return _page_export_failure(error, args.log_level)
    except NemuError as error:
        return _page_export_failure(
            PageExportError(error.code, error.message),
            args.log_level,
        )
    except ValueError:
        return _page_export_failure(
            PageExportError("invalid_data", "page export request is invalid"),
            args.log_level,
        )
    print(
        json.dumps(
            {
                "export_id": result.export_id,
                "manifest_path": result.manifest_path,
                "page_count": result.page_count,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _config_check(env_file: Path | None) -> int:
    try:
        settings = load_settings(env_file)
    except ConfigError as error:
        configure_logging("INFO")
        _LOGGER.error(
            "configuration invalid",
            extra={
                "event": "config_invalid",
                "command": "config-check",
                "error_code": error.code,
            },
        )
        return 2

    configure_logging(settings.log_level)
    _LOGGER.debug(
        "configuration valid",
        extra={"event": "config_validated", "command": "config-check"},
    )
    print("configuration valid")
    return 0


def _emit_status(status: WorkflowStatus) -> None:
    print(json.dumps(status.to_dict(), ensure_ascii=False, sort_keys=True))


def _emit_usage(usage: WorkflowUsage) -> None:
    print(json.dumps(usage.to_dict(), ensure_ascii=False, sort_keys=True))


def _review_status_payload(status: ReviewStatus) -> dict[str, object]:
    return {
        "run_id": str(status.run_id),
        "thread_id": status.thread_id,
        "review_id": None if status.review_id is None else str(status.review_id),
        "round": status.round,
        "status": status.status,
        "active_interrupt": (
            None
            if status.active_interrupt_id is None
            else {
                "id": status.active_interrupt_id,
                "kind": status.interrupt_kind,
            }
        ),
        "candidate": (
            None
            if status.candidate_id is None
            else {
                "id": str(status.candidate_id),
                "digest": status.candidate_digest,
                "preview_ref": status.preview_ref,
            }
        ),
        "required_nodes": list(status.required_nodes),
        "reused_nodes": list(status.reused_nodes),
        "removed_nodes": list(status.removed_nodes),
        "render_requirement_id": status.render_requirement_id,
        "remaining_retries": status.remaining_retries,
        "error_code": status.error_code,
    }


def _emit_review_status(status: ReviewStatus) -> None:
    print(json.dumps(_review_status_payload(status), ensure_ascii=False, sort_keys=True))


def _review_cost(input_tokens: int | None, output_tokens: int | None) -> str | None:
    if input_tokens is None or output_tokens is None:
        return None
    try:
        settings = load_settings(None)
    except ConfigError:
        return None
    input_price = settings.generation_input_price_usd_per_million
    output_price = settings.generation_output_price_usd_per_million
    if input_price is None or output_price is None:
        return None
    try:
        cost = (
            Decimal(input_tokens) * input_price + Decimal(output_tokens) * output_price
        ) / Decimal(1_000_000)
    except InvalidOperation:
        return None
    exponent = cost.as_tuple().exponent
    if not isinstance(exponent, int):
        return None
    if exponent >= -6:
        cost = cost.quantize(Decimal("0.000001"))
    return str(cost)


def _emit_review_usage(usage: ReviewUsage) -> None:
    stage_rows: list[dict[str, object]] = []
    for stage in usage.stages:
        known = (
            stage.observed_input_tokens is not None
            and stage.observed_output_tokens is not None
            and stage.unknown_usage_attempts == 0
        )
        stage_rows.append(
            {
                "stage": stage.stage,
                "planned_units": stage.planned_units,
                "executed_units": stage.executed_units,
                "reused_units": stage.reused_units,
                "provider_attempts": stage.provider_attempts,
                "observed_input_tokens": stage.observed_input_tokens,
                "observed_output_tokens": stage.observed_output_tokens,
                "unknown_usage_attempts": stage.unknown_usage_attempts,
                "estimated_input_tokens_avoided": (stage.estimated_input_tokens_avoided),
                "avoided_units_without_estimate": (stage.avoided_units_without_estimate),
                "failed_attempts": [
                    {"effect_key": effect, "ordinal": ordinal, "error_code": code}
                    for effect, ordinal, code in stage.failed_attempts
                ],
                "dispatch_attempts": stage.provider_attempts,
                "provider_attempts_completed": stage.completed_attempts,
                "input_tokens_known": stage.observed_input_tokens,
                "output_tokens_known": stage.observed_output_tokens,
                "usage_missing_attempts": stage.unknown_usage_attempts,
                "tokens_complete": known,
                "estimated_cost_usd": _review_cost(
                    stage.observed_input_tokens if known else None,
                    stage.observed_output_tokens if known else None,
                ),
                # Review reuse is scoped-stage reuse, not a provider cache lookup.
                "cache_hits": 0,
                "cache_misses": 0,
                "cache_hit_rate": None,
                "replayed_units": stage.reused_units,
                "timing_ms": {
                    "stage": stage.latency_ms,
                    "provider": stage.latency_ms,
                    "cache_lookup": None,
                },
            }
        )
    stage_costs = [row["estimated_cost_usd"] for row in stage_rows]
    costs_known = all(
        cost is not None or int(str(row["dispatch_attempts"])) == 0
        for cost, row in zip(stage_costs, stage_rows, strict=True)
    )
    aggregate_cost = (
        str(sum((Decimal(str(cost)) for cost in stage_costs if cost is not None), Decimal(0)))
        if costs_known
        else None
    )
    latencies = [stage.latency_ms for stage in usage.stages if stage.latency_ms is not None]
    payload = {
        "run_id": str(usage.run_id),
        "initial_credits": usage.initial_credits,
        "remaining_credits": usage.remaining_credits,
        "stages": stage_rows,
    }
    payload["aggregate"] = {
        "dispatch_attempts": sum(stage.provider_attempts for stage in usage.stages),
        "provider_attempts_completed": sum(stage.completed_attempts for stage in usage.stages),
        "input_tokens_known": (
            None
            if any(stage.observed_input_tokens is None for stage in usage.stages)
            else sum(stage.observed_input_tokens or 0 for stage in usage.stages)
        ),
        "output_tokens_known": (
            None
            if any(stage.observed_output_tokens is None for stage in usage.stages)
            else sum(stage.observed_output_tokens or 0 for stage in usage.stages)
        ),
        "usage_missing_attempts": sum(stage.unknown_usage_attempts for stage in usage.stages),
        "tokens_complete": bool(usage.stages)
        and all(
            stage.observed_input_tokens is not None
            and stage.observed_output_tokens is not None
            and stage.unknown_usage_attempts == 0
            for stage in usage.stages
        ),
        "estimated_cost_usd": aggregate_cost,
        "cache_hits": 0,
        "cache_misses": 0,
        "cache_hit_rate": None,
        "replayed_units": sum(stage.reused_units for stage in usage.stages),
        "reused_units": sum(stage.reused_units for stage in usage.stages),
        "timing_ms": {
            "stage": sum(latencies) if latencies else None,
            "provider": sum(latencies) if latencies else None,
            "cache_lookup": None,
        },
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _review_command(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    try:
        if args.workflow_command == "review-start":
            status = start_review(
                args.project_root,
                args.request_file,
                render_policy=args.render_policy,
            )
            _emit_review_status(status)
            return 0 if status.status != "failed" else 2
        if args.workflow_command == "review-status":
            _emit_review_status(review_status(args.project_root, _uuid(args.run_id)))
            return 0
        if args.workflow_command == "review-usage":
            _emit_review_usage(review_usage(args.project_root, _uuid(args.run_id)))
            return 0
        if args.workflow_command == "review-preview":
            manifest, data, media_type = review_preview(
                args.project_root,
                _uuid(args.run_id),
                _uuid(args.candidate),
                args.member,
            )
            if args.member is not None:
                sys.stdout.buffer.write(data)
                return 0
            payload = manifest.model_dump(mode="json")
            payload["digest"] = hashlib.sha256(data).hexdigest()
            payload["media_type"] = media_type
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0
        if args.workflow_command == "review-resume":
            if args.continue_run:
                status = review_continue(args.project_root, _uuid(args.run_id))
            else:
                if args.interrupt_id is None or args.decision_file is None:
                    raise InvalidDataError(
                        "review decisions require --interrupt-id and --decision-file"
                    )
                status = review_decide(
                    args.project_root,
                    _uuid(args.run_id),
                    args.interrupt_id,
                    args.decision_file,
                )
            _emit_review_status(status)
            return 0 if status.status != "failed" else 2
        if args.workflow_command == "review-render":
            status = review_render(
                args.project_root,
                _uuid(args.run_id),
                _uuid(args.requirement),
            )
            _emit_review_status(status)
            return 0 if status.status != "failed" else 2
        raise InvalidDataError("review command is invalid")
    except NemuError as error:
        return _workflow_failure(error, args.log_level)
    except ValueError:
        return _workflow_failure(InvalidDataError("review request is invalid"), args.log_level)


def _continuity_diagnostic(code: str, log_level: str) -> int:
    configure_logging(log_level)
    _LOGGER.warning(
        "continuity command failed",
        extra={
            "event": "continuity_failed",
            "command": "continuity",
            "error_code": code,
        },
    )
    print(
        json.dumps({"error_code": code}, ensure_ascii=False, sort_keys=True),
        file=sys.stderr,
    )
    return 2 if code in _VALIDATION_CODES else 1


def _story_plan_diagnostic(
    code: str,
    findings: tuple[dict[str, object], ...] | list[dict[str, object]],
    truncated: bool,
    log_level: str,
) -> int:
    configure_logging(log_level)
    _LOGGER.warning(
        "story plan command failed",
        extra={
            "event": "story_plan_failed",
            "command": "story-plan",
            "error_code": code,
        },
    )
    payload = {
        "error_code": code,
        "findings": list(findings),
        "findings_truncated": truncated,
    }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True), file=sys.stderr)
    return 2 if code in _VALIDATION_CODES else 1


def _story_plan_failure(
    error: NemuError,
    project_root: Path,
    run_id: UUID | None,
    log_level: str,
) -> int:
    code = error.code
    findings: tuple[dict[str, object], ...] = ()
    truncated = False
    if isinstance(error, StoryPlanFailedError):
        code = error.failure_code
        findings = error.findings
    elif run_id is not None:
        try:
            read_story_plan(project_root, run_id=run_id)
        except StoryPlanFailedError as recorded:
            code = recorded.failure_code
            findings = recorded.findings
        except NemuError:
            pass
    return _story_plan_diagnostic(code, findings, truncated, log_level)


def _install_cancellation(token: CancellationToken) -> object | None:
    if threading.current_thread() is not threading.main_thread():
        return None
    previous = signal.getsignal(signal.SIGINT)

    def _cancel(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        if token.is_cancelled():
            # A second interrupt exits immediately instead of waiting again.
            signal.signal(
                signal.SIGINT,
                previous if callable(previous) else signal.SIG_DFL,
            )
            raise KeyboardInterrupt
        token.cancel()

    signal.signal(signal.SIGINT, _cancel)
    return previous


def _restore_cancellation(previous: object | None) -> None:
    if previous is None:
        return
    signal.signal(signal.SIGINT, previous)  # type: ignore[arg-type]


_FOLLOW_UP = {
    "provider_auth": "configure credentials and retry with a new run",
    "provider_rate_limited": "wait for the provider window to recover, then start a new run",
    "provider_rejected": "narrow or correct the submitted stage input",
    "provider_deadline": "inspect status, then authorize a new run",
    "provider_ambiguous": "reconcile the unresolved attempt before authorizing a fresh run",
    "structured_output_invalid": "inspect the failed validation class and start a new run",
    "structured_output_exhausted": "inspect usage, then start a new run with a narrower input",
    "generation_input_too_large": "narrow the selected script or chapter projection",
    "generation_not_configured": "configure a supported provider and structured settings",
    "invalid_config": "fix the reported setting name and retry",
}


def _workflow_failure(error: NemuError, log_level: str) -> int:
    configure_logging(log_level)
    _LOGGER.error(
        "workflow command failed",
        extra={
            "event": "workflow_failed",
            "command": "workflow",
            "error_code": error.code,
        },
    )
    print(f"nemu: {error.code}: {error.message}", file=sys.stderr)
    follow_up = _FOLLOW_UP.get(error.code)
    if follow_up is not None:
        print(f"nemu: next: {follow_up}", file=sys.stderr)
    return 2 if error.code in _VALIDATION_CODES else 1


def _cancelled(log_level: str) -> int:
    configure_logging(log_level)
    print("nemu: provider_cancelled: generation was cancelled", file=sys.stderr)
    return 130


def _start_concept(args: argparse.Namespace, token: CancellationToken) -> int:
    if (
        args.mode != "structural"
        or args.concept
        or args.require_concept_approval
        or args.script_path is not None
        or not args.story_plan_id
        or not args.planner
        or not args.media
    ):
        raise InvalidDataError(
            "visual development requires structural mode and explicit concept selectors"
        )
    options = ConceptStartOptions(
        run_id=_uuid(args.run_id),
        project_id=_uuid(args.project_id),
        chapter_id=_uuid(args.chapter_id),
        revision_id=_uuid(args.revision_id),
        story_plan_id=args.story_plan_id,
        planner=args.planner,
        media=args.media,
        concept_input=args.concept_input,
        fixture_replies=args.fixture_replies,
        media_input=args.media_input,
        retry_budget=args.retry_budget,
        expected_input_sha256=args.concept_input_sha256,
        expected_fixture_sha256=args.fixture_replies_sha256,
        expected_media_sha256=args.media_input_sha256,
    )
    service = open_workflow_service(args.project_root, env_file=args.env_file)
    status = start_concept_workflow(args.project_root, options, service, cancellation=token)
    if token.is_cancelled():
        return _cancelled(args.log_level)
    _emit_status(status)
    if status.status == "failed":
        return 2 if status.error_code in _VALIDATION_CODES else 1
    return 0


def _workflow(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    if args.workflow_command is None:
        return 0
    if isinstance(args.workflow_command, str) and args.workflow_command.startswith("review-"):
        return _review_command(args)
    if args.workflow_command == "concept-brief":
        lookup = read_planned_concept_brief(
            args.project_root,
            run_id=_uuid(args.run_id),
            round=args.round,
        )
        print(
            json.dumps(
                {
                    "package_id": lookup.package_id,
                    "brief_id": str(lookup.brief_id),
                    "brief_version": lookup.brief_version,
                    "round": lookup.round,
                    "sheet_kinds": list(lookup.sheet_kinds),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0

    token = CancellationToken()
    previous = _install_cancellation(token)
    try:
        if args.workflow_command == "start":
            if args.generation == "offline" and args.script_path is not None:
                raise InvalidDataError("--script-path requires --generation structured")
            if args.generation == "visual-continuity":
                if args.story_plan_run is None or args.continuity_input is None:
                    raise InvalidDataError("--story-plan-run and --continuity-input are required")
                if (
                    args.script_path is not None
                    or args.concept
                    or args.require_concept_approval
                    or args.scene_boundaries is not None
                    or args.scene_boundary_line is not None
                    or args.max_pages is not None
                ):
                    raise InvalidDataError("continuity mode rejects other run selectors")
            elif args.story_plan_run is not None or args.continuity_input is not None:
                raise InvalidDataError("continuity flags require --generation visual-continuity")
            options: StoryPlanOptions | None = None
            if args.generation == "story-plan":
                options = StoryPlanOptions(
                    boundary_mode=args.scene_boundaries or "hybrid",
                    boundary_lines=tuple(args.scene_boundary_line or ()),
                    max_pages=12 if args.max_pages is None else args.max_pages,
                )
            elif (
                args.scene_boundaries is not None
                or args.scene_boundary_line is not None
                or args.max_pages is not None
            ):
                raise InvalidDataError("story plan options require --generation story-plan")
            if args.generation == "visual-development":
                return _start_concept(args, token)
            if any(
                getattr(args, key) is not None
                for key in (
                    "story_plan_id",
                    "concept_input",
                    "planner",
                    "media",
                    "fixture_replies",
                    "media_input",
                    "concept_input_sha256",
                    "fixture_replies_sha256",
                    "media_input_sha256",
                )
            ):
                raise InvalidDataError("concept flags require --generation visual-development")
            service = open_workflow_service(
                args.project_root,
                env_file=args.env_file,
            )
            continuity = None
            if args.generation == "visual-continuity":
                story_plan_run = args.story_plan_run
                continuity_input = args.continuity_input
                assert story_plan_run is not None and continuity_input is not None
                continuity = build_continuity_run_inputs(
                    args.project_root,
                    story_plan_run_id=_uuid(story_plan_run),
                    continuity_input_path=continuity_input,
                    project_id=_uuid(args.project_id),
                    chapter_id=_uuid(args.chapter_id),
                    revision_id=_uuid(args.revision_id),
                )
            start_request = StartWorkflow(
                run_id=_uuid(args.run_id),
                project_id=_uuid(args.project_id),
                chapter_id=_uuid(args.chapter_id),
                revision_id=_uuid(args.revision_id),
                mode=args.mode,
                develop_concept=args.concept,
                require_concept_approval=args.require_concept_approval,
                retry_budget=args.retry_budget,
                generation_mode=args.generation,
                story_options=options,
                continuity=continuity,
            )
            try:
                status = service.start(
                    start_request,
                    script_path=args.script_path,
                    continuity_input_path=args.continuity_input,
                    cancellation=token,
                )
            except NemuError as error:
                if args.generation != "story-plan":
                    raise
                return _story_plan_failure(
                    error,
                    args.project_root,
                    start_request.run_id,
                    args.log_level,
                )
            if token.is_cancelled():
                return _cancelled(args.log_level)
            _emit_status(status)
            return 0

        if args.workflow_command == "concepts":
            package = read_concept_package(
                args.project_root,
                _uuid(args.run_id),
                args.round,
                visual_revision=None
                if args.visual_revision is None
                else _uuid(args.visual_revision),
            )
            print(json.dumps(package, ensure_ascii=False, sort_keys=True))
            return 0
        if args.workflow_command == "concept-media":
            if args.asset_version < 1:
                raise InvalidDataError("concept asset version is invalid")
            payload = read_concept_media(
                args.project_root,
                _uuid(args.run_id),
                args.round,
                _uuid(args.asset),
                args.asset_version,
            )
            sys.stdout.buffer.write(payload)
            return 0
        if args.workflow_command == "concept-decide":
            command = read_concept_command(args.project_root, args.decision_file)
            service = open_workflow_service(args.project_root, env_file=args.env_file)
            decision = service.concept_decide(
                _uuid(args.run_id), args.interrupt_id, command, cancellation=token
            )
            print(decision.model_dump_json())
            return 0 if decision.outcome == "applied" else 2
        if args.workflow_command == "visual-context":
            visual = publish_visual_context(
                args.project_root,
                _uuid(args.run_id),
                _uuid(args.visual_revision),
                VisualSelector(
                    panel_id=None if args.panel is None else _uuid(args.panel), scene_id=args.scene
                ),
                prop_bindings=args.prop_bindings,
                include_references=args.include_references,
                fixture_render=args.fixture_render,
            )
            print(json.dumps(visual, ensure_ascii=False, sort_keys=True))
            return 0
        if args.workflow_command == "visual-freshness":
            freshness = read_visual_freshness(
                args.project_root, args.artifact_id, _uuid(args.against)
            )
            print(json.dumps(freshness, ensure_ascii=False, sort_keys=True))
            return 0

        if args.workflow_command == "story-plan":
            run_id = None if args.run_id is None else _uuid(args.run_id)
            try:
                result = read_story_plan(
                    args.project_root,
                    run_id=run_id,
                    plan_id=args.plan_id,
                )
            except StoryPlanFailedError as error:
                return _story_plan_diagnostic(
                    error.failure_code, error.findings, False, args.log_level
                )
            except StoryPlanNotReadyError as error:
                return _story_plan_diagnostic(error.code, (), False, args.log_level)
            except NemuError as error:
                return _story_plan_diagnostic(error.code, (), False, args.log_level)
            print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        if args.workflow_command == "continuity":
            try:
                continuity_result = read_continuity(
                    args.project_root,
                    run_id=_uuid(args.run_id),
                )
            except NemuError as error:
                return _continuity_diagnostic(error.code, args.log_level)
            print(json.dumps(continuity_result.to_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        if args.workflow_command == "direction-start":
            service = open_workflow_service(
                args.project_root,
                env_file=args.env_file,
            )
            status = start_panel_direction(
                args.project_root,
                DirectionStartOptions(
                    run_id=_uuid(args.run_id),
                    continuity_run_id=_uuid(args.continuity_run_id),
                    script_input=args.script_input,
                    continuity_input=args.continuity_input,
                    visual_revision_id=(
                        None if args.visual_revision_id is None else _uuid(args.visual_revision_id)
                    ),
                    retry_budget=args.retry_budget,
                ),
                service,
                cancellation=token,
            )
            if token.is_cancelled():
                return _cancelled(args.log_level)
            _emit_status(status)
            if status.status == "failed":
                return 2 if status.error_code in _VALIDATION_CODES else 1
            return 0

        if args.workflow_command == "direction-redirect":
            service = open_workflow_service(
                args.project_root,
                env_file=args.env_file,
            )
            status = redirect_panel_direction(
                args.project_root,
                DirectionRedirectOptions(
                    run_id=_uuid(args.run_id),
                    parent_direction_id=args.parent_direction_id,
                    page=args.page,
                    note=args.note,
                    retry_budget=args.retry_budget,
                ),
                service,
                cancellation=token,
            )
            if token.is_cancelled():
                return _cancelled(args.log_level)
            _emit_status(status)
            if status.status == "failed":
                return 2 if status.error_code in _VALIDATION_CODES else 1
            return 0

        if args.workflow_command == "direction":
            direction_result = read_direction(
                args.project_root,
                run_id=None if args.run_id is None else _uuid(args.run_id),
                direction_id=args.direction_id,
                page=args.page,
            )
            print(json.dumps(direction_result.to_dict(), ensure_ascii=False, sort_keys=True))
            return 0

        if args.workflow_command == "status":
            service = open_workflow_service(args.project_root)
            _emit_status(service.status(_uuid(args.run_id), history_limit=args.history))
            return 0

        if args.workflow_command == "usage":
            service = open_workflow_service(args.project_root)
            _emit_usage(service.usage(_uuid(args.run_id)))
            return 0

        if args.workflow_command == "resume":
            if args.continue_run:
                if args.decision is not None:
                    raise InvalidDataError("--decision requires --interrupt-id")
                resume_request: ApprovalResume | ContinueRun = ContinueRun()
            else:
                if args.interrupt_id is None or args.decision is None:
                    raise InvalidDataError("--interrupt-id and --decision are required together")
                resume_request = ApprovalResume(
                    interrupt_id=args.interrupt_id,
                    decision=args.decision,
                )
            service = open_workflow_service(
                args.project_root,
                env_file=args.env_file,
            )
            status = service.resume(
                _uuid(args.run_id),
                resume_request,
                script_path=args.script_path,
                continuity_input_path=args.continuity_input,
                cancellation=token,
            )
            if token.is_cancelled():
                return _cancelled(args.log_level)
            _emit_status(status)
            return 0
    except (ProviderCancelledError, KeyboardInterrupt):
        return _cancelled(args.log_level)
    except GenerationInputError as error:
        return _workflow_failure(error, args.log_level)
    except ValueError:
        configure_logging(args.log_level)
        _LOGGER.error(
            "workflow input invalid",
            extra={
                "event": "workflow_invalid",
                "command": "workflow",
                "error_code": "invalid_data",
            },
        )
        print("nemu: invalid_data: workflow request is invalid", file=sys.stderr)
        return 2
    except NemuError as error:
        return _workflow_failure(error, args.log_level)
    except Exception:
        return _workflow_failure(WorkflowInterruptedError(), args.log_level)
    finally:
        _restore_cancellation(previous)

    return 2


def _render_payload(job: RenderJobV1) -> dict[str, object]:
    payload: dict[str, object] = {
        "draft_id": str(job.draft_id),
        "prompt_id": str(job.prompt_id),
        "target_kind": job.target_kind,
        "state": job.state,
        "parent_draft_id": None if job.parent_draft_id is None else str(job.parent_draft_id),
        "manifest_id": job.manifest_id,
        "media_id": job.media_sha256,
        "last_code": job.last_code,
        "cancel_requested": job.cancel_requested,
        "cancel_acknowledged": job.cancel_acknowledged,
    }
    return payload


def _render_failure(error: NemuError, log_level: str) -> int:
    configure_logging(log_level)
    _LOGGER.error(
        "render command failed",
        extra={
            "event": "render_command_failed",
            "command": "render",
            "error_code": error.code,
        },
    )
    print(f"nemu: {error.code}: {error.message}", file=sys.stderr)
    return 2 if error.code in _VALIDATION_CODES else 1


def _denoise_permille(value: str) -> int:
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        raise InvalidDataError("denoise is invalid") from None
    scaled = parsed * 1000
    if not parsed.is_finite() or scaled != scaled.to_integral_value():
        raise InvalidDataError("denoise is invalid")
    permille = int(scaled)
    if not 0 <= permille <= 1000:
        raise InvalidDataError("denoise is invalid")
    return permille


def _render(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    if args.render_command is None:
        return 0
    try:
        if args.render_command in ("panel", "concept"):
            target: PanelRenderTargetV1 | ConceptRenderTargetV1
            composition_id: str | None = None
            denoise_permille: int | None = None
            if args.render_command == "panel":
                composition_id = args.composition_id
                denoise_permille = None if args.denoise is None else _denoise_permille(args.denoise)
                if composition_id is not None and args.recipe != MANGA_COMPOSITION_RECIPE_ID:
                    raise InvalidDataError("composition requires the composition recipe")
                if composition_id is None and args.recipe == MANGA_COMPOSITION_RECIPE_ID:
                    raise InvalidDataError("composition recipe requires --composition-id")
                if composition_id is not None and denoise_permille is None:
                    raise InvalidDataError("composition render requires --denoise")
                if denoise_permille is not None and args.recipe != MANGA_COMPOSITION_RECIPE_ID:
                    raise InvalidDataError("--denoise requires the composition recipe")
                target = PanelRenderTargetV1(
                    direction_id=args.direction_id,
                    structural_manifest_id=args.structural_manifest_id,
                    page_number=args.page,
                    panel_id=_uuid(args.panel_id),
                )
            else:
                planned = (
                    args.concept_run_id is not None
                    or args.round is not None
                    or args.planned_brief_package_id is not None
                )
                if planned and (
                    args.concept_run_id is None
                    or args.round is None
                    or args.planned_brief_package_id is None
                ):
                    raise InvalidDataError("planned concept selectors are incomplete")
                source = ConceptRenderSourceV1(
                    visual_revision_id=(
                        None if args.visual_revision_id is None else _uuid(args.visual_revision_id)
                    ),
                    concept_run_id=(
                        None if args.concept_run_id is None else _uuid(args.concept_run_id)
                    ),
                    round=args.round,
                    planned_brief_package_id=args.planned_brief_package_id,
                )
                target = ConceptRenderTargetV1(
                    source=source,
                    brief_id=_uuid(args.brief_id),
                    brief_version=args.brief_version,
                    sheet=args.sheet,
                )
            options = RenderStartOptions(
                draft_id=_uuid(args.draft_id),
                target=target,
                recipe_id=args.recipe,
                model=args.model,
                model_version=args.model_version,
                seed=args.seed,
                width=args.width,
                height=args.height,
                parent_draft_id=(
                    None if args.regenerate_from is None else _uuid(args.regenerate_from)
                ),
                composition_id=composition_id,
                denoise_permille=denoise_permille,
            )
            result = render_start(args.project_root, options, env_file=args.env_file)
            print(
                json.dumps(
                    _render_payload(result.job),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0 if result.job.state in {"published", "stale", "failed", "cancelled"} else 2
        if args.render_command == "status":
            job = render_status(args.project_root, _uuid(args.draft_id))
            print(json.dumps(_render_payload(job), ensure_ascii=False, sort_keys=True))
            return 0
        if args.render_command == "resume":
            result = render_resume(args.project_root, _uuid(args.draft_id), env_file=args.env_file)
            print(json.dumps(_render_payload(result.job), ensure_ascii=False, sort_keys=True))
            return 0 if result.job.state in {"published", "stale", "failed", "cancelled"} else 2
        if args.render_command == "cancel":
            job = render_cancel(args.project_root, _uuid(args.draft_id), env_file=args.env_file)
            print(json.dumps(_render_payload(job), ensure_ascii=False, sort_keys=True))
            return 0 if job.state == "cancelled" else 2
        if args.render_command == "media":
            data = render_media(args.project_root, _uuid(args.draft_id), args.media_id)
            sys.stdout.buffer.write(data)
            return 0
        raise InvalidDataError("render command is invalid")
    except NemuError as error:
        return _render_failure(error, args.log_level)
    except ValueError:
        return _render_failure(InvalidDataError("render request is invalid"), args.log_level)


def _serve(args: argparse.Namespace) -> int:
    if args.print_openapi:
        document = local_api_openapi(args.port)
        print(json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return 0
    if not 0 <= args.port <= 65535:
        print("serve: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    if args.commands and args.reviewer_id is None:
        print(
            "serve: --commands requires an explicit --reviewer-id",
            file=sys.stderr,
        )
        return 2
    configure_logging(args.log_level)
    try:
        token, port, server = serve_local_api(
            args.project_root,
            port=args.port,
            commands=args.commands,
            reviewer_id=args.reviewer_id,
            bindings_path=args.bindings_file,
        )
    except NemuError as error:
        print(f"serve: {error.code}", file=sys.stderr)
        return 1
    print(f"NEMUGRAPH_API_PORT={port}", flush=True)
    print(f"NEMUGRAPH_API_TOKEN={token}", flush=True)
    exit_code = {"value": 0}

    def _stop(signum: int, frame: object) -> None:
        del frame
        exit_code["value"] = 130 if signum == signal.SIGINT else 0
        raise KeyboardInterrupt

    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()  # type: ignore[attr-defined]
    except KeyboardInterrupt:
        server.shutdown()  # type: ignore[attr-defined]
        return exit_code["value"]
    finally:
        signal.signal(signal.SIGINT, previous_int)
        signal.signal(signal.SIGTERM, previous_term)
    return 0


def _mvp_failure(error: NemuError, command: str) -> int:
    configure_logging("INFO")
    _LOGGER.warning(
        "mvp command failed",
        extra={
            "event": "mvp_command_failed",
            "command": command,
            "error_code": error.code,
        },
    )
    print(
        json.dumps(
            {"error_code": error.code, "message": error.message},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        file=sys.stderr,
    )
    return (
        2
        if error.code in _VALIDATION_CODES
        or error.code
        in {
            "workflow_conflict",
            "not_found",
        }
        else 1
    )


def _init_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    try:
        result = initialize_project(
            args.project_root,
            title=args.title,
            chapter_title=args.chapter_title,
            project_id=args.project_id,
            chapter_id=args.chapter_id,
        )
    except NemuError as error:
        return _mvp_failure(error, "init")
    print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
    return 0


def _catalog_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    if args.catalog_command is None:
        return 0
    try:
        result = bootstrap_catalog(
            args.project_root,
            expected_head=args.expected_head,
            assets_path=args.assets,
        )
    except NemuError as error:
        return _mvp_failure(error, "catalog-bootstrap")
    print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
    return 0


def _plan_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    try:
        result = plan_chapter(
            args.project_root,
            PlanOptions(
                run_id=args.run_id,
                chapter_id=args.chapter_id,
                revision_id=args.revision_id,
                script=args.script,
                story_only=args.story_only,
                continuity_input=args.continuity_input,
                visual_revision_id=args.visual_revision_id,
                scene_boundaries=args.scene_boundaries,
                scene_boundary_lines=tuple(args.scene_boundary_line or ()),
                max_pages=args.max_pages,
            ),
            env_file=args.env_file,
        )
    except NemuError as error:
        return _mvp_failure(error, "plan")
    print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if result.status in {"completed", "waiting"} else 2


def _build_command(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    try:
        payload = build_project(
            args.project_root,
            BuildOptions(
                mode=args.mode,
                direction_id=args.direction_id,
                preset=args.preset,
                structural_manifest_id=args.structural_manifest_id,
                page=args.page,
                panel_id=args.panel_id,
                draft_id=args.draft_id,
                recipe_id=args.recipe,
                model=args.model,
                model_version=args.model_version,
                seed=args.seed,
                width=args.width,
                height=args.height,
                regenerate_from=args.regenerate_from,
            ),
            env_file=args.env_file,
        )
    except NemuError as error:
        return _mvp_failure(error, "build")
    except ValueError:
        return _mvp_failure(InvalidDataError("build request is invalid"), "build")
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    state = payload.get("state")
    return 0 if state is None or state in {"published", "stale", "failed", "cancelled"} else 2


def _revise_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    try:
        status = revise_project(
            args.project_root,
            args.request_file,
            env_file=args.env_file,
        )
    except NemuError as error:
        return _mvp_failure(error, "revise")
    _emit_review_status(status)
    return 0 if status.status != "failed" else 2


def _review_command_mvp(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    if args.review_command is None:
        return 0
    try:
        if args.review_command == "status":
            _emit_review_status(review_status(args.project_root, args.run_id))
            return 0
        if args.review_command == "usage":
            _emit_review_usage(review_usage(args.project_root, args.run_id))
            return 0
        if args.review_command == "preview":
            manifest, data, media_type = review_preview(
                args.project_root,
                args.run_id,
                args.candidate,
                args.member,
            )
            if args.member is not None:
                sys.stdout.buffer.write(data)
                return 0
            payload = manifest.model_dump(mode="json")
            payload["digest"] = hashlib.sha256(data).hexdigest()
            payload["media_type"] = media_type
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0
        if args.review_command == "decide":
            status = review_decide(
                args.project_root,
                args.run_id,
                args.interrupt_id,
                args.decision_file,
            )
            _emit_review_status(status)
            return 0 if status.status != "failed" else 2
        if args.review_command == "render":
            status = review_render(
                args.project_root,
                args.run_id,
                args.requirement,
                env_file=args.env_file,
            )
            _emit_review_status(status)
            return 0 if status.status != "failed" else 2
        raise InvalidDataError("review command is invalid")
    except NemuError as error:
        return _mvp_failure(error, "review")


def _resume_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    try:
        if args.kind == "workflow":
            workflow_status = open_workflow_service(
                args.project_root,
                env_file=args.env_file,
            ).resume(
                args.id,
                ContinueRun(),
                script_path=args.script,
                continuity_input_path=args.continuity_input,
            )
            _emit_status(workflow_status)
            return 0 if workflow_status.status != "failed" else 2
        if args.kind == "review":
            if args.script is not None or args.continuity_input is not None:
                raise InvalidDataError("review resume does not accept source selectors")
            review_result = review_continue(args.project_root, args.id)
            _emit_review_status(review_result)
            return 0 if review_result.status != "failed" else 2
        if args.kind == "render":
            if args.script is not None or args.continuity_input is not None:
                raise InvalidDataError("render resume does not accept source selectors")
            result = render_resume(args.project_root, args.id, env_file=args.env_file)
            print(json.dumps(_render_payload(result.job), ensure_ascii=False, sort_keys=True))
            return 0 if result.job.state in {"published", "stale", "failed", "cancelled"} else 2
        raise InvalidDataError("resume kind is invalid")
    except NemuError as error:
        return _mvp_failure(error, "resume")


def _export_command(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    if args.page is not None and (type(args.page) is not int or args.page < 1):
        return _page_export_failure(
            PageExportError("invalid_data", "page export selector is invalid"),
            args.log_level,
        )
    if (args.accepted_review_id is None) != (args.accepted_manifest_sha256 is None):
        return _page_export_failure(
            PageExportError("invalid_data", "accepted export selectors are incomplete"),
            args.log_level,
        )
    try:
        if args.accepted_review_id is not None:
            assert args.accepted_manifest_sha256 is not None
            result = export_accepted_pages(
                args.project_root,
                structural_manifest_id=args.structural_manifest_id,
                inputs_path=args.inputs,
                accepted_review_id=args.accepted_review_id,
                accepted_manifest_sha256=args.accepted_manifest_sha256,
                page_number=args.page,
            )
        else:
            result = export_pages(
                args.project_root,
                structural_manifest_id=args.structural_manifest_id,
                inputs_path=args.inputs,
                page_number=args.page,
            )
    except PageExportError as error:
        return _page_export_failure(error, args.log_level)
    except NemuError as error:
        return _page_export_failure(PageExportError(error.code, error.message), args.log_level)
    except ValueError:
        return _page_export_failure(
            PageExportError("invalid_data", "page export request is invalid"),
            args.log_level,
        )
    payload: dict[str, object] = {
        "export_id": result.export_id,
        "manifest_path": result.manifest_path,
        "page_count": result.page_count,
    }
    if args.accepted_review_id is not None:
        payload["accepted_review_id"] = str(args.accepted_review_id)
        payload["accepted_manifest_sha256"] = args.accepted_manifest_sha256
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


def _editor_command(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    if args.editor_command is None:
        return 0
    if args.editor_command != "prepare":
        print("editor: unknown command", file=sys.stderr)
        return 2
    try:
        result = prepare_editor(
            args.project_root,
            EditorPrepareOptions(
                expected_head=args.expected_head,
                structural_manifest_id=args.structural_manifest_id,
                export_id=args.export_id,
                bindings_out=args.bindings_out,
                presets_path=args.presets,
            ),
        )
    except NemuError as error:
        return _mvp_failure(error, "editor-prepare")
    print(json.dumps(result.to_dict(), ensure_ascii=False, sort_keys=True))
    return 0


def _composition_failure(error: NemuError, command: str) -> int:
    configure_logging("INFO")
    _LOGGER.warning(
        "composition command failed",
        extra={
            "event": "composition_command_failed",
            "command": command,
            "error_code": error.code,
        },
    )
    payload: dict[str, object] = {
        "error_code": error.code,
        "message": error.message,
    }
    if isinstance(error, CompositionInvalidError):
        payload["reason"] = error.reason
    print(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        file=sys.stderr,
    )
    return 2 if error.code in _VALIDATION_CODES else 1


def _composition(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    if args.composition_command is None:
        return 0
    try:
        if args.composition_command == "propose":
            proposal = propose_composition(
                args.project_root,
                CompositionProposeOptions(
                    direction_id=args.direction_id,
                    structural_manifest_id=args.structural_manifest_id,
                    page_number=args.page,
                    panel_id=_uuid(args.panel_id),
                    input_path=args.composition_input,
                    width=args.width,
                    height=args.height,
                ),
            )
            print(
                json.dumps(
                    {
                        "composition_id": proposal.composition_id,
                        "guide_sha256": proposal.guide_sha256,
                        "plan_path": proposal.plan_path,
                        "guide_path": proposal.guide_path,
                        "element_count": len(proposal.composition.elements),
                        "unknown_count": len(proposal.composition.unknown_elements),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        if args.composition_command == "sketch":
            sketch = sketch_composition(
                args.project_root,
                CompositionSketchOptions(
                    direction_id=args.direction_id,
                    structural_manifest_id=args.structural_manifest_id,
                    page_number=args.page,
                    panel_id=_uuid(args.panel_id),
                    input_path=args.composition_input,
                    width=args.width,
                    height=args.height,
                    guide_path=args.guide,
                ),
            )
            print(
                json.dumps(
                    {
                        "composition_id": sketch.composition_id,
                        "guide_sha256": sketch.guide_sha256,
                        "guide_kind": sketch.composition.guide.kind,
                        "plan_path": sketch.plan_path,
                        "guide_path": sketch.guide_path,
                        "element_count": len(sketch.composition.elements),
                        "unknown_count": len(sketch.composition.unknown_elements),
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        if args.composition_command == "guide":
            sys.stdout.buffer.write(read_guide(args.project_root, args.composition_id))
            return 0
        if args.composition_command == "approve":
            approval = approve_composition(
                args.project_root,
                composition_id=args.composition_id,
                reviewer_id=_uuid(args.reviewer_id),
                note=args.note,
            )
            print(
                json.dumps(
                    approval.model_dump(mode="json"),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        if args.composition_command == "show":
            read_result = read_composition(args.project_root, args.composition_id)
            payload = read_result.composition.model_dump(mode="json")
            payload["composition_id"] = read_result.composition_id
            payload["approval_status"] = approval_status(
                read_result.composition, read_result.approvals
            )
            payload["approvals"] = [
                approval.model_dump(mode="json") for approval in read_result.approvals
            ]
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return 0
        raise InvalidDataError("composition command is invalid")
    except NemuError as error:
        return _composition_failure(error, "composition")
    except ValueError:
        return _composition_failure(
            InvalidDataError("composition request is invalid"), "composition"
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "config-check":
        return _config_check(args.env_file)
    if args.command == "workflow":
        return _workflow(args)
    if args.command == "render":
        return _render(args)
    if args.command == "composition":
        return _composition(args)
    if args.command == "structural-nemu":
        return _structural_nemu(args)
    if args.command == "page-export":
        return _page_export(args)
    if args.command == "serve":
        return _serve(args)
    if args.command == "init":
        return _init_command(args)
    if args.command == "catalog":
        return _catalog_command(args)
    if args.command == "plan":
        return _plan_command(args)
    if args.command == "build":
        return _build_command(args)
    if args.command == "revise":
        return _revise_command(args)
    if args.command == "review":
        return _review_command_mvp(args)
    if args.command == "resume":
        return _resume_command(args)
    if args.command == "export":
        return _export_command(args)
    if args.command == "editor":
        return _editor_command(args)

    parser.error(f"unknown command: {args.command}")
    return 2
