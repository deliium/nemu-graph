"""Shared offline builders for the v1-14 MVP journey."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
from pathlib import Path
from uuid import UUID, uuid4

import support

from nemu_graph.cli import main
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.transport.mvp_delivery import BuildOptions, build_project
from nemu_graph.transport.mvp_editor import (
    EditorPrepareOptions,
)
from nemu_graph.transport.mvp_editor import (
    prepare_editor as prepare_editor_projection,
)
from nemu_graph.transport.mvp_planning import PlanOptions, plan_chapter
from nemu_graph.transport.page_export_runtime import export_pages
from nemu_graph.transport.workflow_runtime import open_workflow_service

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "mvp-v1"
CHAPTER = FIXTURES / "chapter.md"


def run_cli(*args: str) -> tuple[int, dict[str, object] | str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(args))
    text = stdout.getvalue()
    try:
        payload: dict[str, object] | str = json.loads(text)
    except ValueError:
        payload = text
    return code, payload, stderr.getvalue()


def init_project(
    root: Path,
    *,
    title: str = "NemuGraph MVP",
    chapter_title: str = "The Last Bus",
    project_id: UUID | None = None,
    chapter_id: UUID | None = None,
) -> dict[str, str]:
    args = [
        "init",
        "--project-root",
        str(root),
        "--title",
        title,
        "--chapter-title",
        chapter_title,
    ]
    if project_id is not None:
        args.extend(["--project-id", str(project_id)])
    if chapter_id is not None:
        args.extend(["--chapter-id", str(chapter_id)])
    code, payload, stderr = run_cli(*args)
    assert code == 0, stderr
    assert isinstance(payload, dict)
    return {key: str(value) for key, value in payload.items()}


def copy_chapter(root: Path, name: str = "chapter.md") -> str:
    target = root / "scripts" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(CHAPTER, target)
    return f"scripts/{name}"


def _provider_factory():
    def factory(request, execution):
        text = request.messages[-1].content
        if "Stage: panel_direction" in text or "Stage: direction" in text:
            provider = support._structural_direction_provider(False)
            return provider.generate_structured(request, execution)
        return support.story_plan_reply_factory(request, execution)

    return FixtureLLMProvider(factory=factory)


def service_for(root: Path):
    env_file = root / ".mvp.env"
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
        provider_factory=_provider_factory,
        provider_backend="fixture",
    )


def plan_fixture(
    root: Path,
    init: dict[str, str],
    *,
    run_id: UUID | None = None,
    story_only: bool = False,
    visual_revision_id: UUID | None = None,
    revision_id: UUID | None = None,
):
    run = uuid4() if run_id is None else run_id
    return plan_chapter(
        root,
        PlanOptions(
            run_id=run,
            chapter_id=UUID(init["chapter_id"]),
            revision_id=revision_id or UUID(init["head_revision_id"]),
            script=copy_chapter(root),
            story_only=story_only,
            visual_revision_id=visual_revision_id,
            max_pages=12,
        ),
        service=service_for(root),
    )


def build_structural(root: Path, direction_id: str) -> dict[str, object]:
    return build_project(root, BuildOptions(mode="structural", direction_id=direction_id))


def export_base(root: Path, manifest_id: str):
    support.write_page_export_request(Workspace(root))
    return export_pages(
        root,
        structural_manifest_id=manifest_id,
        inputs_path="scripts/page-export.json",
    )


def prepare_editor(
    root: Path,
    *,
    head: UUID,
    manifest_id: str,
    export_id: str,
    bindings_out: str = "scripts/bindings.json",
    presets_path: str | None = None,
):
    return prepare_editor_projection(
        root,
        EditorPrepareOptions(
            expected_head=head,
            structural_manifest_id=manifest_id,
            export_id=export_id,
            bindings_out=bindings_out,
            presets_path=presets_path,
        ),
    )


def full_journey(tmp_path: Path):
    root = tmp_path / "project"
    init = init_project(root)
    plan = plan_fixture(root, init)
    assert plan.status == "completed", plan
    assert plan.direction_id is not None
    built = build_structural(root, plan.direction_id)
    export = export_base(root, str(built["manifest_id"]))
    editor = prepare_editor(
        root,
        head=UUID(init["head_revision_id"]),
        manifest_id=str(built["manifest_id"]),
        export_id=export.export_id,
    )
    return {
        "root": root,
        "init": init,
        "plan": plan,
        "manifest_id": str(built["manifest_id"]),
        "export_id": export.export_id,
        "editor": editor,
    }


__all__ = [
    "CHAPTER",
    "build_structural",
    "copy_chapter",
    "export_base",
    "full_journey",
    "init_project",
    "plan_fixture",
    "prepare_editor",
    "run_cli",
    "service_for",
]
