"""Durable panel-direction run, replay, publication, and migration coverage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from uuid import UUID

import pytest
import support

from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.domain.panel_direction import encode_page_direction
from nemu_graph.errors import (
    DirectionNotReadyError,
    NotFoundError,
    ProviderUnavailableError,
    StorageError,
    WorkflowConflictError,
    WorkflowInterruptedError,
)
from nemu_graph.generation.models import StructuredLLMRequest, StructuredLLMResult, TokenUsage
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository, _EffectStore
from nemu_graph.services.workflow_runs import ContinueRun
from nemu_graph.transport.workflow_runtime import (
    DirectionRedirectOptions,
    DirectionStartOptions,
    open_workflow_service,
    read_direction,
    read_panel_direction,
    redirect_panel_direction,
    start_panel_direction,
)

RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")


def _stage_payload(request: StructuredLLMRequest) -> dict[str, object]:
    for message in reversed(request.messages):
        if "<stage_input>" not in message.content:
            continue
        text = message.content
        start = text.index("<stage_input>") + len("<stage_input>")
        end = text.index("</stage_input>")
        return json.loads(text[start:end].strip())
    raise AssertionError("request has no stage input")


def _provider(calls: list[int], fail_page: int | None = None) -> FixtureLLMProvider:
    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        payload = _stage_payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        number = page["n"]
        assert isinstance(number, int)
        calls.append(number)
        if fail_page is not None and number == fail_page:
            raise ProviderUnavailableError("simulated provider outage")
        body = support.direction_reply_for_payload(
            payload,
            page_number=number,
            page_count=int(page["c"]),
            reveal_event_ids=page["r"],
        )
        redirect = payload.get("redirect")
        if isinstance(redirect, dict) and redirect.get("n"):
            first = next((panel for panel in body["b"] if panel["r"] == "story"), None)
            if first is not None:
                first["f"] = "close"
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=2,
        )

    return FixtureLLMProvider(factory=factory)


def _service(root: Path, calls: list[int], fail_page: int | None = None):
    provider = _provider(calls, fail_page)
    env_file = root / ".direction-test.env"
    env_file.write_text(
        "NEMU_GENERATION_INPUT_TOKEN_CEILING=32768\n"
        "NEMU_GENERATION_OUTPUT_TOKEN_CEILING=4096\n"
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


def _options() -> DirectionStartOptions:
    return DirectionStartOptions(
        run_id=RUN_ID,
        continuity_run_id=support.DIRECTION_CONTINUITY_RUN_ID,
        script_input="scripts/chapter.md",
        continuity_input="scripts/chapter-continuity.json",
    )


def test_direction_run_publishes_immutable_pages_and_usage(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    status = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert status.status == "completed"
    assert status.stage_statuses["load"] == "done"
    assert status.stage_statuses["direction"] == "done"
    for stage in ("script_parse", "narrative_plan", "continuity", "layout", "render"):
        assert status.stage_statuses[stage] == "skipped"
    assert sorted(calls) == list(range(1, len(ctx["plan"].pages) + 1))

    result = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    assert len(result.manifest.pages) == len(ctx["plan"].pages)
    assert len(result.direction_id) == 64
    assert result.manifest.parent_direction_id is None

    page = read_direction(ctx["workspace"].root, run_id=RUN_ID, page=1)
    assert page.page is not None and page.page.page_number == 1
    assert page.page_sha256 == page.manifest.pages[0].page_sha256

    usage = service.usage(RUN_ID)
    assert usage.generation_mode == "panel-direction"
    assert usage.stage_order == ("direction",)
    assert len(usage.units) == len(ctx["plan"].pages)


def test_later_page_failure_exposes_no_partial_artifact(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls, fail_page=2)
    status = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert status.status == "failed"
    assert status.error_code == ProviderUnavailableError.code
    with pytest.raises(DirectionNotReadyError):
        read_direction(ctx["workspace"].root, run_id=RUN_ID)


def test_relative_and_absolute_roots_resolve_same_runtime_storage(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    monkeypatch.chdir(tmp_path)
    relative = WorkflowRuntimeRepository(Path("./project"))
    absolute = WorkflowRuntimeRepository(ctx["workspace"].root)
    assert relative.paths == absolute.paths


def test_relative_project_root_reads_published_direction(tmp_path: Path, monkeypatch) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    assert start_panel_direction(ctx["workspace"].root, _options(), service).status == "completed"
    absolute = read_direction(ctx["workspace"].root, run_id=RUN_ID, page=1)
    monkeypatch.chdir(tmp_path)
    relative = read_direction(Path("./project"), run_id=RUN_ID, page=1)
    assert relative.direction_id == absolute.direction_id
    assert relative.page is not None and relative.page.page_number == 1
    assert relative.page_sha256 == absolute.page_sha256


def test_failed_direction_reads_as_not_ready_from_relative_root(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [], fail_page=1)
    status = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert status.status == "failed"
    monkeypatch.chdir(tmp_path)
    with pytest.raises(DirectionNotReadyError):
        read_direction(Path("project"), run_id=RUN_ID)
    with pytest.raises(DirectionNotReadyError):
        read_direction(
            Path("project"),
            run_id=UUID("11111111-1111-4111-8111-111111111111"),
        )


def test_seven_page_direction_workflow_completes_offline(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path, max_pages=7, pacing_weight=3)
    assert len(ctx["plan"].pages) == 7
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    status = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert status.status == "completed", (status.status, status.error_code)
    assert status.stage_statuses["direction"] == "done"
    assert sorted(calls) == list(range(1, 8))
    result = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    assert len(result.manifest.pages) == 7
    for page_number in range(1, 8):
        page = read_direction(ctx["workspace"].root, run_id=RUN_ID, page=page_number)
        assert page.page is not None
        assert page.page.page_number == page_number
        assert page.page_sha256 == result.manifest.pages[page_number - 1].page_sha256


def test_exact_replay_does_not_dispatch_again(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    first = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert first.status == "completed"
    dispatched = len(calls)
    second = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert second.status == "completed"
    assert len(calls) == dispatched


def test_publication_before_receipt_is_recovered_without_provider(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    real_put = _EffectStore.put
    raised = {"done": False}

    def flaky_put(self, receipt):
        if receipt.stage == "direction" and not raised["done"]:
            raised["done"] = True
            raise StorageError("simulated lost acknowledgment")
        return real_put(self, receipt)

    monkeypatch.setattr(_EffectStore, "put", flaky_put)
    with pytest.raises(WorkflowInterruptedError):
        start_panel_direction(ctx["workspace"].root, _options(), service)
    assert service.status(RUN_ID).status == "recoverable"
    dispatched = len(calls)
    resumed = service.resume(RUN_ID, ContinueRun())
    assert resumed.status == "completed"
    assert len(calls) == dispatched
    assert read_direction(ctx["workspace"].root, run_id=RUN_ID).direction_id


def test_corrupt_page_or_manifest_fails_readback(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute(
            "UPDATE workflow_direction_page SET payload = ? WHERE page_number = 1", (b"{}\n",)
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_direction(ctx["workspace"].root, run_id=RUN_ID, page=1)


def test_crash_after_a_committed_page_recovers_without_redispatch(
    tmp_path: Path, monkeypatch
) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    import nemu_graph.transport.workflow_runtime as transport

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
        start_panel_direction(ctx["workspace"].root, _options(), service)
    assert calls == [1]
    resumed = service.resume(RUN_ID, ContinueRun())
    assert resumed.status == "completed", (resumed.status, resumed.error_code)
    assert calls == [1, 2, 3]


def test_corrupt_seed_blocks_redirection(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute(
            "UPDATE workflow_direction_seed SET payload = ? WHERE page_number = 1", (b"{}\n",)
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        redirect_panel_direction(
            ctx["workspace"].root,
            DirectionRedirectOptions(
                run_id=UUID("eeeeeeee-1111-4111-8111-eeeeeeeeeeee"),
                parent_direction_id=parent.direction_id,
                page=2,
                note="Try a redirect.",
            ),
            service,
        )


def test_corrupt_manifest_fails_readback(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute(
            "UPDATE workflow_direction_manifest SET payload = ? WHERE direction_id = ?",
            (b"{}\n", parent.direction_id),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_direction(ctx["workspace"].root, run_id=RUN_ID)


def test_old_effects_database_migrates_direction_tables_on_write(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        for table in (
            "workflow_direction_publication",
            "workflow_direction_page",
            "workflow_direction_manifest",
            "workflow_direction_redirect",
            "workflow_direction_seed",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 7")
        connection.commit()
    finally:
        connection.close()
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open(initialize=False, migrate=False) as session:
        assert session.state.effects_schema_version == 7
    with repository.open(initialize=False, migrate=True) as session:
        assert session.state.effects_schema_version == 8
        assert session.direction_store.has_publication(RUN_ID) is False


def test_redirect_recomputes_one_page_and_preserves_siblings(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    parent_pages = {
        number: read_direction(ctx["workspace"].root, run_id=RUN_ID, page=number)
        for number in range(1, len(parent.manifest.pages) + 1)
    }
    calls.clear()
    child_run = UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
    child = redirect_panel_direction(
        ctx["workspace"].root,
        DirectionRedirectOptions(
            run_id=child_run,
            parent_direction_id=parent.direction_id,
            page=2,
            note="Push the reaction closer and hold the rain.",
        ),
        service,
    )
    assert child.status == "completed"
    assert calls == [2]
    child_result = read_direction(ctx["workspace"].root, run_id=child_run)
    assert child_result.manifest.parent_direction_id == parent.direction_id
    assert child_result.manifest.redirected_page_number == 2
    for number, parent_page in parent_pages.items():
        selected = read_direction(ctx["workspace"].root, run_id=child_run, page=number)
        if number == 2:
            assert selected.page_sha256 != parent_page.page_sha256
        else:
            assert selected.page_sha256 == parent_page.page_sha256
            assert selected.page is not None and parent_page.page is not None
            assert encode_page_direction(selected.page) == encode_page_direction(parent_page.page)
            assert [panel.id for panel in selected.page.panels] == [
                panel.id for panel in parent_page.page.panels
            ]
    assert (
        read_direction(ctx["workspace"].root, direction_id=parent.direction_id).direction_id
        == parent.direction_id
    )


def test_redirect_unknown_page_and_changed_note_fail_closed(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    with pytest.raises(NotFoundError):
        redirect_panel_direction(
            ctx["workspace"].root,
            DirectionRedirectOptions(
                run_id=UUID("aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"),
                parent_direction_id=parent.direction_id,
                page=99,
                note="Move this page.",
            ),
            service,
        )
    child_run = UUID("bbbbbbbb-1111-4111-8111-bbbbbbbbbbbb")
    redirect_panel_direction(
        ctx["workspace"].root,
        DirectionRedirectOptions(
            run_id=child_run,
            parent_direction_id=parent.direction_id,
            page=1,
            note="First note.",
        ),
        service,
    )
    with pytest.raises(WorkflowConflictError):
        redirect_panel_direction(
            ctx["workspace"].root,
            DirectionRedirectOptions(
                run_id=child_run,
                parent_direction_id=parent.direction_id,
                page=1,
                note="Changed note.",
            ),
            service,
        )


def test_inherited_page_can_be_redirected_again(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    calls: list[int] = []
    service = _service(ctx["workspace"].root, calls)
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    child_run = UUID("cccccccc-2222-4222-8222-cccccccccccc")
    redirect_panel_direction(
        ctx["workspace"].root,
        DirectionRedirectOptions(
            run_id=child_run,
            parent_direction_id=parent.direction_id,
            page=2,
            note="Closer reaction.",
        ),
        service,
    )
    child = read_direction(ctx["workspace"].root, run_id=child_run)
    calls.clear()
    grandchild_run = UUID("dddddddd-2222-4222-8222-dddddddddddd")
    status = redirect_panel_direction(
        ctx["workspace"].root,
        DirectionRedirectOptions(
            run_id=grandchild_run,
            parent_direction_id=child.direction_id,
            page=2,
            note="Even closer again.",
        ),
        service,
    )
    assert status.status == "completed"
    assert calls == [2]
    grandchild = read_direction(ctx["workspace"].root, run_id=grandchild_run)
    assert grandchild.manifest.parent_direction_id == child.direction_id
    assert grandchild.manifest.pages[0].page_sha256 == child.manifest.pages[0].page_sha256


def test_readback_needs_no_authoring_inputs_or_provider(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    (ctx["workspace"].root / "scripts" / "chapter.md").unlink()
    (ctx["workspace"].root / "scripts" / "chapter-continuity.json").unlink()
    result = read_direction(ctx["workspace"].root, run_id=RUN_ID, page=1)
    assert result.page is not None
    assert result.direction_id


def test_direction_registration_rolls_back_the_run_row(tmp_path: Path, monkeypatch) -> None:
    import nemu_graph.repositories.workflow_sqlite as sqlite_store

    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    real = sqlite_store._insert_direction_registration

    def fail(*args, **kwargs):
        del args, kwargs
        raise StorageError("simulated registration failure")

    monkeypatch.setattr(sqlite_store, "_insert_direction_registration", fail)
    with pytest.raises(StorageError):
        start_panel_direction(ctx["workspace"].root, _options(), service)
    monkeypatch.setattr(sqlite_store, "_insert_direction_registration", real)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        row = connection.execute(
            "SELECT 1 FROM workflow_run WHERE run_id = ?", (str(RUN_ID),)
        ).fetchone()
        seeds = connection.execute(
            "SELECT 1 FROM workflow_direction_seed WHERE run_id = ?", (str(RUN_ID),)
        ).fetchone()
    finally:
        connection.close()
    assert row is None
    assert seeds is None


def test_reads_require_a_matching_receipt_and_fail_closed(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("DELETE FROM workflow_effect WHERE run_id = ?", (str(RUN_ID),))
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(DirectionNotReadyError):
        read_direction(ctx["workspace"].root, run_id=RUN_ID)
    with pytest.raises(DirectionNotReadyError):
        read_direction(ctx["workspace"].root, direction_id=parent.direction_id)

    from nemu_graph.services.workflow_effects import derive_artifact_id

    connection = sqlite3.connect(effects)
    try:
        row = connection.execute(
            "SELECT effect_key FROM workflow_direction_publication WHERE run_id = ?",
            (str(RUN_ID),),
        ).fetchone()
        run = connection.execute(
            "SELECT revision_id FROM workflow_run WHERE run_id = ?", (str(RUN_ID),)
        ).fetchone()
        assert row is not None and run is not None
        payload = b"{}\n"
        connection.execute(
            "INSERT INTO workflow_effect (effect_key, artifact_id, run_id, revision_id, "
            "stage, payload_sha256, payload) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                row[0],
                str(derive_artifact_id(str(row[0]))),
                str(RUN_ID),
                run[0],
                "direction",
                hashlib.sha256(payload).hexdigest(),
                payload,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_direction(ctx["workspace"].root, run_id=RUN_ID)


def test_content_id_skips_pending_links_in_uuid_order(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    parent = read_direction(ctx["workspace"].root, run_id=RUN_ID)
    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    pending_run = UUID("00000000-0000-4000-8000-000000000001")
    connection = sqlite3.connect(effects)
    try:
        connection.execute(
            "INSERT INTO workflow_direction_publication "
            "(run_id, effect_key, direction_id, parent_direction_id, redirected_page_number) "
            "VALUES (?, ?, ?, NULL, NULL)",
            (str(pending_run), "0" * 64, parent.direction_id),
        )
        connection.commit()
    finally:
        connection.close()
    selected = read_direction(ctx["workspace"].root, direction_id=parent.direction_id)
    assert selected.direction_id == parent.direction_id

    connection = sqlite3.connect(effects)
    try:
        connection.execute(
            "DELETE FROM workflow_direction_publication WHERE run_id = ?", (str(RUN_ID),)
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(DirectionNotReadyError):
        read_direction(ctx["workspace"].root, direction_id=parent.direction_id)


def test_documented_read_panel_direction_entry_point(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    service = _service(ctx["workspace"].root, [])
    start_panel_direction(ctx["workspace"].root, _options(), service)
    result = read_panel_direction(ctx["workspace"].root, run_id=RUN_ID, page=1)
    assert result.page is not None
    assert result.direction_id
    assert result.page_sha256


def test_direction_failure_persists_alias_level_findings(tmp_path: Path) -> None:
    ctx = support.publish_direction_context_fixture(tmp_path)
    target: dict[str, int | None] = {"page": None}

    def factory(request: StructuredLLMRequest, execution: ExecutionControl) -> StructuredLLMResult:
        del execution
        payload = _stage_payload(request)
        page = payload["page"]
        assert isinstance(page, dict)
        number = int(page["n"])
        body = support.direction_reply_for_payload(
            payload,
            page_number=number,
            page_count=int(page["c"]),
            reveal_event_ids=page["r"],
        )
        beats = payload["beats"]
        assert isinstance(beats, list)
        if target["page"] is None and len(beats) > 1:
            target["page"] = number
        if target["page"] == number:
            story = next(panel for panel in body["b"] if panel["r"] == "story")
            story["b"] = [story["b"][0]]
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=80, output_tokens=40, total_tokens=120),
            latency_ms=1,
        )

    provider = FixtureLLMProvider(factory=factory)
    env_file = ctx["workspace"].root / ".direction-findings.env"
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
    status = start_panel_direction(ctx["workspace"].root, _options(), service)
    assert status.status == "failed"
    assert target["page"] is not None

    effects = ctx["workspace"].root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        rows = connection.execute(
            "SELECT findings FROM workflow_story_plan_attempt_finding"
        ).fetchall()
    finally:
        connection.close()
    findings: list[dict[str, object]] = []
    for row in rows:
        encoded = row[0]
        assert isinstance(encoded, (bytes, bytearray))
        payload = json.loads(bytes(encoded).decode("utf-8"))
        findings.extend(payload["findings"])
    finding = next(item for item in findings if item["code"] == "beat_coverage")
    assert finding["category"] in {"missing_beats", "coverage_mismatch"}
    assert finding["invariant"] == "beat.coverage.exact_once_in_order"
    assert finding["panel_index"] == 0
    assert finding["expected_beat_range"]
    assert finding["actual_beat_aliases"]
