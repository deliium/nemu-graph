"""Structured JSON Lines logging for NemuGraph.

Only a fixed allowlist of contextual fields is serialized. Messages, exception
text, URLs, paths, prompts, and credentials are never written by this formatter.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import TextIO
from uuid import UUID

LOGGER_NAME = "nemu_graph"
_ALLOWED_CONTEXT = (
    "command",
    "error_code",
    "backend",
    "project_id",
    "revision_id",
    "operation",
    "duration_ms",
    "artifact_id",
    "blob_id",
    "kind",
    "entity_id",
    "document_kind",
    "version",
    "run_id",
    "stage",
    "status",
    "retries_remaining",
    "mode",
    "attempt",
    "attempts",
    "variant",
    "disposition",
    "completeness",
    "round",
    "omitted_count",
)
_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


class JsonLinesFormatter(logging.Formatter):
    """Serialize one safe JSON object per log record."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "event": getattr(record, "event", "unspecified"),
        }
        for field in _ALLOWED_CONTEXT:
            if hasattr(record, field):
                value = getattr(record, field)
                payload[field] = str(value) if isinstance(value, UUID) else value
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def configure_logging(level: str, stream: TextIO | None = None) -> None:
    """Own the ``nemu_graph`` logger and emit JSON Lines to ``stream``.

    Repeated calls replace the package handler instead of adding duplicates.
    Other libraries' loggers are not modified.
    """

    numeric_level = _LEVELS.get(level.upper(), logging.INFO)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(numeric_level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    handler = logging.StreamHandler(stream)
    handler.setLevel(numeric_level)
    handler.setFormatter(JsonLinesFormatter())
    logger.addHandler(handler)
