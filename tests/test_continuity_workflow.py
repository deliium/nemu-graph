"""Durable visual-continuity publication, restart, and CLI verification."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import support

from nemu_graph import cli
from nemu_graph.domain.continuity import (
    CONTINUITY_RECIPE_VERSION,
    decode_continuity_artifact,
    encode_continuity_artifact,
)
from nemu_graph.errors import (
    ContinuityNotReadyError,
    StorageError,
    WorkflowConflictError,
    WorkflowInterruptedError,
)
from nemu_graph.repositories import workflow_sqlite
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.workflow_runs import (
    ContinueRun,
    ContinuityRunInputs,
    StartWorkflow,
)
from nemu_graph.transport.workflow_runtime import (
    build_continuity_run_inputs,
    open_workflow_service,
    read_continuity,
)
from nemu_graph.workflows import workflow_nodes

RUN_ID_1 = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
RUN_ID_2 = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def prepare(tmp_path: Path):
    ctx = support.publish_story_plan_fixture(tmp_path)
    workspace, revision_id, result, plan_run_id = ctx
    raw = support.materialize_continuity_document(
        support.continuity_template(), result.plan, result.plan_id
    )
    path = workspace.root / "scripts" / "chapter-continuity.json"
    path.write_bytes(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    inputs = build_continuity_run_inputs(
        workspace.root,
        story_plan_run_id=plan_run_id,
        continuity_input_path="scripts/chapter-continuity.json",
    )
    return ctx, inputs


def request_for(ctx, inputs, run_id: UUID = RUN_ID_1) -> StartWorkflow:
    return StartWorkflow(
        run_id=run_id,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=ctx[1],
        generation_mode="visual-continuity",
        continuity=inputs,
    )


def _service(workspace: Path):
    def exploding_provider():  # pragma: no cover - must never run
        raise AssertionError("continuity must not build a provider")

    return open_workflow_service(
        workspace,
        provider_factory=exploding_provider,
        provider_backend="fixture",
    )


def test_continuity_run_completes_and_reads_independently(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)

    status = service.start(
        request,
        continuity_input_path="scripts/chapter-continuity.json",
    )

    assert status.status == "completed"
    assert status.stage_statuses["load"] == "done"
    assert status.stage_statuses["continuity"] == "done"
    assert status.stage_statuses["script_parse"] == "skipped"
    assert "continuity" in status.artifact_refs

    result = read_continuity(workspace.root, run_id=request.run_id)
    assert len(result.continuity_id) == 64
    assert result.artifact.recipe_version == CONTINUITY_RECIPE_VERSION
    assert result.artifact.snapshots

    (workspace.root / "scripts" / "chapter-continuity.json").unlink()
    again = read_continuity(workspace.root, run_id=request.run_id)
    assert again.continuity_id == result.continuity_id
    assert service.status(request.run_id).status == "completed"


def test_continuity_never_builds_a_provider_or_renderer(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    calls: list[str] = []

    def exploding_provider():  # pragma: no cover - asserted unused
        calls.append("provider")
        raise AssertionError("provider was constructed")

    service = open_workflow_service(
        workspace.root,
        provider_factory=exploding_provider,
        provider_backend="fixture",
    )
    status = service.start(
        request_for(ctx, inputs),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    assert status.status == "completed"
    assert calls == []


def test_duplicate_start_and_changed_inputs(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    first = service.start(request, continuity_input_path="scripts/chapter-continuity.json")
    dispatched = first.artifact_refs["continuity"].artifact_id
    second = service.start(request, continuity_input_path=None)
    assert second.status == "completed"
    assert second.artifact_refs["continuity"].artifact_id == dispatched

    changed = ContinuityRunInputs(
        story_plan_run_id=inputs.story_plan_run_id,
        story_plan_id=inputs.story_plan_id,
        input_sha256="f" * 64,
        storyboard_sha256=inputs.storyboard_sha256,
        catalog_sha256=inputs.catalog_sha256,
    )
    with pytest.raises(WorkflowConflictError):
        service.start(
            request_for(ctx, changed),
            continuity_input_path="scripts/chapter-continuity.json",
        )


def test_identical_inputs_deduplicate_by_content(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    first = service.start(
        request_for(ctx, inputs, RUN_ID_1),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    second = service.start(
        request_for(ctx, inputs, RUN_ID_2),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    assert first.status == second.status == "completed"
    one = read_continuity(workspace.root, run_id=RUN_ID_1)
    two = read_continuity(workspace.root, run_id=RUN_ID_2)
    assert one.continuity_id == two.continuity_id

    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        count = connection.execute("SELECT COUNT(*) FROM workflow_continuity_artifact").fetchone()[
            0
        ]
    finally:
        connection.close()
    assert count == 1


def test_wrong_effect_key_is_rejected(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs, RUN_ID_1)
    service.start(request, continuity_input_path="scripts/chapter-continuity.json")
    artifact = read_continuity(workspace.root, run_id=RUN_ID_1).artifact

    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=False, migrate=True) as session:
        session.run_store.register(request_for(ctx, inputs, RUN_ID_2))
        with pytest.raises(StorageError):
            session.continuity_store.publish(RUN_ID_2, "a" * 64, artifact)


def test_receipt_and_link_mismatch_is_detected(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("UPDATE workflow_continuity_publication SET effect_key = ?", ("b" * 64,))
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_continuity(workspace.root, run_id=request.run_id)
    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_corrupt_artifact_is_detected(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("UPDATE workflow_continuity_artifact SET payload = ?", (b"{}\n",))
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_continuity(workspace.root, run_id=request.run_id)
    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_publication_without_checkpoint_fails_status_but_reads(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    (workspace.root / ".nemu" / "workflow-checkpoints.sqlite3").unlink()
    with pytest.raises(StorageError):
        service.status(request.run_id)
    assert read_continuity(workspace.root, run_id=request.run_id).continuity_id


def test_publication_before_receipt_recovers_without_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    original_put = workflow_sqlite._EffectStore.put

    def failing_put(self, receipt):
        if getattr(receipt, "stage", None) == "continuity":
            raise StorageError("receipt write failed")
        return original_put(self, receipt)

    monkeypatch.setattr(workflow_sqlite._EffectStore, "put", failing_put)
    with pytest.raises(WorkflowInterruptedError):
        service.start(request, continuity_input_path="scripts/chapter-continuity.json")
    published = read_continuity(workspace.root, run_id=request.run_id)
    monkeypatch.setattr(workflow_sqlite._EffectStore, "put", original_put)

    (workspace.root / "scripts" / "chapter-continuity.json").unlink()
    status = service.resume(request.run_id, ContinueRun())
    assert status.status == "completed"
    assert read_continuity(workspace.root, run_id=request.run_id).continuity_id == (
        published.continuity_id
    )


def test_skipped_load_prerequisite_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)

    def skipped_load(self, state):
        statuses = dict(state["stage_statuses"])
        statuses["load"] = "skipped"
        return {"stage_statuses": statuses}

    monkeypatch.setattr(workflow_nodes.StageNodes, "_load", skipped_load)
    status = service.start(
        request_for(ctx, inputs),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    assert status.status == "failed"
    assert status.error_code == "invalid_data"
    with pytest.raises(ContinuityNotReadyError):
        read_continuity(workspace.root, run_id=RUN_ID_1)


def test_v5_storage_read_only_then_migrates(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        connection.execute("DROP TABLE workflow_continuity_publication")
        connection.execute("DROP TABLE workflow_continuity_artifact")
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    finally:
        connection.close()

    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open_continuity_read() as store:
        assert store.has_publication(RUN_ID_1) is False
        assert store.get_for_run(RUN_ID_1) is None
        assert store.get_run_request(ctx[3]).generation_mode == "story-plan"

    with repository.open(initialize=False, migrate=False) as session:
        assert session.state.effects_schema_version == 5
    with repository.open(initialize=False, migrate=True) as session:
        assert session.state.effects_schema_version == 6
        session.run_store.register(request_for(ctx, inputs))
    connection = sqlite3.connect(effects)
    try:
        connection.execute("DROP TABLE workflow_continuity_publication")
        connection.execute("DROP TABLE workflow_continuity_artifact")
        connection.execute("PRAGMA user_version = 5")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_continuity(workspace.root, run_id=RUN_ID_1)


def test_cli_start_and_continuity_readback(tmp_path: Path, capsys) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    arguments = [
        "workflow",
        "start",
        "--project-root",
        str(workspace.root),
        "--run-id",
        str(RUN_ID_1),
        "--project-id",
        str(support.PROJECT_ID),
        "--chapter-id",
        str(support.CHAPTER_ID),
        "--revision-id",
        str(ctx[1]),
        "--generation",
        "visual-continuity",
        "--story-plan-run",
        str(ctx[3]),
        "--continuity-input",
        "scripts/chapter-continuity.json",
    ]
    assert cli.main(arguments) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"

    code = cli.main(
        [
            "workflow",
            "continuity",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(RUN_ID_1),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    body = json.loads(captured.out)
    assert body["continuity_id"]
    assert body["continuity"]["schema_version"] == 1
    assert body["continuity"]["snapshots"]


def test_cli_rejects_wrong_mode_and_reports_unready(tmp_path: Path, capsys) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    base = [
        "workflow",
        "start",
        "--project-root",
        str(workspace.root),
        "--run-id",
        str(uuid4()),
        "--project-id",
        str(support.PROJECT_ID),
        "--chapter-id",
        str(support.CHAPTER_ID),
        "--revision-id",
        str(ctx[1]),
    ]
    assert cli.main([*base, "--generation", "visual-continuity"]) == 2
    captured = capsys.readouterr()
    assert "invalid_data" in captured.err

    assert (
        cli.main(
            [
                *base,
                "--generation",
                "offline",
                "--story-plan-run",
                str(ctx[3]),
                "--continuity-input",
                "scripts/chapter-continuity.json",
            ]
        )
        == 2
    )
    capsys.readouterr()

    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request_for(ctx, inputs, UUID(str(uuid4()))))
    unready_id = UUID(str(uuid4()))
    with repository.open(initialize=False, migrate=True) as session:
        session.run_store.register(request_for(ctx, inputs, unready_id))
    code = cli.main(
        [
            "workflow",
            "continuity",
            "--project-root",
            str(workspace.root),
            "--run-id",
            str(unready_id),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert json.loads(captured.err.strip().splitlines()[-1])["error_code"] == (
        "continuity_not_ready"
    )


def test_changed_revision_is_rejected_and_history_stays_readable(
    tmp_path: Path,
) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    first = service.start(
        request_for(ctx, inputs, RUN_ID_1),
        continuity_input_path="scripts/chapter-continuity.json",
    )
    assert first.status == "completed"
    published_id = read_continuity(workspace.root, run_id=RUN_ID_1).continuity_id

    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    revision = store.load_project_revision(ctx[1])
    assets = revision.assets.model_copy(update={"revision_id": support.REVISION_2})
    editor = revision.editor_map.model_copy(update={"revision_id": support.REVISION_2})
    support.publish_fixture_revision(
        store,
        artifacts,
        revision.project,
        assets,
        editor,
        support.REVISION_2,
        ctx[1],
    )

    changed = StartWorkflow(
        run_id=RUN_ID_2,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=support.REVISION_2,
        generation_mode="visual-continuity",
        continuity=inputs,
    )
    status = service.start(changed, continuity_input_path="scripts/chapter-continuity.json")
    assert status.status == "failed"
    assert status.error_code == "invalid_data"
    with pytest.raises(ContinuityNotReadyError):
        read_continuity(workspace.root, run_id=RUN_ID_2)
    assert read_continuity(workspace.root, run_id=RUN_ID_1).continuity_id == published_id


def test_artifact_round_trip_is_canonical(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    service.start(request, continuity_input_path="scripts/chapter-continuity.json")
    artifact = read_continuity(workspace.root, run_id=request.run_id).artifact
    payload = encode_continuity_artifact(artifact)
    assert decode_continuity_artifact(payload) == artifact
    assert decode_continuity_artifact(payload).model_dump(mode="json") == artifact.model_dump(
        mode="json"
    )
    assert decode_continuity_artifact(payload).input_sha256 == inputs.input_sha256


def test_registration_only_run_starts_with_matching_evidence(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    request = request_for(ctx, inputs)
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=True, migrate=True) as session:
        session.run_store.register(request)

    service = _service(workspace.root)
    assert service.status(request.run_id).status == "ready"
    status = service.start(request, continuity_input_path="scripts/chapter-continuity.json")
    assert status.status == "completed"
    assert read_continuity(workspace.root, run_id=request.run_id).continuity_id


def test_bad_receipt_marker_is_detected(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        row = connection.execute(
            "SELECT payload FROM workflow_effect WHERE stage = 'continuity'"
        ).fetchone()
        marker = json.loads(bytes(row[0]))
        marker["continuity_id"] = "0" * 64
        encoded = (
            json.dumps(marker, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        import hashlib

        connection.execute(
            "UPDATE workflow_effect SET payload = ?, payload_sha256 = ? WHERE stage = 'continuity'",
            (encoded, hashlib.sha256(encoded).hexdigest()),
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        service.status(request.run_id)


def test_usage_reports_no_provider_activity(tmp_path: Path) -> None:
    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    usage = service.usage(request.run_id).to_dict()
    assert usage["generation_mode"] == "visual-continuity"
    assert usage["stages"][0]["disposition"] == "not_started"
    assert usage["stages"][0]["attempts"] == []
    assert "units" not in usage


def test_non_canonical_artifact_bytes_are_rejected(tmp_path: Path) -> None:
    import hashlib

    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    request = request_for(ctx, inputs)
    assert (
        service.start(request, continuity_input_path="scripts/chapter-continuity.json").status
        == "completed"
    )
    artifact = read_continuity(workspace.root, run_id=request.run_id).artifact
    pretty = (
        json.dumps(artifact.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    effects = workspace.root / ".nemu" / "workflow-effects.sqlite3"
    connection = sqlite3.connect(effects)
    try:
        old = connection.execute(
            "SELECT continuity_id FROM workflow_continuity_artifact"
        ).fetchone()[0]
        new_id = hashlib.sha256(pretty).hexdigest()
        connection.execute(
            "INSERT INTO workflow_continuity_artifact (continuity_id, schema_version, payload) "
            "VALUES (?, 1, ?)",
            (new_id, pretty),
        )
        connection.execute(
            "UPDATE workflow_continuity_publication SET continuity_id = ?",
            (new_id,),
        )
        connection.execute(
            "DELETE FROM workflow_continuity_artifact WHERE continuity_id = ?", (old,)
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(StorageError):
        read_continuity(workspace.root, run_id=request.run_id)


def test_evidence_must_name_the_selected_plan_before_registration(
    tmp_path: Path,
) -> None:
    ctx, _ = prepare(tmp_path)
    workspace = ctx[0]
    raw = support.materialize_continuity_document(
        support.continuity_template(), ctx[2].plan, ctx[2].plan_id
    )
    raw["story_plan_id"] = "e" * 64
    (workspace.root / "scripts" / "wrong-continuity.json").write_bytes(
        json.dumps(raw, ensure_ascii=False).encode("utf-8")
    )
    with pytest.raises(Exception) as caught:
        build_continuity_run_inputs(
            workspace.root,
            story_plan_run_id=ctx[3],
            continuity_input_path="scripts/wrong-continuity.json",
        )
    assert getattr(caught.value, "code", None) == "invalid_data"
    repository = WorkflowRuntimeRepository(workspace.root)
    with repository.open(initialize=False, migrate=True) as session:
        assert session.run_store.get(RUN_ID_1) is None


def test_service_rejects_wrong_mode_invocation_options(tmp_path: Path) -> None:
    from nemu_graph.errors import InvalidDataError

    ctx, inputs = prepare(tmp_path)
    workspace = ctx[0]
    service = _service(workspace.root)
    with pytest.raises(InvalidDataError):
        service.start(
            request_for(ctx, inputs),
            script_path="scripts/chapter.md",
            continuity_input_path="scripts/chapter-continuity.json",
        )
    offline = StartWorkflow(
        run_id=RUN_ID_2,
        project_id=support.PROJECT_ID,
        chapter_id=support.CHAPTER_ID,
        revision_id=ctx[1],
        generation_mode="offline",
    )
    with pytest.raises(InvalidDataError):
        service.start(offline, continuity_input_path="scripts/chapter-continuity.json")
