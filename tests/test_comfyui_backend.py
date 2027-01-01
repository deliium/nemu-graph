"""Socket-free ComfyUI protocol behavior through a mock transport."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import support

from nemu_graph.domain.render_drafts import (
    ArtFrameV1,
    ConceptRenderSourceV1,
    ConceptRenderTargetV1,
    PreparedRenderInputV1,
    RenderParametersV1,
    RenderProvenanceV1,
    RenderReferenceV1,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import (
    RenderCancelUnsupportedError,
    RenderFailedError,
    RenderUnavailableError,
)
from nemu_graph.integrations.comfyui import (
    SUPPORTED_COMFYUI_VERSION,
    SUPPORTED_COMFYUI_VERSIONS,
    ComfyUIRenderBackend,
    comfyui_capabilities,
)
from nemu_graph.repositories.render_recipes import RenderRecipeRepository
from nemu_graph.repositories.workspace import Workspace


class Server:
    def __init__(self) -> None:
        self.version = SUPPORTED_COMFYUI_VERSION
        self.uploads: list[str] = []
        self.prompts: list[dict[str, object]] = []
        self.history: dict[str, object] | None = None
        self.queue_running: list[list[object]] = []
        self.queue_pending: list[list[object]] = []
        self.fail_prompt = False
        self.fail_history = False
        self.bad_model = False
        self.oversize = False
        self.cancel_404 = False
        self.cancel_false = False
        self.cancel_requests = 0
        self.drop_node: str | None = None
        self.input_bytes = support.make_png(64, 64, color=(1, 2, 3))
        self.output_bytes = support.make_png(64, 64, color=(4, 5, 6))
        self.existing_inputs: dict[str, bytes] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(
                200,
                json={
                    "system": {"comfyui_version": self.version},
                    "devices": [],
                },
            )
        if path.startswith("/object_info/"):
            if self.oversize:
                return httpx.Response(200, content=b"x" * (9 * 1024 * 1024))
            class_type = path.split("/")[-1]
            if class_type == self.drop_node:
                return httpx.Response(200, json={})
            info = _info(class_type)
            if class_type == "CheckpointLoaderSimple" and self.bad_model:
                info["input"]["required"]["ckpt_name"] = [["other.safetensors"], {}]
            return httpx.Response(200, json={class_type: info})
        if path == "/upload/image":
            form = request.read()
            self.uploads.append(path)
            name = _multipart_name(form)
            subfolder = _multipart_value(form, "subfolder")
            self.existing_inputs[f"{subfolder}/{name}"] = self.input_bytes
            return httpx.Response(
                200,
                json={"name": name, "subfolder": subfolder, "type": "input"},
            )
        if path == "/upload/image-bad":
            return httpx.Response(500)
        if path == "/prompt":
            if self.fail_prompt:
                raise httpx.ConnectError("lost acknowledgement", request=request)
            body = json.loads(request.read())
            self.prompts.append(body)
            return httpx.Response(200, json={"prompt_id": body["prompt_id"], "number": 1})
        if path.startswith("/history/"):
            if self.fail_history:
                raise httpx.ConnectError("history unavailable", request=request)
            if self.oversize:
                return httpx.Response(200, content=b"x" * (9 * 1024 * 1024))
            prompt_id = path.split("/")[-1]
            if self.history is None:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={prompt_id: self.history})
        if path == "/queue":
            return httpx.Response(
                200,
                json={
                    "queue_running": self.queue_running,
                    "queue_pending": self.queue_pending,
                },
            )
        if path == "/view":
            filename = request.url.params.get("filename", "")
            type_value = request.url.params.get("type")
            if type_value == "input":
                key = f"{request.url.params.get('subfolder', '')}/{filename}"
                if key not in self.existing_inputs:
                    return httpx.Response(404)
                return httpx.Response(
                    200, content=self.existing_inputs[key], headers={"content-type": "image/png"}
                )
            return httpx.Response(
                200, content=self.output_bytes, headers={"content-type": "image/png"}
            )
        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            self.cancel_requests += 1
            if self.cancel_404:
                return httpx.Response(404)
            if self.cancel_false:
                return httpx.Response(200, json={"cancelled": False})
            return httpx.Response(200, json={"cancelled": True})
        return httpx.Response(404)


def _multipart_name(form: bytes) -> str:
    marker = b'filename="'
    start = form.index(marker) + len(marker)
    return form[start : form.index(b'"', start)].decode()


def _multipart_value(form: bytes, name: str) -> str:
    marker = f'name="{name}"'.encode()
    start = form.index(marker) + len(marker)
    start = form.index(b"\r\n\r\n", start) + 4
    return form[start : form.index(b"\r\n--", start)].decode()


def _info(class_type: str) -> dict[str, object]:
    required: dict[str, object] = {}
    if class_type == "CheckpointLoaderSimple":
        required["ckpt_name"] = [["model.safetensors"], {}]
    elif class_type == "CLIPTextEncode":
        required.update({"text": ["STRING", {}], "clip": ["CLIP", {}]})
    elif class_type == "EmptyLatentImage":
        required.update({"width": ["INT", {}], "height": ["INT", {}], "batch_size": ["INT", {}]})
    elif class_type == "KSampler":
        required.update(
            {
                "seed": ["INT", {}],
                "steps": ["INT", {}],
                "cfg": ["FLOAT", {}],
                "sampler_name": ["STRING", {}],
                "scheduler": ["STRING", {}],
                "denoise": ["FLOAT", {}],
                "model": ["MODEL", {}],
                "positive": ["CONDITIONING", {}],
                "negative": ["CONDITIONING", {}],
                "latent_image": ["LATENT", {}],
            }
        )
    elif class_type == "VAEDecode":
        required.update({"samples": ["LATENT", {}], "vae": ["VAE", {}]})
    elif class_type == "SaveImage":
        required.update({"images": ["IMAGE", {}], "filename_prefix": ["STRING", {}]})
    elif class_type == "LoadImage":
        required["image"] = ["STRING", {}]
    return {"input": {"required": required}, "api_node": False}


def _prepared(*, with_reference: bool = False) -> PreparedRenderInputV1:
    references = ()
    if with_reference:
        references = (
            RenderReferenceV1(
                asset=VersionRef(id=support.CONCEPT_ID, version=1),
                blob_id=support.REFERENCE_ID,
                sha256=hashlib_placeholder(),
                entry=VersionRef(id=support.ENTRY_ID, version=1),
                approval=VersionRef(id=support.APPROVAL_ID, version=1),
                variant=VersionRef(id=support.VARIANT_ID, version=1),
            ),
        )
    target = ConceptRenderTargetV1(
        source=ConceptRenderSourceV1(
            visual_revision_id=UUID("b0000000-0000-4000-8000-000000000001")
        ),
        brief_id=support.BRIEF_ID,
        brief_version=1,
        sheet="general",
    )
    return PreparedRenderInputV1(
        target=target,
        parameters=RenderParametersV1(
            recipe_id="baseline-v1",
            recipe_version=1,
            model="model.safetensors",
            model_version="v1",
            seed=9,
            width=64,
            height=64,
        ),
        positive="rainy bus stop",
        negative="",
        references=references,
        provenance=RenderProvenanceV1(
            target_kind="concept",
            project_id=support.PROJECT_ID,
            chapter_id=support.CHAPTER_ID,
            visual_revision_id=UUID("b0000000-0000-4000-8000-000000000001"),
            brief_sha256="a" * 64,
            brief_id=support.BRIEF_ID,
            brief_version=1,
            sheet="general",
            source_sha256="b" * 64,
            prompt_sha256="c" * 64,
            logical_target=f"concept:{support.BRIEF_ID}@1:general",
            panel_art_frame=ArtFrameV1(x=0, y=0, width=64, height=64),
        ),
    )


def hashlib_placeholder() -> str:
    import hashlib

    return hashlib.sha256(support.make_png(64, 64, color=(1, 2, 3))).hexdigest()


def _backend(server: Server, *, ws=None, png: bytes | None = None):
    transport = httpx.MockTransport(server.handler)
    client = httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False)
    reference_png = png or support.make_png(64, 64, color=(1, 2, 3))
    backend = ComfyUIRenderBackend(
        "http://127.0.0.1:8188",
        client=client,
        read_reference=lambda reference: reference_png,
        ws_connector=ws,
        total_wait=0.05,
        poll_interval=0.001,
    )
    return backend, client


def _recipe(tmp_path: Path, *, with_reference: bool = False):
    workspace = Workspace(tmp_path)
    if not with_reference:
        return RenderRecipeRepository(workspace).load("baseline-v1")
    payload = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "src/nemu_graph/integrations/data/comfyui-baseline-v1.json"
        ).read_text(encoding="utf-8")
    )
    payload["references"] = [
        {
            "asset_id": str(support.CONCEPT_ID),
            "asset_version": 1,
            "node_id": "9",
            "input_name": "image",
        }
    ]
    payload["graph"]["9"] = {
        "class_type": "LoadImage",
        "inputs": {"image": {"bind": "reference"}},
    }
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    payload["id"] = "project-reference"
    (directory / "project-reference.json").write_text(json.dumps(payload), encoding="utf-8")
    return RenderRecipeRepository(workspace).load("project-reference")


@pytest.mark.anyio
async def _run(coro):
    return await coro


def test_version_mismatch_uploads_and_submits_nothing(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.version = "0.3.0"
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            with pytest.raises(RenderUnavailableError):
                await backend.preflight(_prepared(), recipe, UUID(int=1))
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.uploads == []
    assert server.prompts == []


@pytest.mark.parametrize("version", SUPPORTED_COMFYUI_VERSIONS)
def test_audited_versions_pass_baseline_preflight(tmp_path: Path, version: str) -> None:
    import asyncio

    server = Server()
    server.version = version
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            profile = comfyui_capabilities(version)
            assert profile.version == version
            preflight = await backend.preflight(
                _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000020")
            )
            assert preflight.workflow_sha256
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.uploads == []
    assert server.prompts == []


@pytest.mark.parametrize("version", ["0.15.1", "0.46.0", "0.47.1", "1.0.0"])
def test_unlisted_versions_still_fail_closed(tmp_path: Path, version: str) -> None:
    import asyncio

    server = Server()
    server.version = version
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            with pytest.raises(RenderUnavailableError):
                await backend.preflight(
                    _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000021")
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_missing_node_capability_still_fails_closed_on_0_15(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.version = "0.15.0"
    server.drop_node = "KSampler"
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            with pytest.raises(RenderUnavailableError):
                await backend.preflight(
                    _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000022")
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.uploads == []
    assert server.prompts == []


def test_successful_preflight_submit_observe_and_fetch(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    prompt_id = UUID("dddddddd-0000-4000-8000-000000000001")
    server.history = {
        "status": {"status_str": "success", "completed": True},
        "outputs": {
            "7": {
                "images": [
                    {
                        "filename": f"{prompt_id}_00001_.png",
                        "subfolder": "nemu",
                        "type": "output",
                    }
                ]
            }
        },
    }
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            preflight = await backend.preflight(_prepared(), recipe, prompt_id)
            assert preflight.workflow_sha256
            submitted = await backend.submit(preflight, prompt_id, UUID(int=2))
            assert submitted.accepted is True
            observation = await backend.observe(prompt_id)
            assert observation.state == "output_ready"
            assert observation.output is not None
            data = await backend.fetch_output(prompt_id, observation.output)
            assert data == server.output_bytes
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert len(server.prompts) == 1
    assert server.prompts[0]["prompt_id"] == str(prompt_id)
    graph = server.prompts[0]["prompt"]
    assert graph["1"]["inputs"]["ckpt_name"] == "model.safetensors"
    assert graph["7"]["inputs"]["filename_prefix"] == f"nemu/{prompt_id}"


def test_lost_submit_acknowledgement_is_uncertain(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.fail_prompt = True
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            preflight = await backend.preflight(
                _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000002")
            )
            submission = await backend.submit(
                preflight, UUID("dddddddd-0000-4000-8000-000000000002"), UUID(int=3)
            )
            assert submission.accepted is False
            assert submission.uncertain is True
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_missing_history_uses_queue_presence_and_then_unknown(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    prompt_id = UUID("dddddddd-0000-4000-8000-000000000003")
    server.queue_running = [[1, str(prompt_id), {}, {}, []]]
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            await backend.preflight(_prepared(), recipe, prompt_id)
            observation = await backend.observe(prompt_id)
            assert observation.state == "running"
            server.queue_running = []
            assert (await backend.observe(prompt_id)).state == "unknown"
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_websocket_failure_falls_back_to_http_without_error(tmp_path: Path) -> None:
    import asyncio

    async def broken(_url: str):
        raise OSError("disconnected")

    server = Server()
    backend, client = _backend(server, ws=broken)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            await backend.preflight(
                _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000004")
            )
            assert (
                await backend.observe(UUID("dddddddd-0000-4000-8000-000000000004"))
            ).state == "unknown"
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_missing_model_choice_fails_before_upload_or_submit(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.bad_model = True
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            with pytest.raises(RenderUnavailableError):
                await backend.preflight(
                    _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000011")
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.uploads == []
    assert server.prompts == []


def test_history_failure_is_unknown_not_terminal_failure(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.fail_history = True
    backend, client = _backend(server)
    prompt_id = UUID("dddddddd-0000-4000-8000-000000000012")

    async def scenario():
        try:
            return await backend.observe(prompt_id)
        finally:
            await client.aclose()

    assert asyncio.run(scenario()).state == "unknown"


def test_reference_upload_binds_verified_bytes(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    prompt_id = UUID("dddddddd-0000-4000-8000-000000000005")
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path, with_reference=True)

    async def scenario():
        try:
            preflight = await backend.preflight(_prepared(with_reference=True), recipe, prompt_id)
            graph = preflight.bound_workflow
            assert graph["9"]["inputs"]["image"].endswith(".png")
            assert "nemu-references/" in graph["9"]["inputs"]["image"]
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.uploads


def test_oversized_json_is_rejected_as_unavailable(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.oversize = True
    backend, client = _backend(server)
    recipe, _ = _recipe(tmp_path)

    async def scenario():
        try:
            with pytest.raises(RenderUnavailableError):
                await backend.preflight(
                    _prepared(), recipe, UUID("dddddddd-0000-4000-8000-000000000006")
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_cancel_route_is_targeted_and_unsupported_route_is_distinct(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    backend, client = _backend(server)
    prompt_id = UUID("dddddddd-0000-4000-8000-000000000007")

    async def scenario():
        try:
            assert await backend.cancel(prompt_id) is True
            server.cancel_404 = True
            with pytest.raises(RenderCancelUnsupportedError):
                await backend.cancel(prompt_id)
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_cancel_false_is_not_acknowledged(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.cancel_false = True
    backend, client = _backend(server)

    async def scenario():
        try:
            assert await backend.cancel(UUID("dddddddd-0000-4000-8000-000000000008")) is False
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_0_15_cancel_fails_closed_without_the_targeted_route(tmp_path: Path) -> None:
    import asyncio

    server = Server()
    server.version = "0.15.0"
    backend, client = _backend(server)

    async def scenario():
        try:
            with pytest.raises(RenderCancelUnsupportedError):
                await backend.cancel(UUID("dddddddd-0000-4000-8000-000000000023"))
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert server.cancel_requests == 0


def test_history_output_must_match_the_prompt_and_be_unique(tmp_path: Path) -> None:
    import asyncio

    prompt_id = UUID("dddddddd-0000-4000-8000-000000000009")

    def history(images: list[dict[str, str]]) -> dict[str, object]:
        return {
            "status": {"status_str": "success", "completed": True},
            "outputs": {"7": {"images": images}},
        }

    async def observe(server: Server):
        backend, client = _backend(server)
        try:
            return await backend.observe(prompt_id)
        finally:
            await client.aclose()

    good = {
        "filename": f"{prompt_id}_00001_.png",
        "subfolder": "nemu",
        "type": "output",
    }
    server = Server()
    server.history = history([good])
    assert asyncio.run(observe(server)).state == "output_ready"

    server = Server()
    server.history = history([{**good, "filename": "other_00001_.png"}])
    assert asyncio.run(observe(server)).state == "failed"

    server = Server()
    server.history = history([good, {**good, "filename": f"{prompt_id}_00002_.png"}])
    assert asyncio.run(observe(server)).state == "failed"


def test_fetch_output_rejects_a_foreign_prompt_result(tmp_path: Path) -> None:
    import asyncio

    from nemu_graph.services.ports import RenderOutputRef

    server = Server()
    backend, client = _backend(server)

    async def scenario():
        try:
            with pytest.raises(RenderFailedError):
                await backend.fetch_output(
                    UUID("dddddddd-0000-4000-8000-000000000010"),
                    RenderOutputRef(filename="other_00001_.png", subfolder="nemu"),
                )
        finally:
            await client.aclose()

    asyncio.run(scenario())
