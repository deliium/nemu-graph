"""Installed ``nemu`` command-line entry point."""

from __future__ import annotations

import argparse
import importlib.metadata
import logging
from collections.abc import Sequence
from pathlib import Path

from nemu_graph.errors import ConfigError
from nemu_graph.logging import configure_logging
from nemu_graph.settings import load_settings

_LOGGER = logging.getLogger("nemu_graph.cli")


def _distribution_version() -> str:
    return importlib.metadata.version("nemu-graph")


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


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "config-check":
        return _config_check(args.env_file)

    parser.error(f"unknown command: {args.command}")
    return 2
