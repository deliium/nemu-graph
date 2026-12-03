"""v1-14 planning façades built on the existing publication runtime."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.continuity import ContinuityInputV1, encode_continuity_input
from nemu_graph.domain.editor_map import EditorMap
from nemu_graph.domain.project import Chapter, Project
from nemu_graph.domain.revisions import ProjectDescriptor
from nemu_graph.domain.story_plan import StoryPlanOptions
from nemu_graph.domain.values import SourceProvenance
from nemu_graph.errors import (
    InvalidDataError,
    NemuError,
    NotFoundError,
    StorageError,
    WorkflowConflictError,
)
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.mvp_inputs import (
    InitSeedIntentV1,
    acquire_init_lock,
    assets_digest,
    has_imported_approvals,
    is_empty_catalog,
    publish_init_intent,
    read_asset_manifest,
    read_init_intent,
    release_init_lock,
)
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workspace import Workspace, owned_path, publish_exclusive

_LOGGER = logging.getLogger("nemu_graph.transport.mvp_planning")

_INIT_SEED_NAMESPACE = "nemu:init:v1:"
_CATALOG_NAMESPACE = "nemu:catalog-bootstrap:v1:"


@dataclass(frozen=True, slots=True)
class InitResult:
    project_id: UUID
    chapter_id: UUID
    revision_id: UUID
    head_revision_id: UUID

    def to_dict(self) -> dict[str, str]:
        return {
            "project_id": str(self.project_id),
            "chapter_id": str(self.chapter_id),
            "revision_id": str(self.revision_id),
            "head_revision_id": str(self.head_revision_id),
        }


@dataclass(frozen=True, slots=True)
class CatalogBootstrapResult:
    project_id: UUID
    revision_id: UUID
    head_revision_id: UUID
    assets_sha256: str

    def to_dict(self) -> dict[str, str]:
        return {
            "project_id": str(self.project_id),
            "revision_id": str(self.revision_id),
            "head_revision_id": str(self.head_revision_id),
            "assets_sha256": self.assets_sha256,
        }


def _trim_title(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise InvalidDataError(f"{label} is invalid")
    trimmed = value.strip()
    if not trimmed:
        raise InvalidDataError(f"{label} is blank")
    if len(trimmed) > 200:
        raise InvalidDataError(f"{label} is too long")
    return trimmed


def _prepare_destination(root: Path) -> Workspace:
    root = Path(root).expanduser()
    try:
        exists = root.exists()
    except OSError:
        raise StorageError("project destination could not be inspected") from None
    if exists:
        if root.is_symlink() or not root.is_dir():
            raise InvalidDataError("project destination is not a directory")
        try:
            entries = list(root.iterdir())
        except OSError:
            raise StorageError("project destination could not be read") from None
        if entries and not (root / "project.json").is_file():
            raise InvalidDataError("project destination is not a project")
    return Workspace(root)


def _seed_revision_id(project_id: UUID, chapter_id: UUID) -> UUID:
    return uuid5(project_id, _INIT_SEED_NAMESPACE + str(chapter_id))


def _seed_identity(
    workspace: Workspace,
    intent: InitSeedIntentV1,
) -> tuple[ProjectDescriptor, Project, AssetManifest, EditorMap, UUID]:
    descriptor = ProjectDescriptor(
        schema_version=1,
        project_id=intent.project_id,
        title=intent.title,
    )
    revision_id = _seed_revision_id(intent.project_id, intent.chapter_id)
    project = Project(
        schema_version=2,
        id=intent.project_id,
        source=SourceProvenance(kind="authored"),
        title=intent.title,
        chapters=(
            Chapter(
                id=intent.chapter_id,
                source=SourceProvenance(kind="authored"),
                title=intent.chapter_title,
            ),
        ),
    )
    assets = AssetManifest(
        schema_version=1,
        project_id=intent.project_id,
        revision_id=revision_id,
    )
    editor_map = EditorMap(
        schema_version=1,
        project_id=intent.project_id,
        revision_id=revision_id,
    )
    return descriptor, project, assets, editor_map, revision_id


def _verify_seed(
    store: SQLiteProjectStore,
    intent: InitSeedIntentV1,
    revision_id: UUID,
    head_revision_id: UUID,
) -> None:
    try:
        head = store.load_project_revision(head_revision_id)
    except NemuError:
        raise StorageError("published project state is unreadable") from None
    if head.project.id != intent.project_id or head.project.title != intent.title:
        raise WorkflowConflictError("project identity conflicts with the seed intent")
    chapter = next(
        (item for item in head.project.chapters if item.id == intent.chapter_id),
        None,
    )
    if chapter is None or chapter.title != intent.chapter_title:
        raise WorkflowConflictError("chapter identity conflicts with the seed intent")
    try:
        seed = store.load_project_revision(revision_id)
    except NemuError:
        raise StorageError("published seed revision is missing") from None
    if seed.project.id != intent.project_id or len(seed.project.chapters) != 1:
        raise StorageError("published seed revision is inconsistent")


def initialize_project(
    project_root: Path,
    *,
    title: str,
    chapter_title: str,
    project_id: UUID | None = None,
    chapter_id: UUID | None = None,
) -> InitResult:
    """Publish the deterministic empty chapter seed exactly once."""

    clean_title = _trim_title(title, "project title")
    clean_chapter_title = _trim_title(chapter_title, "chapter title")
    workspace = _prepare_destination(project_root)
    lock = acquire_init_lock(workspace)
    try:
        existing_intent = read_init_intent(workspace)
        descriptor_path = workspace.root / "project.json"
        if existing_intent is not None:
            if (
                existing_intent.title != clean_title
                or existing_intent.chapter_title != clean_chapter_title
                or (project_id is not None and existing_intent.project_id != project_id)
                or (chapter_id is not None and existing_intent.chapter_id != chapter_id)
            ):
                raise WorkflowConflictError("project seed intent conflicts with supplied identity")
            intent = existing_intent
        else:
            if descriptor_path.exists():
                try:
                    descriptor = workspace.descriptor()
                except NemuError as error:
                    raise InvalidDataError("project descriptor is invalid") from error
                if descriptor.title != clean_title:
                    raise WorkflowConflictError("project already exists with another title")
                if project_id is not None and descriptor.project_id != project_id:
                    raise WorkflowConflictError("project already exists with another identifier")
                raise WorkflowConflictError("project seed intent is missing")
            resolved_project_id = project_id if project_id is not None else uuid4()
            resolved_chapter_id = chapter_id if chapter_id is not None else uuid4()
            intent = InitSeedIntentV1(
                project_id=resolved_project_id,
                title=clean_title,
                chapter_id=resolved_chapter_id,
                chapter_title=clean_chapter_title,
            )
            publish_init_intent(workspace, intent)

        descriptor, project, assets, editor_map, revision_id = _seed_identity(workspace, intent)
        workspace.initialize(descriptor)
        artifacts = FilesystemArtifactStore(workspace)
        store = SQLiteProjectStore.open(workspace, artifacts)
        head = store.head_revision_id()
        if head is None:
            transaction = store.project_revision_transaction(None, artifacts)
            transaction.commit(
                revision_id,
                project,
                assets,
                editor_map,
                origin="generated",
            )
            head = store.head_revision_id()
        if head is None:
            raise StorageError("project seed publication did not advance the head")
        _verify_seed(store, intent, revision_id, head)
        _LOGGER.info(
            "mvp project initialized",
            extra={
                "event": "mvp_init_ready",
                "command": "init",
                "project_id": str(intent.project_id),
                "revision_id": str(revision_id),
                "head_revision_id": str(head),
            },
        )
        return InitResult(
            project_id=intent.project_id,
            chapter_id=intent.chapter_id,
            revision_id=revision_id,
            head_revision_id=head,
        )
    finally:
        release_init_lock(lock)


def bootstrap_catalog(
    project_root: Path,
    *,
    expected_head: UUID,
    assets_path: str,
) -> CatalogBootstrapResult:
    """Publish the first optional Visual Bible catalog as one exact child."""

    workspace = Workspace(project_root)
    descriptor = workspace.descriptor()
    relative, manifest, canonical = read_asset_manifest(workspace, assets_path)
    del relative
    if manifest.project_id != descriptor.project_id:
        raise InvalidDataError("asset manifest belongs to another project")
    if manifest.revision_id != expected_head:
        raise InvalidDataError("asset manifest names another base revision")
    if has_imported_approvals(manifest):
        raise InvalidDataError("catalog bootstrap rejects imported approvals")
    if manifest.concepts or manifest.renders or manifest.pages:
        raise InvalidDataError("catalog bootstrap accepts authoring records only")

    digest = assets_digest(manifest)
    child_id = uuid5(expected_head, _CATALOG_NAMESPACE + digest)
    artifacts = FilesystemArtifactStore(workspace)
    store = SQLiteProjectStore.open(workspace, artifacts)
    current_head = store.head_revision_id()
    if current_head is None:
        raise WorkflowConflictError("project has no published revision")
    if current_head != expected_head:
        try:
            existing = store.load_project_revision(child_id)
        except NemuError:
            raise WorkflowConflictError("catalog bootstrap head changed") from None
        if existing.assets.visual_bible != manifest.visual_bible:
            raise WorkflowConflictError("catalog bootstrap conflicts with published state")
        return CatalogBootstrapResult(
            project_id=descriptor.project_id,
            revision_id=child_id,
            head_revision_id=current_head,
            assets_sha256=digest,
        )

    parent = store.load_project_revision(expected_head)
    if not is_empty_catalog(parent.assets):
        raise WorkflowConflictError("catalog is already populated")
    if parent.project.id != descriptor.project_id:
        raise InvalidDataError("published project does not match the descriptor")
    if parent.manifest.revision_id != expected_head:
        raise StorageError("published revision identity is inconsistent")

    child_assets = AssetManifest(
        schema_version=1,
        project_id=descriptor.project_id,
        revision_id=child_id,
        sources=manifest.sources,
        references=manifest.references,
        concepts=manifest.concepts,
        renders=manifest.renders,
        pages=manifest.pages,
        visual_bible=manifest.visual_bible,
    )
    child_editor = parent.editor_map.model_copy(update={"revision_id": child_id})
    store.project_revision_transaction(expected_head, artifacts).commit(
        child_id,
        parent.project,
        child_assets,
        child_editor,
        origin="generated",
    )
    head = store.head_revision_id()
    if head is None:
        raise StorageError("catalog bootstrap did not advance the head")
    _LOGGER.info(
        "mvp catalog bootstrapped",
        extra={
            "event": "mvp_catalog_ready",
            "command": "catalog-bootstrap",
            "project_id": str(descriptor.project_id),
            "revision_id": str(child_id),
            "head_revision_id": str(head),
        },
    )
    return CatalogBootstrapResult(
        project_id=descriptor.project_id,
        revision_id=child_id,
        head_revision_id=head,
        assets_sha256=sha256(canonical),
    )


@dataclass(frozen=True, slots=True)
class PlanOptions:
    run_id: UUID
    chapter_id: UUID
    revision_id: UUID
    script: str
    story_only: bool = False
    continuity_input: str | None = None
    visual_revision_id: UUID | None = None
    scene_boundaries: str = "hybrid"
    scene_boundary_lines: tuple[int, ...] = ()
    max_pages: int = 12


@dataclass(frozen=True, slots=True)
class PlanResult:
    status: str
    stage: str
    run_id: UUID
    story_plan_id: str | None
    continuity_run_id: UUID | None
    continuity_id: str | None
    direction_run_id: UUID | None
    direction_id: str | None
    error_code: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "stage": self.stage,
            "run_id": str(self.run_id),
            "story_plan_id": self.story_plan_id,
            "continuity_run_id": (
                None if self.continuity_run_id is None else str(self.continuity_run_id)
            ),
            "continuity_id": self.continuity_id,
            "direction_run_id": (
                None if self.direction_run_id is None else str(self.direction_run_id)
            ),
            "direction_id": self.direction_id,
            "error_code": self.error_code,
        }


def _open_plan_service(root: Path, env_file: Path | None) -> object:
    from nemu_graph.transport.workflow_runtime import open_workflow_service

    return open_workflow_service(root, env_file=env_file)


def _verify_plan_base(
    root: Path,
    *,
    project_id: UUID,
    chapter_id: UUID,
    revision_id: UUID,
) -> None:
    workspace = Workspace(root)
    descriptor = workspace.descriptor()
    if descriptor.project_id != project_id:
        raise InvalidDataError("project descriptor does not match the planning project")
    reader = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    try:
        revision = reader.load_project_revision(revision_id)
    except NotFoundError:
        raise InvalidDataError("planning base revision does not exist") from None
    if revision.project.id != project_id:
        raise InvalidDataError("planning base revision belongs to another project")
    if revision.manifest.revision_id != revision_id:
        raise StorageError("planning base revision identity is inconsistent")
    if not any(chapter.id == chapter_id for chapter in revision.project.chapters):
        raise InvalidDataError("planning chapter is not part of the base revision")


def _ensure_empty_continuity(root: Path, story_plan_id: str) -> str:
    document = ContinuityInputV1(story_plan_id=story_plan_id)
    data = encode_continuity_input(document)
    relative = f"scripts/nemu-generated/continuity/{story_plan_id}.json"
    directory = owned_path(root, "scripts/nemu-generated/continuity")
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StorageError("generated continuity directory could not be created") from None
    path = owned_path(root, relative)
    try:
        publish_exclusive(path, data)
    except FileExistsError:
        existing = path.read_bytes()
        if existing != data:
            raise WorkflowConflictError("generated continuity evidence has other bytes") from None
    except OSError:
        raise StorageError("generated continuity evidence could not be published") from None
    return relative


def _story_status_code(status: object) -> str | None:
    return getattr(status, "error_code", None)


def plan_chapter(
    project_root: Path,
    options: PlanOptions,
    *,
    service: object | None = None,
    env_file: Path | None = None,
) -> PlanResult:
    """Run the existing story, continuity, and direction stages as one façade."""

    from nemu_graph.services.workflow_runs import StartWorkflow
    from nemu_graph.transport.workflow_runtime import (
        DirectionStartOptions,
        build_continuity_run_inputs,
        read_continuity,
        read_direction,
        read_story_plan,
        start_panel_direction,
    )

    root = Workspace(project_root).root
    descriptor = Workspace(root).descriptor()

    if options.story_only and (
        options.continuity_input is not None or options.visual_revision_id is not None
    ):
        raise InvalidDataError("--story-only excludes continuity and visual selectors")
    if options.scene_boundaries not in {"hybrid", "explicit"}:
        raise InvalidDataError("scene boundary mode is invalid")
    if type(options.max_pages) is not int or not 1 <= options.max_pages <= 100:
        raise InvalidDataError("max pages is invalid")
    _verify_plan_base(
        root,
        project_id=descriptor.project_id,
        chapter_id=options.chapter_id,
        revision_id=options.revision_id,
    )
    story_options = StoryPlanOptions(
        boundary_mode=options.scene_boundaries,  # type: ignore[arg-type]
        boundary_lines=tuple(options.scene_boundary_lines),
        max_pages=options.max_pages,
    )

    active_service = service

    def get_service() -> object:
        nonlocal active_service
        if active_service is None:
            active_service = _open_plan_service(root, env_file)
        return active_service

    try:
        story = read_story_plan(root, run_id=options.run_id)
    except (NotFoundError, NemuError) as error:
        if error.code not in {"not_found", "story_plan_not_ready"}:
            raise
        request = StartWorkflow(
            run_id=options.run_id,
            project_id=descriptor.project_id,
            chapter_id=options.chapter_id,
            revision_id=options.revision_id,
            generation_mode="story-plan",
            story_options=story_options,
        )
        status = get_service().start(request, script_path=options.script)  # type: ignore[attr-defined]
        if status.status != "completed":
            return PlanResult(
                status=str(status.status),
                stage="story_plan",
                run_id=options.run_id,
                story_plan_id=None,
                continuity_run_id=None,
                continuity_id=None,
                direction_run_id=None,
                direction_id=None,
                error_code=_story_status_code(status),
            )
        story = read_story_plan(root, run_id=options.run_id)

    plan = story.plan
    if (
        plan.project_id != descriptor.project_id
        or plan.chapter_id != options.chapter_id
        or plan.base_revision_id != options.revision_id
        or plan.options != story_options
    ):
        raise WorkflowConflictError("registered story plan uses other planning inputs")
    from nemu_graph.repositories.script_inputs import load_markdown_source

    source = load_markdown_source(Workspace(root), options.script)
    if source.sha256 != plan.source_sha256:
        raise WorkflowConflictError("story plan source bytes changed")

    if options.story_only:
        return PlanResult(
            status="completed",
            stage="story_plan",
            run_id=options.run_id,
            story_plan_id=story.plan_id,
            continuity_run_id=None,
            continuity_id=None,
            direction_run_id=None,
            direction_id=None,
            error_code=None,
        )

    visual_revision_id = options.visual_revision_id or options.revision_id
    continuity_run_id = uuid5(options.run_id, "nemu:plan:v1:continuity")
    direction_run_id = uuid5(options.run_id, "nemu:plan:v1:direction:" + str(visual_revision_id))

    continuity_path = options.continuity_input or _ensure_empty_continuity(root, story.plan_id)
    try:
        continuity = read_continuity(root, run_id=continuity_run_id)
    except (NotFoundError, NemuError) as error:
        if error.code not in {"not_found", "continuity_not_ready"}:
            raise
        inputs = build_continuity_run_inputs(
            root,
            story_plan_run_id=options.run_id,
            continuity_input_path=continuity_path,
            project_id=descriptor.project_id,
            chapter_id=options.chapter_id,
            revision_id=options.revision_id,
        )
        request = StartWorkflow(
            run_id=continuity_run_id,
            project_id=descriptor.project_id,
            chapter_id=options.chapter_id,
            revision_id=options.revision_id,
            generation_mode="visual-continuity",
            continuity=inputs,
        )
        status = get_service().start(request, continuity_input_path=continuity_path)  # type: ignore[attr-defined]
        if status.status != "completed":
            return PlanResult(
                status=str(status.status),
                stage="continuity",
                run_id=options.run_id,
                story_plan_id=story.plan_id,
                continuity_run_id=continuity_run_id,
                continuity_id=None,
                direction_run_id=None,
                direction_id=None,
                error_code=_story_status_code(status),
            )
        continuity = read_continuity(root, run_id=continuity_run_id)

    if (
        continuity.artifact.story_plan_id != story.plan_id
        or continuity.artifact.base_revision_id != options.revision_id
    ):
        raise WorkflowConflictError("registered continuity artifact uses other inputs")
    from nemu_graph.repositories.script_inputs import load_continuity_source

    continuity_source = load_continuity_source(Workspace(root), continuity_path)
    if continuity.artifact.input_sha256 != continuity_source.sha256:
        raise WorkflowConflictError("continuity input changed after registration")

    try:
        direction = read_direction(root, run_id=direction_run_id)
    except (NotFoundError, NemuError) as error:
        if error.code not in {"not_found", "direction_not_ready"}:
            raise
        status = start_panel_direction(
            root,
            DirectionStartOptions(
                run_id=direction_run_id,
                continuity_run_id=continuity_run_id,
                script_input=options.script,
                continuity_input=continuity_path,
                visual_revision_id=visual_revision_id,
            ),
            get_service(),  # type: ignore[arg-type]
        )
        if status.status != "completed":
            return PlanResult(
                status=str(status.status),
                stage="direction",
                run_id=options.run_id,
                story_plan_id=story.plan_id,
                continuity_run_id=continuity_run_id,
                continuity_id=continuity.continuity_id,
                direction_run_id=direction_run_id,
                direction_id=None,
                error_code=_story_status_code(status),
            )
        direction = read_direction(root, run_id=direction_run_id)

    manifest = direction.manifest
    if (
        manifest.story_plan_id != story.plan_id
        or manifest.continuity_id != continuity.continuity_id
        or manifest.visual_revision_id != visual_revision_id
        or manifest.base_revision_id != options.revision_id
    ):
        raise WorkflowConflictError("registered direction manifest uses other inputs")

    _LOGGER.info(
        "mvp planning completed",
        extra={
            "event": "mvp_plan_stage_ready",
            "command": "plan",
            "stage": "direction",
            "project_id": str(descriptor.project_id),
            "run_id": str(options.run_id),
        },
    )
    return PlanResult(
        status="completed",
        stage="direction",
        run_id=options.run_id,
        story_plan_id=story.plan_id,
        continuity_run_id=continuity_run_id,
        continuity_id=continuity.continuity_id,
        direction_run_id=direction_run_id,
        direction_id=direction.direction_id,
        error_code=None,
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def emit_json(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


__all__ = [
    "CatalogBootstrapResult",
    "InitResult",
    "PlanOptions",
    "PlanResult",
    "bootstrap_catalog",
    "initialize_project",
    "plan_chapter",
]
