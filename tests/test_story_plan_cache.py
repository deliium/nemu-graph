"""Durable story-planning units, cross-run reuse, and v5 migration."""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
import support

from nemu_graph.domain.story_plan import StoryPlanOptions
from nemu_graph.errors import StorageError, StoryPlanFailedError, WorkflowInterruptedError
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_runs import ContinueRun, StartWorkflow
from nemu_graph.transport.workflow_runtime import open_workflow_service, read_story_plan
from nemu_graph.workflows.workflow_nodes import StageNodes

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def prepare(tmp_path: Path):
    workspace, revision_id = support.publish_example_project(tmp_path)
    scripts = workspace.root / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(FIXTURES / "chapter-story-plan.md", scripts / "chapter.md")
    return workspace, revision_id


def provider(factory=None) -> FixtureLLMProvider:
    return FixtureLLMProvider(factory=factory or support.story_plan_reply_factory)


def start(
    service,
    workspace,
    revision_id,
    *,
    run_id=None,
    options: StoryPlanOptions | None = None,
):
    run_id = run_id or uuid4()
    request = StartWorkflow(
        run_id=run_id,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="story-plan",
        story_options=options or StoryPlanOptions(max_pages=4),
    )
    status = service.start(request, script_path="scripts/chapter.md")
    return run_id, status


def test_second_run_reuses_all_units(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    first_run, first_status = start(service, workspace, revision_id)
    assert first_status.status == "completed"
    dispatched = llm.call_count
    assert dispatched == 5

    second_run, second_status = start(service, workspace, revision_id)
    assert second_status.status == "completed"
    assert llm.call_count == dispatched
    first = read_story_plan(workspace.root, run_id=first_run)
    second = read_story_plan(workspace.root, run_id=second_run)
    assert first.plan_id == second.plan_id


def test_failed_scene_unit_replays_failure_and_reuses_committed_units(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("NEMU_GENERATION_REQUEST_LIMIT_PER_MINUTE", "600")
    monkeypatch.setenv("NEMU_GENERATION_TOKEN_LIMIT_PER_MINUTE", "10000000")
    workspace, revision_id = prepare(tmp_path)
    state = {"fail": True, "scenes": []}

    def factory(request, execution):
        message, context = support.story_plan_stage_context(request)
        if "Stage: segment_unheaded_v1" in message:
            return support.story_plan_reply_factory(request, execution)
        label = str(context["scene"]["label"])
        state["scenes"].append(label)
        if state["fail"] and label == "Evening street":
            events = context["events"]
            body = {
                "schema_version": 1,
                "beats": [
                    {
                        "event_ids": [event["event_id"]],
                        "dialogue_ids": ([event["dialogue_id"]] if "dialogue_id" in event else []),
                    }
                    for event in events
                ],
                "dialogue": "The rain rewrites her line.",
            }
            return support.story_plan_llm_result(body)
        return support.story_plan_reply_factory(request, execution)

    llm = FixtureLLMProvider(factory=factory)
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    first_run = uuid4()
    with monkeypatch.context() as patch:

        def interrupted_fail(self, state, stage, code):
            raise WorkflowInterruptedError()

        patch.setattr(StageNodes, "_fail", interrupted_fail)
        with pytest.raises(WorkflowInterruptedError):
            start(service, workspace, revision_id, run_id=first_run)
    with pytest.raises(StoryPlanFailedError) as caught:
        read_story_plan(workspace.root, run_id=first_run)
    assert caught.value.failure_code == "dialogue_rewrite"
    first_calls = list(state["scenes"])
    assert first_calls.count("Bus stop") == 1
    assert first_calls.count("Evening street") >= 1

    resumed = service.resume(first_run, ContinueRun(), script_path="scripts/chapter.md")
    assert resumed.status == "failed"
    assert resumed.error_code == "dialogue_rewrite"
    assert state["scenes"] == first_calls

    state["fail"] = False
    state["scenes"].clear()
    second_run, second_status = start(service, workspace, revision_id)
    assert second_status.status == "completed"
    assert state["scenes"] == ["Evening street"]
    assert read_story_plan(workspace.root, run_id=second_run).plan.dialogue


def test_page_cap_change_does_not_dispatch(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    start(service, workspace, revision_id, options=StoryPlanOptions(max_pages=4))
    dispatched = llm.call_count
    run_id, status = start(service, workspace, revision_id, options=StoryPlanOptions(max_pages=2))
    assert status.status == "completed"
    assert llm.call_count == dispatched
    plan = read_story_plan(workspace.root, run_id=run_id).plan
    assert len(plan.pages) <= 2


def test_editing_one_scene_dispatches_only_that_scene(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    start(service, workspace, revision_id)
    before = llm.call_count

    script = workspace.root / "scripts" / "chapter.md"
    text = script.read_text(encoding="utf-8")
    script.write_text(
        text.replace("The streetlights flicker on.", "The streetlights burn amber."),
        encoding="utf-8",
    )
    _, status = start(service, workspace, revision_id)
    assert status.status == "completed"
    assert llm.call_count - before == 1
    usage = service.usage(status.run_id)
    dispositions = {unit.usage.disposition for unit in usage.units}
    assert "cache_hit" in dispositions
    assert "completed" in dispositions


def test_inserting_a_scene_creates_a_new_run_and_unit(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    start(service, workspace, revision_id)
    before = llm.call_count
    script = workspace.root / "scripts" / "chapter.md"
    script.write_text(
        script.read_text(encoding="utf-8") + "\n## Scene: Rooftop\nThe wind rises.\n",
        encoding="utf-8",
    )
    _, status = start(service, workspace, revision_id)
    assert status.status == "completed"
    assert llm.call_count - before == 1


def test_duplicate_scene_content_is_cached_but_keeps_distinct_ids(tmp_path: Path) -> None:
    from uuid import uuid4

    workspace, revision_id = prepare(tmp_path)
    script = workspace.root / "scripts" / "chapter.md"
    script.write_text(
        "## Scene: Same\nsame line\n\n## Scene: Same\nsame line\n",
        encoding="utf-8",
    )
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    request = StartWorkflow(
        run_id=uuid4(),
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="story-plan",
        story_options=StoryPlanOptions(boundary_mode="explicit", max_pages=4),
    )
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    assert llm.call_count == 1
    plan = read_story_plan(workspace.root, run_id=request.run_id).plan
    assert len(plan.scenes) == 2
    assert plan.scenes[0].scene_id != plan.scenes[1].scene_id
    assert [event for beat in plan.beats for event in beat.event_ids] == [1, 2]


def test_conflicting_unit_registration_fails_closed(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    run_id, _ = start(service, workspace, revision_id)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=False, migrate=False) as session:
        unit = session.generation_store.get_unit(run_id, "script_parse", 1)
        assert unit is not None
        with pytest.raises(StorageError):
            session.generation_store.register_unit(replace(unit, cache_key="0" * 64))


def test_corrupt_cache_is_a_storage_error(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    start(service, workspace, revision_id)
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("UPDATE workflow_generation_cache SET payload = ?", (b"{}\n",))
        connection.commit()
    finally:
        connection.close()
    _, status = start(service, workspace, revision_id)
    assert status.status == "failed"
    assert status.error_code == "storage_error"


def test_advisories_survive_cache_reuse(tmp_path: Path) -> None:
    def factory(request, execution):
        import json

        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        message, context = support.story_plan_stage_context(request)
        if "Stage: segment_unheaded_v1" in message:
            return support.story_plan_reply_factory(request, execution)
        events = context["events"]
        body = {
            "schema_version": 1,
            "beats": [
                {
                    "event_ids": [event["event_id"]],
                    "dialogue_ids": ([event["dialogue_id"]] if "dialogue_id" in event else []),
                }
                for event in events
            ],
            "mentions": [
                {
                    "kind": "character",
                    "event_ids": [events[0]["event_id"]],
                    "label": "Dragon of the Void",
                    "catalog_ref": None,
                }
            ],
            "speech_event_ids": [],
        }
        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    llm = provider(factory)
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    first_run, first_status = start(service, workspace, revision_id)
    assert first_status.status == "completed"
    dispatched = llm.call_count
    second_run, second_status = start(service, workspace, revision_id)
    assert second_status.status == "completed"
    assert llm.call_count == dispatched

    for run_id in (first_run, second_run):
        plan = read_story_plan(workspace.root, run_id=run_id).plan
        findings = [item for item in plan.findings if item.code == "unsupported_assumption"]
        assert findings
        for finding in findings:
            assert finding.event_ids
            assert len(finding.spans) == len(finding.event_ids)


def test_semantically_invalid_cached_decision_is_a_storage_error(tmp_path: Path) -> None:
    import hashlib
    import json

    from nemu_graph.generation.stages import canonical_json_bytes

    workspace, revision_id = prepare(tmp_path)
    service = open_workflow_service(
        workspace.root,
        provider_factory=lambda: provider(),
        provider_backend="fixture",
    )
    start(service, workspace, revision_id)
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        row = connection.execute(
            "SELECT cache_key FROM workflow_story_plan_unit WHERE kind = 'scene' "
            "ORDER BY graph_stage, unit_slot LIMIT 1"
        ).fetchone()
        assert row is not None
        cache_key = str(row[0])
        cache_row = connection.execute(
            "SELECT payload FROM workflow_generation_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        assert cache_row is not None
        decision = json.loads(bytes(cache_row[0]).decode("utf-8"))
        decision["beats"] = [
            {
                "local_event_ids": [99],
                "emphasis": "normal",
                "pacing_weight": 2,
                "break_after": False,
                "reveal_at_start": False,
            }
        ]
        payload = canonical_json_bytes(decision)
        digest = hashlib.sha256(payload).hexdigest()
        connection.execute(
            "UPDATE workflow_generation_cache SET payload = ?, output_sha256 = ? "
            "WHERE cache_key = ?",
            (payload, digest, cache_key),
        )
        connection.execute(
            "UPDATE workflow_generation_result SET output_sha256 = ? WHERE cache_key = ?",
            (digest, cache_key),
        )
        connection.commit()
    finally:
        connection.close()

    _, status = start(service, workspace, revision_id)
    assert status.status == "failed"
    assert status.error_code == "storage_error"


def test_story_plan_usage_attempts_include_unit_slot(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = open_workflow_service(
        workspace.root, provider_factory=provider, provider_backend="fixture"
    )
    run_id, _ = start(service, workspace, revision_id)
    units = service.usage(run_id).to_dict()["units"]
    assert units
    for unit in units:
        assert unit["kind"] in {"segmentation", "scene"}
        for attempt in unit["attempts"]:
            assert attempt["slot"] == unit["slot"]


def test_mixed_cache_paid_and_unknown_usage(tmp_path: Path) -> None:
    from dataclasses import replace

    from nemu_graph.generation.models import TokenUsage

    workspace, revision_id = prepare(tmp_path)
    service = open_workflow_service(
        workspace.root, provider_factory=provider, provider_backend="fixture"
    )
    start(service, workspace, revision_id)

    script = workspace.root / "scripts" / "chapter.md"
    script.write_text(
        script.read_text(encoding="utf-8").replace(
            "The streetlights flicker on.", "The streetlights burn amber."
        ),
        encoding="utf-8",
    )

    def unknown_usage_factory(request, execution):
        return replace(
            support.story_plan_reply_factory(request, execution),
            usage=TokenUsage(),
        )

    unknown = FixtureLLMProvider(factory=unknown_usage_factory)
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: unknown, provider_backend="fixture"
    )
    run_id = uuid4()
    request = StartWorkflow(
        run_id=run_id,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="story-plan",
        story_options=StoryPlanOptions(max_pages=4),
    )
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"

    usage = service.usage(run_id).to_dict()
    units = usage["units"]
    cached = [unit for unit in units if unit["disposition"] == "cache_hit"]
    paid = [unit for unit in units if unit["disposition"] == "completed"]
    assert cached and paid
    assert all(unit["estimated_cost_usd"] == "0" for unit in cached)
    assert paid[0]["input_tokens"] is None
    assert paid[0]["completeness"] == "partial"

    narrative = next(row for row in usage["stages"] if row["stage"] == "narrative_plan")
    assert narrative["disposition"] == "completed"
    assert narrative["completeness"] == "partial"
    assert narrative["input_tokens"] is None


def test_legacy_usage_json_has_no_story_plan_fields() -> None:
    from nemu_graph.services.workflow_runs import AttemptUsage, StageUsage, WorkflowUsage

    attempt = AttemptUsage(
        ordinal=1,
        outcome="completed",
        latency_ms=1,
        estimated_input_tokens=1,
        input_token_ceiling=10,
        output_token_ceiling=10,
        input_tokens=1,
        output_tokens=1,
        total_tokens=2,
        estimated_cost_usd="0",
    )
    assert "slot" not in attempt.to_dict()
    stage = StageUsage(
        stage="script_parse",
        disposition="completed",
        cache_hit=False,
        cache_lookup_ms=None,
        attempts=(attempt,),
    )
    usage = WorkflowUsage(
        run_id=uuid4(),
        generation_mode="structured",
        stages=(stage,),
    )
    payload = usage.to_dict()
    assert "units" not in payload
    assert "slot" not in payload["stages"][0]["attempts"][0]


def test_story_plan_usage_reports_units(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    run_id, _ = start(service, workspace, revision_id)
    usage = service.usage(run_id)
    assert usage.generation_mode == "story-plan"
    assert len(usage.units) == 5
    assert usage.to_dict()["units"]
    assert {unit.kind for unit in usage.units} == {"segmentation", "scene"}

    cached_run, _ = start(service, workspace, revision_id)
    cached = service.usage(cached_run)
    assert all(row.usage.cache_hit for row in cached.units)


def test_v4_layout_is_inspected_read_only_then_migrated(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = provider()
    service = open_workflow_service(
        workspace.root, provider_factory=lambda: llm, provider_backend="fixture"
    )
    start(service, workspace, revision_id)
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"

    connection = sqlite3.connect(effects)
    try:
        for table in (
            "workflow_story_plan_unit",
            "workflow_story_plan_attempt_finding",
            "workflow_story_plan_parse",
            "workflow_story_plan_run",
            "workflow_story_plan_failure",
            "workflow_story_plan",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute(
            "ALTER TABLE workflow_generation_stage_start "
            "RENAME TO workflow_generation_stage_start_v4"
        )
        connection.execute(
            "CREATE TABLE workflow_generation_stage_start ("
            "effect_key TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL, "
            "stage TEXT NOT NULL, started_at TEXT NOT NULL, deadline_at TEXT NOT NULL, "
            "UNIQUE (run_id, stage))"
        )
        connection.execute(
            "INSERT INTO workflow_generation_stage_start "
            "(effect_key, run_id, stage, started_at, deadline_at) "
            "SELECT effect_key, run_id, stage, started_at, deadline_at "
            "FROM workflow_generation_stage_start_v4 GROUP BY run_id, stage"
        )
        connection.execute("DROP TABLE workflow_generation_stage_start_v4")
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
    finally:
        connection.close()

    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=False, migrate=False) as session:
        assert session.state.effects_schema_version == 4
    connection = sqlite3.connect(effects)
    try:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 4
    finally:
        connection.close()

    with repository.open(initialize=False, migrate=True) as session:
        assert session.state.effects_schema_version == 8
        unit = session.generation_store.get_unit(uuid4(), "script_parse", 1)
        assert unit is None
    connection = sqlite3.connect(effects)
    try:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(workflow_generation_stage_start)")
        }
        assert "unit_slot" in columns
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 8
    finally:
        connection.close()
