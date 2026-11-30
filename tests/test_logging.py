"""Structured logging tests."""

from __future__ import annotations

import io
import json
import logging
from datetime import datetime

from nemu_graph.logging import configure_logging


def _records(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_json_encoding_uses_only_allowed_context() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    logger = logging.getLogger("nemu_graph")

    logger.debug(
        "safe message",
        extra={
            "event": "config_validated",
            "command": "config-check",
            "secret": "do-not-log",
            "deepseek_api_key": "do-not-log-either",
        },
    )
    logger.info(
        "another message",
        extra={
            "event": "revision_committed",
            "project_id": "project-1",
            "revision_id": "revision-1",
            "operation": "commit",
            "duration_ms": 12,
        },
    )

    records = _records(stream)
    assert len(records) == 2
    assert records[0] == {
        "ts": records[0]["ts"],
        "level": "DEBUG",
        "event": "config_validated",
        "command": "config-check",
    }
    assert records[1]["level"] == "INFO"
    assert records[1]["event"] == "revision_committed"
    assert records[1]["project_id"] == "project-1"
    assert records[1]["revision_id"] == "revision-1"
    assert records[1]["operation"] == "commit"
    assert records[1]["duration_ms"] == 12
    assert "secret" not in records[0]
    assert "deepseek_api_key" not in records[0]
    assert "do-not-log" not in stream.getvalue()
    datetime.fromisoformat(str(records[0]["ts"]))


def test_severity_filtering() -> None:
    stream = io.StringIO()
    configure_logging("WARNING", stream)
    logger = logging.getLogger("nemu_graph")

    logger.info("hidden", extra={"event": "hidden_event"})
    logger.warning("visible", extra={"event": "visible_event"})

    records = _records(stream)
    assert [record["event"] for record in records] == ["visible_event"]


def test_repeated_setup_replaces_the_handler() -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream)
    configure_logging("INFO", stream)
    logger = logging.getLogger("nemu_graph")

    logger.info("once", extra={"event": "setup"})

    assert len(_records(stream)) == 1


def test_exception_text_and_messages_are_never_serialized() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    logger = logging.getLogger("nemu_graph")

    try:
        raise RuntimeError("raw-exception-secret")
    except RuntimeError:
        logger.error(
            "message-with-prompt-secret",
            exc_info=True,
            extra={"event": "provider_failed", "error_code": "provider_unavailable"},
        )

    output = stream.getvalue()
    assert "raw-exception-secret" not in output
    assert "message-with-prompt-secret" not in output
    record = _records(stream)[0]
    assert record["event"] == "provider_failed"
    assert record["error_code"] == "provider_unavailable"


def test_other_library_loggers_are_left_alone() -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream)
    foreign = logging.getLogger("httpx")
    assert foreign.handlers == []
    assert foreign.propagate is True


def test_workflow_context_keys_are_allowlisted_and_secrets_are_not() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    logger = logging.getLogger("nemu_graph")

    logger.info(
        "workflow advanced",
        extra={
            "event": "workflow_resumed",
            "command": "workflow",
            "run_id": "run-1",
            "stage": "concept_approval",
            "status": "interrupted",
            "retries_remaining": 1,
            "mode": "structural",
            "decision": "approve",
            "payload": {"private": "do-not-log"},
            "traceback": "do-not-log",
        },
    )

    payload = _records(stream)[0]
    assert payload["run_id"] == "run-1"
    assert payload["stage"] == "concept_approval"
    assert payload["status"] == "interrupted"
    assert payload["retries_remaining"] == 1
    assert payload["mode"] == "structural"
    assert "decision" not in payload
    assert "payload" not in payload
    assert "traceback" not in payload
    assert "do-not-log" not in stream.getvalue()


def test_generation_attempt_fields_are_allowlisted_scalars() -> None:
    stream = io.StringIO()
    configure_logging("DEBUG", stream)
    logger = logging.getLogger("nemu_graph")

    logger.debug(
        "generation attempt started",
        extra={
            "event": "generation_attempt_started",
            "stage": "script_parse",
            "attempt": 2,
            "variant": "repair",
            "disposition": "completed",
            "completeness": "partial",
            "prompt": "do-not-log-prompt",
            "output": {"secret": "do-not-log"},
        },
    )

    record = _records(stream)[0]
    assert record["attempt"] == 2
    assert record["variant"] == "repair"
    assert record["disposition"] == "completed"
    assert record["completeness"] == "partial"
    assert "prompt" not in record
    assert "output" not in record
    assert "do-not-log" not in stream.getvalue()
