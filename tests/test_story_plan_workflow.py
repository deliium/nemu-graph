"""Planning-only workflow, independent publication, and CLI readback."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
import support

from nemu_graph import cli
from nemu_graph.domain.story_plan import StoryPlanOptions
from nemu_graph.errors import (
    StorageError,
    StoryPlanFailedError,
    StoryPlanNotReadyError,
    WorkflowInterruptedError,
)
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.script_inputs import load_markdown_source
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_effects import (
    STORY_PLAN_EFFECT_BINDING_VERSION,
    STORY_PLAN_RECIPE_REVISION,
    GenerationBinding,
    canonical_json_bytes,
)
from nemu_graph.services.workflow_runs import ContinueRun, StartWorkflow
from nemu_graph.settings import load_settings
from nemu_graph.transport.workflow_runtime import (
    open_workflow_service,
    policy_from_settings,
    read_story_plan,
)
from nemu_graph.workflows.workflow_nodes import StageNodes

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def prepare(tmp_path: Path, fixture: str = "chapter-story-plan.md"):
    workspace, revision_id = support.publish_example_project(tmp_path)
    scripts = workspace.root / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(FIXTURES / fixture, scripts / "chapter.md")
    return workspace, revision_id


def story_request(revision_id, *, run_id=None, options: StoryPlanOptions | None = None):
    return StartWorkflow(
        run_id=run_id or uuid4(),
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=revision_id,
        generation_mode="story-plan",
        story_options=options or StoryPlanOptions(max_pages=4),
    )


def service_for(workspace: Path, llm: FixtureLLMProvider):
    return open_workflow_service(
        workspace, provider_factory=lambda: llm, provider_backend="fixture"
    )


def test_fixture_workflow_publishes_multi_page_plan(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=support.story_plan_reply_factory)
    service = service_for(workspace.root, llm)
    request = story_request(revision_id)
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    assert status.stage_statuses["narrative_plan"] == "done"
    assert status.stage_statuses["continuity"] == "skipped"

    result = read_story_plan(workspace.root, run_id=request.run_id)
    plan = result.plan
    assert len(plan.pages) >= 2
    assert (
        plan.source_sha256
        == __import__("hashlib")
        .sha256((workspace.root / "scripts" / "chapter.md").read_bytes())
        .hexdigest()
    )
    covered = [event for beat in plan.beats for event in beat.event_ids]
    assert covered == list(range(1, len(plan.events) + 1))
    raw = (workspace.root / "scripts" / "chapter.md").read_bytes()
    for line in plan.dialogue:
        assert (
            raw[line.payload_span.byte_start : line.payload_span.byte_end] == line.payload.encode()
        )
    assert {"character", "location", "style"} <= {item.kind for item in plan.visual_requirements}


def test_explicit_mode_skips_segmentation_dispatch(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=support.story_plan_reply_factory)
    service = service_for(workspace.root, llm)
    request = story_request(
        revision_id, options=StoryPlanOptions(boundary_mode="explicit", max_pages=4)
    )
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    # Three scenes, no segmentation unit.
    assert llm.call_count == 3
    plan = read_story_plan(workspace.root, run_id=request.run_id).plan
    assert len(plan.scenes) == 3


def test_page_cap_one_publishes_a_single_page(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id, options=StoryPlanOptions(max_pages=1))
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    plan = read_story_plan(workspace.root, run_id=request.run_id).plan
    assert len(plan.pages) == 1


def test_prop_requirements_are_exposed_for_visual_development(tmp_path: Path) -> None:
    def factory(request, execution):
        message, context = support.story_plan_stage_context(request)
        if "Stage: segment_unheaded_v1" in message:
            return support.story_plan_reply_factory(request, execution)
        events = context["events"]
        beats = [
            {
                "event_ids": [event["event_id"]],
                "dialogue_ids": ([event["dialogue_id"]] if "dialogue_id" in event else []),
            }
            for event in events
        ]
        mentions = []
        for event in events:
            if "bus" in str(event["text"]):
                mentions.append(
                    {
                        "kind": "prop",
                        "event_ids": [event["event_id"]],
                        "label": "bus",
                        "catalog_ref": None,
                    }
                )
        body = {
            "schema_version": 1,
            "beats": beats,
            "mentions": mentions,
            "speech_event_ids": [],
        }
        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=factory)
    service = service_for(workspace.root, llm)
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"
    plan = read_story_plan(workspace.root, run_id=request.run_id).plan
    props = [item for item in plan.visual_requirements if item.kind == "prop"]
    assert props and props[0].label == "bus"


def test_ambiguity_fails_without_publishing_a_plan(tmp_path: Path) -> None:
    def factory(request, execution):
        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        body = {
            "schema_version": 1,
            "ranges": [{"start_event": 1, "end_event": 3}],
            "ambiguous": [2],
        }
        return StructuredLLMResult(
            text=json.dumps(body),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=factory)
    service = service_for(workspace.root, llm)
    request = story_request(revision_id)
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "failed"
    with pytest.raises(StoryPlanFailedError) as caught:
        read_story_plan(workspace.root, run_id=request.run_id)
    assert caught.value.failure_code == "ambiguous_segmentation"
    assert caught.value.findings
    assert caught.value.findings[0]["event_ids"] == [2]
    assert caught.value.findings[0]["spans"]
    assert repository_plan(workspace.root, request.run_id) is None


def repository_plan(root: Path, run_id) -> object:
    repository = WorkflowRuntimeRepository(root)
    with repository.open_story_plan_read() as store:
        return store.get_for_run(run_id)


def test_terminal_failure_is_replayed_before_new_work(tmp_path: Path, monkeypatch) -> None:
    def factory(request, execution):
        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        body = {
            "schema_version": 1,
            "ranges": [{"start_event": 1, "end_event": 3}],
            "ambiguous": [2],
        }
        return StructuredLLMResult(
            text=json.dumps(body),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=factory)
    service = service_for(workspace.root, llm)
    request = story_request(revision_id)

    def interrupted_fail(self, state, stage, code):
        raise WorkflowInterruptedError()

    with monkeypatch.context() as patch:
        patch.setattr(StageNodes, "_fail", interrupted_fail)
        with pytest.raises(WorkflowInterruptedError):
            service.start(request, script_path="scripts/chapter.md")
    dispatched = llm.call_count
    assert dispatched > 0

    status = service.resume(request.run_id, ContinueRun(), script_path=None)
    assert status.status == "failed"
    assert status.error_code == "ambiguous_segmentation"
    assert llm.call_count == dispatched

    with pytest.raises(StoryPlanFailedError) as caught:
        read_story_plan(workspace.root, run_id=request.run_id)
    assert caught.value.failure_code == "ambiguous_segmentation"
    assert caught.value.findings[0]["event_ids"] == [2]


def test_dropped_dialogue_fails_without_publishing(tmp_path: Path, capsys) -> None:
    def factory(request, execution):
        message, context = support.story_plan_stage_context(request)
        if "Stage: segment_unheaded_v1" in message:
            return support.story_plan_reply_factory(request, execution)
        events = context["events"]
        dialogue_ids = {event["event_id"] for event in events if event["kind"] == "dialogue"}
        beats = [
            {"event_ids": [event["event_id"]]}
            for event in events
            if event["event_id"] not in dialogue_ids
        ]
        if not beats:
            beats = [{"event_ids": [events[0]["event_id"]]}]
        body = {
            "schema_version": 1,
            "beats": beats,
            "mentions": [],
            "speech_event_ids": [],
        }
        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        return StructuredLLMResult(
            text=json.dumps(body, ensure_ascii=False),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    service = service_for(workspace.root, FixtureLLMProvider(factory=factory))
    request = story_request(revision_id)
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "failed"
    with pytest.raises(StoryPlanFailedError) as caught:
        read_story_plan(workspace.root, run_id=request.run_id)
    assert caught.value.failure_code == "dropped_dialogue"
    assert caught.value.findings[0]["event_ids"]
    assert caught.value.findings[0]["spans"]

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(request.run_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "dropped_dialogue"
    assert diagnostic["findings"][0]["event_ids"]
    assert diagnostic["findings"][0]["spans"]


def test_completed_read_needs_no_source_or_provider(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"

    (workspace.root / "scripts" / "chapter.md").unlink()
    result = read_story_plan(
        workspace.root, plan_id=read_story_plan(workspace.root, run_id=request.run_id).plan_id
    )
    assert result.plan.chapter_id == support.CHAPTER_ID


def test_no_visual_or_creative_side_effects(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    before = store.head_revision_id()
    renders_before = set((workspace.root / "renders").iterdir())
    concepts_before = set((workspace.root / "visual-bible" / "concepts").iterdir())
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"
    store = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    assert store.head_revision_id() == before
    assert set((workspace.root / "renders").iterdir()) == renders_before
    assert set((workspace.root / "visual-bible" / "concepts").iterdir()) == concepts_before


def test_duplicate_start_reuses_the_completed_checkpoint(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    llm = FixtureLLMProvider(factory=support.story_plan_reply_factory)
    service = service_for(workspace.root, llm)
    request = story_request(revision_id)
    first = service.start(request, script_path="scripts/chapter.md")
    dispatched = llm.call_count
    second = service.start(request, script_path=None)
    assert second.status == first.status == "completed"
    assert llm.call_count == dispatched


def test_registration_only_run_is_not_ready(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    request = story_request(revision_id)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request)
    with pytest.raises(StoryPlanNotReadyError):
        read_story_plan(workspace.root, run_id=request.run_id)


def test_receipt_write_fault_before_publication_publishes_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    from nemu_graph.repositories import workflow_sqlite

    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    original_put = workflow_sqlite._EffectStore.put

    def failing_put(self, receipt):
        if receipt.stage == "script_parse":
            raise StorageError("receipt write failed")
        return original_put(self, receipt)

    monkeypatch.setattr(workflow_sqlite._EffectStore, "put", failing_put)
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "failed"
    assert status.error_code == "storage_error"
    assert repository_plan(workspace.root, request.run_id) is None


def test_registration_only_run_bootstraps_with_matching_inputs(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    request = story_request(revision_id)
    source = load_markdown_source(workspace, "scripts/chapter.md")
    policy = policy_from_settings(load_settings(None), backend="fixture")
    binding = GenerationBinding(
        run_id=request.run_id,
        generation_mode="story-plan",
        source_kind="markdown",
        source_sha256=source.sha256,
        policy_fingerprint=policy.fingerprint(),
        policy_json=policy.to_json(),
        schema_version=STORY_PLAN_EFFECT_BINDING_VERSION,
        story_options_json=canonical_json_bytes(
            request.story_options.model_dump(mode="json")  # type: ignore[union-attr]
        ).decode("utf-8"),
        recipe_revision=STORY_PLAN_RECIPE_REVISION,
    )
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request, binding=binding)

    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    assert (
        read_story_plan(workspace.root, run_id=request.run_id).plan.chapter_id == support.CHAPTER_ID
    )


def test_policy_drift_fails_before_a_new_dispatch(tmp_path: Path, monkeypatch) -> None:
    import nemu_graph.transport.workflow_runtime as runtime_module

    workspace, revision_id = prepare(tmp_path)
    request = story_request(revision_id)
    source = load_markdown_source(workspace, "scripts/chapter.md")
    registered_policy = policy_from_settings(load_settings(None), backend="deepseek")
    binding = GenerationBinding(
        run_id=request.run_id,
        generation_mode="story-plan",
        source_kind="markdown",
        source_sha256=source.sha256,
        policy_fingerprint=registered_policy.fingerprint(),
        policy_json=registered_policy.to_json(),
        schema_version=STORY_PLAN_EFFECT_BINDING_VERSION,
        story_options_json=canonical_json_bytes(
            request.story_options.model_dump(mode="json")  # type: ignore[union-attr]
        ).decode("utf-8"),
        recipe_revision=STORY_PLAN_RECIPE_REVISION,
    )
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request, binding=binding)

    drifted = load_settings(None).model_copy(update={"deepseek_model": "drifted-model"})
    monkeypatch.setattr(runtime_module, "load_settings", lambda env_file=None: drifted)

    service = open_workflow_service(workspace.root)
    status = service.resume(request.run_id, ContinueRun(), script_path="scripts/chapter.md")
    assert status.status == "failed"
    assert status.error_code == "generation_not_configured"


def test_corrupt_completed_publication_is_detected(tmp_path: Path, capsys) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    import sqlite3

    connection = sqlite3.connect(effects)
    try:
        connection.execute("UPDATE workflow_story_plan SET payload = ?", (b"{}\n",))
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_story_plan(workspace.root, run_id=request.run_id)
    with pytest.raises(StorageError):
        service.status(request.run_id)

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(request.run_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "storage_error"


def test_story_plan_progress_without_a_checkpoint_fails_closed(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"

    (workspace.root / ".nemu" / "workflow-checkpoints.sqlite3").unlink()
    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_completed_checkpoint_requires_its_plan_association(tmp_path: Path) -> None:
    import sqlite3

    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"

    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("DELETE FROM workflow_story_plan_run")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_cli_reads_a_plan_and_reports_missing_plans(tmp_path: Path, capsys) -> None:
    workspace, revision_id = prepare(tmp_path)
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "completed"

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(request.run_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["plan_id"]
    assert payload["story_plan"]["schema_version"] == 1
    assert payload["story_plan"]["dialogue"]

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--plan-id",
            "0" * 64,
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "not_found"
    assert diagnostic["findings"] == []
    assert diagnostic["findings_truncated"] is False

    plan_id = payload["plan_id"]
    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--plan-id",
            plan_id,
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["plan_id"] == plan_id


def test_cli_reports_an_unready_planning_run(tmp_path: Path, capsys) -> None:
    workspace, revision_id = prepare(tmp_path)
    request = story_request(revision_id)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request)

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(request.run_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "story_plan_not_ready"


def test_cli_reports_terminal_ambiguity(tmp_path: Path, capsys) -> None:
    def factory(request, execution):
        from nemu_graph.generation.models import StructuredLLMResult, TokenUsage

        body = {
            "schema_version": 1,
            "ranges": [{"start_event": 1, "end_event": 3}],
            "ambiguous": [1],
        }
        return StructuredLLMResult(
            text=json.dumps(body),
            finish_reason="stop",
            usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
            latency_ms=1,
        )

    workspace, revision_id = prepare(tmp_path)
    service = service_for(workspace.root, FixtureLLMProvider(factory=factory))
    request = story_request(revision_id)
    assert service.start(request, script_path="scripts/chapter.md").status == "failed"

    code = cli.main(
        [
            "workflow",
            "story-plan",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(request.run_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    diagnostic = json.loads(captured.err.strip().splitlines()[-1])
    assert diagnostic["error_code"] == "ambiguous_segmentation"
    assert diagnostic["findings"][0]["severity"] == "blocking"
    assert diagnostic["findings"][0]["event_ids"]
    assert diagnostic["findings"][0]["spans"]


def test_legacy_txt_bytes_are_opaque_markdown_events(tmp_path: Path) -> None:
    workspace, revision_id = prepare(tmp_path, "chapter-script.txt")
    service = service_for(
        workspace.root, FixtureLLMProvider(factory=support.story_plan_reply_factory)
    )
    request = story_request(revision_id)
    status = service.start(request, script_path="scripts/chapter.md")
    assert status.status == "completed"
    plan = read_story_plan(workspace.root, run_id=request.run_id).plan
    assert plan.dialogue == ()
    assert len(plan.events) == 3
