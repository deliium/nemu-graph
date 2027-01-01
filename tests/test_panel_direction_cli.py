"""CLI entry points for direction start, redirect validation, and readback."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph import cli
from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.errors import NotFoundError, ProviderUnavailableError, WorkflowConflictError
from nemu_graph.generation.models import StructuredLLMRequest, StructuredLLMResult, TokenUsage
from nemu_graph.generation.stages import estimate_input_tokens
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.services.workflow_runs import ContinueRun
from nemu_graph.transport.workflow_runtime import (
    DirectionRedirectOptions,
    DirectionStartOptions,
    open_workflow_service,
    read_direction,
    redirect_panel_direction,
    start_panel_direction,
)

RUN_ID = UUID("abababab-abab-4bab-8bab-abababababab")


def _payload(request: StructuredLLMRequest) -> dict[str, object]:
    for message in reversed(request.messages):
        if "<stage_input>" in message.content:
            text = message.content
            start = text.index("<stage_input>") + len("<stage_input>")
            end = text.index("</stage_input>")
            return json.loads(text[start:end].strip())
    raise AssertionError("request has no stage input")


def _publish(tmp_path: Path):
    ctx = support.publish_direction_context_fixture(tmp_path)

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        payload = _payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        body = support.direction_reply_for_payload(
            payload,
            page_number=int(page["n"]),
            page_count=int(page["c"]),
            reveal_event_ids=page["r"],
        )
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=1,
        )

    provider = FixtureLLMProvider(factory=factory)
    env_file = ctx["workspace"].root / ".direction-cli.env"
    env_file.write_text(
        "NEMU_GENERATION_INPUT_TOKEN_CEILING=32768\n"
        "NEMU_GENERATION_OUTPUT_TOKEN_CEILING=4096\n"
        "NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE=60\n"
        "NEMU_GENERATION_TOKEN_LIMIT_PER_MINUTE=1000000\n",
        encoding="utf-8",
    )
    service = open_workflow_service(
        ctx["workspace"].root,
        env_file=env_file,
        provider_factory=lambda: provider,
        provider_backend="fixture",
    )
    status = start_panel_direction(
        ctx["workspace"].root,
        DirectionStartOptions(
            run_id=RUN_ID,
            continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
            script_input="scripts/chapter.md",
            continuity_input="scripts/chapter-continuity.json",
        ),
        service,
    )
    assert status.status == "completed"
    return ctx


def _emit(argv: list[str], capsys) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_direction_read_renders_verified_manifest_and_page(tmp_path: Path, capsys) -> None:
    ctx = _publish(tmp_path)
    root = str(ctx["workspace"].root)
    code, out, err = _emit(
        ["workflow", "direction", "--project-root", root, "--run-id", str(RUN_ID)],
        capsys,
    )
    assert code == 0, err
    manifest = json.loads(out)
    assert manifest["direction_id"]
    assert manifest["manifest"]["pages"]

    code, out, err = _emit(
        [
            "workflow",
            "direction",
            "--project-root",
            root,
            "--direction-id",
            manifest["direction_id"],
            "--page",
            "1",
        ],
        capsys,
    )
    assert code == 0, err
    page = json.loads(out)
    assert page["page_number"] == 1
    assert page["page_sha256"] == manifest["manifest"]["pages"][0]["page_sha256"]


def test_direction_read_survives_removed_authoring_inputs(tmp_path: Path, capsys) -> None:
    ctx = _publish(tmp_path)
    root = str(ctx["workspace"].root)
    (ctx["workspace"].root / "scripts" / "chapter.md").unlink()
    (ctx["workspace"].root / "scripts" / "chapter-continuity.json").unlink()
    code, out, err = _emit(
        [
            "workflow",
            "direction",
            "--project-root",
            root,
            "--run-id",
            str(RUN_ID),
            "--page",
            "1",
        ],
        capsys,
    )
    assert code == 0, err
    assert json.loads(out)["page_number"] == 1


def test_direction_not_ready_and_selector_validation(tmp_path: Path, capsys) -> None:
    ctx = _publish(tmp_path)
    root = str(ctx["workspace"].root)
    code, _, err = _emit(
        [
            "workflow",
            "direction",
            "--project-root",
            root,
            "--run-id",
            "11111111-1111-4111-8111-111111111111",
        ],
        capsys,
    )
    assert code == 2
    assert "direction_not_ready" in err

    with pytest.raises(SystemExit):
        cli.main(
            [
                "workflow",
                "direction",
                "--project-root",
                root,
                "--run-id",
                str(RUN_ID),
                "--direction-id",
                "0" * 64,
            ]
        )


def test_direction_read_does_not_open_a_service(tmp_path: Path, capsys, monkeypatch) -> None:
    ctx = _publish(tmp_path)

    def exploding(*args, **kwargs):
        raise AssertionError("read must not assemble a provider service")

    monkeypatch.setattr(cli, "open_workflow_service", exploding)
    code, out, err = _emit(
        [
            "workflow",
            "direction",
            "--project-root",
            str(ctx["workspace"].root),
            "--run-id",
            str(RUN_ID),
        ],
        capsys,
    )
    assert code == 0, err
    assert json.loads(out)["direction_id"]


def _default_service(root: Path, factory):
    provider = FixtureLLMProvider(factory=factory)
    env_file = root / ".direction-default.env"
    env_file.write_text(
        "NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE=60\n"
        "NEMU_GENERATION_TOKEN_LIMIT_PER_MINUTE=1000000\n",
        encoding="utf-8",
    )
    return open_workflow_service(
        root,
        env_file=env_file,
        provider_factory=lambda: provider,
        provider_backend="fixture",
    )


def _valid_reply(payload) -> dict[str, object]:
    page = payload["page"]
    assert isinstance(page, dict)
    return support.direction_reply_for_payload(
        payload,
        page_number=int(page["n"]),
        page_count=int(page["c"]),
        reveal_event_ids=page["r"],
    )


def test_direction_cli_accepts_relative_project_root(tmp_path: Path, capsys, monkeypatch) -> None:
    _publish(tmp_path)
    monkeypatch.chdir(tmp_path)
    code, out, err = _emit(
        ["workflow", "direction", "--project-root", "./project", "--run-id", str(RUN_ID)],
        capsys,
    )
    assert code == 0, err
    assert json.loads(out)["direction_id"]

    code, _, err = _emit(
        [
            "workflow",
            "direction",
            "--project-root",
            "./project",
            "--run-id",
            "11111111-1111-4111-8111-111111111111",
        ],
        capsys,
    )
    assert code == 2
    assert "direction_not_ready" in err
    assert "escapes_root" not in err


def test_direction_cli_relative_failed_run_is_not_a_filesystem_error(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)

    def failing(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del request, execution
        raise ProviderUnavailableError("simulated provider outage")

    service = _default_service(ctx["workspace"].root, failing)
    status = start_panel_direction(
        ctx["workspace"].root,
        DirectionStartOptions(
            run_id=RUN_ID,
            continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
            script_input="scripts/chapter.md",
            continuity_input="scripts/chapter-continuity.json",
        ),
        service,
    )
    assert status.status == "failed"
    monkeypatch.chdir(tmp_path)
    code, _, err = _emit(
        ["workflow", "direction", "--project-root", "project", "--run-id", str(RUN_ID)],
        capsys,
    )
    assert code == 2
    assert "direction_not_ready" in err
    assert "escapes_root" not in err


def test_default_policy_completes_initial_and_redirect_with_repair(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    estimates: list[int] = []
    calls: list[int] = []
    repaired = {"done": False}

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        estimates.append(estimate_input_tokens(request.messages))
        payload = _payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        calls.append(int(page["n"]))
        if not repaired["done"]:
            repaired["done"] = True
            body: dict[str, object] = {"schema_version": 1, "b": []}
        else:
            body = _valid_reply(payload)
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=1,
        )

    service = _default_service(ctx["workspace"].root, factory)
    status = start_panel_direction(
        ctx["workspace"].root,
        DirectionStartOptions(
            run_id=RUN_ID,
            continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
            script_input="scripts/chapter.md",
            continuity_input="scripts/chapter-continuity.json",
        ),
        service,
    )
    assert status.status == "completed", (status.status, status.error_code)
    assert repaired["done"] is True
    # The default input ceiling is 5120; the first dispatch of each page keeps
    # 256 tokens in reserve so a repair hint still fits.
    assert estimates and max(estimates) <= 5120
    assert estimates[0] <= 5120 - 256
    assert sorted(set(calls)) == sorted(set(range(1, len(ctx["plan"].pages) + 1)))

    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    estimates.clear()
    calls.clear()
    child = redirect_panel_direction(
        ctx["workspace"].root,
        DirectionRedirectOptions(
            run_id=UUID("abababab-2222-4222-8222-abababababab"),
            parent_direction_id=parent.direction_id,
            page=2,
            note="Push the reaction closer and hold the rain.",
        ),
        service,
    )
    assert child.status == "completed", (child.status, child.error_code)
    assert calls == [2]
    assert estimates and max(estimates) <= 5120


def test_repeated_start_replays_moved_bytes_and_rejects_changed_inputs(
    tmp_path: Path,
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        payload = _payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        calls.append(int(page["n"]))
        return StructuredLLMResult(
            text=json.dumps(_valid_reply(payload), ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=1,
        )

    service = _default_service(ctx["workspace"].root, factory)
    options = DirectionStartOptions(
        run_id=RUN_ID,
        continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
        script_input="scripts/chapter.md",
        continuity_input="scripts/chapter-continuity.json",
    )
    assert start_panel_direction(ctx["workspace"].root, options, service).status == "completed"
    dispatched = list(calls)
    source = ctx["workspace"].root / "scripts" / "chapter.md"
    moved = ctx["workspace"].root / "scripts" / "chapter-copy.md"
    moved.write_bytes(source.read_bytes())
    replayed = start_panel_direction(
        ctx["workspace"].root,
        DirectionStartOptions(
            run_id=RUN_ID,
            continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
            script_input="scripts/chapter-copy.md",
            continuity_input="scripts/chapter-continuity.json",
        ),
        service,
    )
    assert replayed.status == "completed"
    assert calls == dispatched

    source.write_bytes(source.read_bytes() + b"\nchanged")
    with pytest.raises(WorkflowConflictError):
        start_panel_direction(ctx["workspace"].root, options, service)

    source.unlink()
    with pytest.raises(NotFoundError):
        start_panel_direction(ctx["workspace"].root, options, service)


def test_resume_after_source_removal_and_incompatible_settings(tmp_path: Path, monkeypatch) -> None:
    import nemu_graph.transport.workflow_runtime as transport

    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        payload = _payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        calls.append(int(page["n"]))
        return StructuredLLMResult(
            text=json.dumps(_valid_reply(payload), ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=1,
        )

    service = _default_service(ctx["workspace"].root, factory)
    script = ctx["workspace"].root / "scripts" / "chapter.md"
    evidence = ctx["workspace"].root / "scripts" / "chapter-continuity.json"
    script_bytes = script.read_bytes()
    evidence_bytes = evidence.read_bytes()
    real_materialize = transport.materialize_direction_page
    crashed = {"done": False}

    def crash_after_first(seed, decision):
        page = real_materialize(seed, decision)
        if seed.page_number == 1 and not crashed["done"]:
            crashed["done"] = True
            raise KeyboardInterrupt
        return page

    monkeypatch.setattr(transport, "materialize_direction_page", crash_after_first)
    with pytest.raises(KeyboardInterrupt):
        start_panel_direction(
            ctx["workspace"].root,
            DirectionStartOptions(
                run_id=RUN_ID,
                continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
                script_input="scripts/chapter.md",
                continuity_input="scripts/chapter-continuity.json",
            ),
            service,
        )
    script.unlink()
    evidence.unlink()
    resumed = service.resume(RUN_ID, ContinueRun())
    assert resumed.status == "completed"
    assert calls == [1, 2, 3]

    # A different policy cannot authorize a new paid dispatch on resume.
    script.write_bytes(script_bytes)
    evidence.write_bytes(evidence_bytes)
    second_run = UUID("abababab-3333-4333-8333-abababababab")
    crashed["done"] = False
    calls.clear()
    with pytest.raises(KeyboardInterrupt):
        start_panel_direction(
            ctx["workspace"].root,
            DirectionStartOptions(
                run_id=second_run,
                continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
                script_input="scripts/chapter.md",
                continuity_input="scripts/chapter-continuity.json",
            ),
            service,
        )
    dispatched = list(calls)
    env_file = ctx["workspace"].root / ".direction-changed.env"
    env_file.write_text(
        "NEMU_GENERATION_INPUT_TOKEN_CEILING=8192\n"
        "NEMU_GENERATION_OUTPUT_TOKEN_CEILING=2048\n"
        "NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE=60\n"
        "NEMU_GENERATION_TOKEN_LIMIT_PER_MINUTE=1000000\n",
        encoding="utf-8",
    )
    changed = open_workflow_service(
        ctx["workspace"].root,
        env_file=env_file,
        provider_factory=lambda: FixtureLLMProvider(factory=factory),
        provider_backend="fixture-changed",
    )
    with pytest.raises(WorkflowConflictError):
        changed.resume(second_run, ContinueRun())
    assert calls == dispatched
