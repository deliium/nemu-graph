"""Composition guide upload, preflight, dimensions, and denoise binding."""

from __future__ import annotations

import hashlib
from uuid import UUID

import httpx
import pytest
import support

from nemu_graph.domain.render_drafts import (
    ArtFrameV1,
    PanelRenderTargetV1,
    PreparedRenderInputV1,
    RenderParametersV1,
    RenderProvenanceV1,
    RenderReferenceV1,
)
from nemu_graph.domain.render_recipes import MANGA_COMPOSITION_RECIPE_ID
from nemu_graph.domain.values import VersionRef
from nemu_graph.errors import RenderUnavailableError
from nemu_graph.integrations.comfyui import ComfyUIRenderBackend
from nemu_graph.repositories.render_recipes import RenderRecipeRepository
from nemu_graph.repositories.workspace import Workspace

PROMPT_ID = UUID("22222222-aaaa-4aaa-8aaa-222222222222")
GUIDE_ID = UUID("33333333-aaaa-4aaa-8aaa-333333333333")
GUIDE = support.make_png(128, 192, color=(20, 20, 20))
GUIDE_SHA = hashlib.sha256(GUIDE).hexdigest()


class Server:
    def __init__(self) -> None:
        self.guide = GUIDE
        self.existing: dict[str, bytes] = {}
        self.uploads = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "0.15.0"}})
        if path.startswith("/object_info/"):
            class_type = path.split("/")[-1]
            return httpx.Response(200, json={class_type: _info(class_type)})
        if path == "/upload/image":
            self.uploads += 1
            form = request.read()
            name = _multipart_name(form)
            subfolder = _multipart_value(form, "subfolder")
            self.existing[f"{subfolder}/{name}"] = self.guide
            return httpx.Response(
                200,
                json={"name": name, "subfolder": subfolder, "type": "input"},
            )
        if path == "/view":
            if request.url.params.get("type") != "input":
                return httpx.Response(404)
            key = (
                f"{request.url.params.get('subfolder', '')}/"
                f"{request.url.params.get('filename', '')}"
            )
            data = self.existing.get(key)
            if data is None:
                return httpx.Response(404)
            return httpx.Response(200, content=data, headers={"content-type": "image/png"})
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
        required["ckpt_name"] = [["sd15.safetensors"], {}]
    elif class_type == "CLIPTextEncode":
        required.update({"text": ["STRING", {}], "clip": ["CLIP", {}]})
    elif class_type == "LoadImage":
        required["image"] = ["STRING", {}]
    elif class_type == "ImageScale":
        required.update(
            {
                "upscale_method": ["STRING", {}],
                "width": ["INT", {}],
                "height": ["INT", {}],
                "crop": ["STRING", {}],
                "image": ["IMAGE", {}],
            }
        )
    elif class_type == "VAEEncode":
        required.update({"pixels": ["IMAGE", {}], "vae": ["VAE", {}]})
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
    return {"input": {"required": required}, "api_node": False}


def _prepared(*, denoise: int | None = 550, width: int = 128) -> PreparedRenderInputV1:
    target = PanelRenderTargetV1(
        direction_id="a" * 64,
        structural_manifest_id="b" * 64,
        page_number=1,
        panel_id=UUID("4ab1afd1-00f1-5ac8-b044-73c89881a1da"),
    )
    provenance = RenderProvenanceV1(
        target_kind="panel",
        project_id=support.PROJECT_ID,
        direction_id="a" * 64,
        page_sha256="c" * 64,
        seed_sha256="d" * 64,
        structural_manifest_id="b" * 64,
        layout_sha256="e" * 64,
        source_sha256="f" * 64,
        prompt_sha256="1" * 64,
        logical_target="panel:x:1:4ab1afd1-00f1-5ac8-b044-73c89881a1da",
        panel_art_frame=ArtFrameV1(x=0, y=0, width=984, height=1536),
        composition_id="2" * 64,
        composition_guide_sha256=GUIDE_SHA,
        composition_plan_sha256="2" * 64,
    )
    return PreparedRenderInputV1(
        target=target,
        parameters=RenderParametersV1(
            seed=42,
            width=width,
            height=192,
            model="sd15.safetensors",
            model_version="sd15-operator-1",
            recipe_id=MANGA_COMPOSITION_RECIPE_ID,
            recipe_version=1,
            denoise_permille=denoise,
        ),
        positive="monochrome manga, bus",
        negative="photorealistic",
        references=(
            RenderReferenceV1(
                role="composition_guide",
                asset=VersionRef(id=GUIDE_ID, version=1),
                blob_id=GUIDE_ID,
                sha256=GUIDE_SHA,
            ),
        ),
        provenance=provenance,
    )


def _backend(server: Server) -> ComfyUIRenderBackend:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server.handler))
    return ComfyUIRenderBackend(
        "http://127.0.0.1:8188",
        client=client,
        read_reference=lambda reference: server.guide,
    )


def _recipe(tmp_path):
    return RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)[0]


def _preflight(backend, prepared, recipe):
    import asyncio

    return asyncio.run(backend.preflight(prepared, recipe, PROMPT_ID))


def test_preflight_uploads_guide_and_binds_denoise(tmp_path) -> None:
    server = Server()
    backend = _backend(server)
    prepared = _prepared()
    preflight = _preflight(backend, prepared, _recipe(tmp_path))
    assert server.uploads == 1
    graph = preflight.bound_workflow
    assert graph["4"]["inputs"]["image"].endswith(f"{GUIDE_SHA}.png")
    assert graph["7"]["inputs"]["denoise"] == 0.55
    assert graph["5"]["inputs"]["width"] == 128
    assert graph["9"]["inputs"]["filename_prefix"] == f"nemu/{PROMPT_ID}"


def test_duplicate_composition_guide_references_fail_closed(tmp_path) -> None:
    server = Server()
    backend = _backend(server)
    prepared = _prepared()
    duplicated = prepared.model_copy(
        update={"references": (*prepared.references, *prepared.references)}
    )
    with pytest.raises(RenderUnavailableError):
        _preflight(backend, duplicated, _recipe(tmp_path))


def test_guide_dimensions_must_match_the_render_request(tmp_path) -> None:
    server = Server()
    backend = _backend(server)
    prepared = _prepared(width=768)
    with pytest.raises(RenderUnavailableError):
        _preflight(backend, prepared, _recipe(tmp_path))


def test_changed_guide_bytes_under_the_same_name_fail_closed(tmp_path) -> None:
    server = Server()
    prompt_id = PROMPT_ID
    server.existing[f"nemu-references/{prompt_id}/{GUIDE_SHA}.png"] = support.make_png(
        128, 192, color=(1, 1, 1)
    )
    backend = _backend(server)
    with pytest.raises(RenderUnavailableError):
        _preflight(backend, _prepared(), _recipe(tmp_path))


def test_denoise_binding_requires_an_explicit_value(tmp_path) -> None:
    server = Server()
    backend = _backend(server)
    with pytest.raises(RenderUnavailableError):
        _preflight(backend, _prepared(denoise=None), _recipe(tmp_path))


def test_unknown_node_metadata_fails_closed(tmp_path) -> None:
    class Drop(Server):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/object_info/ImageScale":
                return httpx.Response(200, json={})
            return super().handler(request)

    backend = _backend(Drop())
    with pytest.raises(RenderUnavailableError):
        _preflight(backend, _prepared(), _recipe(tmp_path))
