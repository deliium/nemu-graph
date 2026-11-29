"""Installed ``nemu`` command-line entry point."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from nemu_graph.errors import ConfigError, NemuError, WorkflowInterruptedError
from nemu_graph.logging import configure_logging
from nemu_graph.settings import load_settings
from nemu_graph.transport.workflow_runtime import (
    ApprovalResume,
    ContinueRun,
    StartWorkflow,
    WorkflowStatus,
    open_workflow_service,
)

_LOGGER = logging.getLogger("nemu_graph.cli")

_VALIDATION_CODES = frozenset({"invalid_data", "not_found", "workflow_conflict"})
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
    _build_workflow_parser(subparsers)
    return parser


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
    return 2 if error.code in _VALIDATION_CODES else 1


def _workflow(args: argparse.Namespace) -> int:
    configure_logging(args.log_level)
    if args.workflow_command is None:
        return 0

    try:
        if args.workflow_command == "start":
            service = open_workflow_service(args.project_root)
            start_request = StartWorkflow(
                run_id=_uuid(args.run_id),
                project_id=_uuid(args.project_id),
                chapter_id=_uuid(args.chapter_id),
                revision_id=_uuid(args.revision_id),
                mode=args.mode,
                develop_concept=args.concept,
                require_concept_approval=args.require_concept_approval,
                retry_budget=args.retry_budget,
            )
            _emit_status(service.start(start_request))
            return 0

        if args.workflow_command == "status":
            service = open_workflow_service(args.project_root)
            _emit_status(service.status(_uuid(args.run_id), history_limit=args.history))
            return 0

        if args.workflow_command == "resume":
            if args.continue_run:
                if args.decision is not None:
                    raise ValueError("--decision requires --interrupt-id")
                resume_request: ApprovalResume | ContinueRun = ContinueRun()
            else:
                if args.interrupt_id is None or args.decision is None:
                    raise ValueError("--interrupt-id and --decision are required together")
                resume_request = ApprovalResume(
                    interrupt_id=args.interrupt_id,
                    decision=args.decision,
                )
            service = open_workflow_service(args.project_root)
            _emit_status(service.resume(_uuid(args.run_id), resume_request))
            return 0
    except ValueError as error:
        configure_logging(args.log_level)
        _LOGGER.error(
            "workflow input invalid",
            extra={
                "event": "workflow_invalid",
                "command": "workflow",
                "error_code": "invalid_data",
            },
        )
        print(f"nemu: invalid_data: {error}", file=sys.stderr)
        return 2
    except NemuError as error:
        return _workflow_failure(error, args.log_level)
    except Exception:
        return _workflow_failure(WorkflowInterruptedError(), args.log_level)

    return 2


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

    parser.error(f"unknown command: {args.command}")
    return 2
