"""Versioned ComfyUI API recipes stay stock-node, bounded and deterministic."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from nemu_graph.domain.render_recipes import (
    materialize_graph,
    parse_render_recipe,
    recipe_digest,
)
from nemu_graph.errors import ConfigError, InvalidDataError, NotFoundError
from nemu_graph.repositories.render_recipes import RenderRecipeRepository
from nemu_graph.repositories.workspace import Workspace
from nemu_graph.settings import load_settings


def _baseline_bytes() -> bytes:
    from importlib.resources import files

    return files("nemu_graph.integrations.data").joinpath("comfyui-baseline-v1.json").read_bytes()


def _baseline_payload() -> dict[str, object]:
    return json.loads(_baseline_bytes())


def _bindings(**values: object) -> dict[str, object]:
    data: dict[str, object] = {
        "checkpoint": "sd15.safetensors",
        "positive": "rainy stop",
        "negative": "",
        "seed": 7,
        "width": 512,
        "height": 512,
        "output_prefix": "nemu/abc",
    }
    data.update(values)
    return data


def test_baseline_recipe_uses_stock_nodes_and_one_output(tmp_path: Path) -> None:
    repository = RenderRecipeRepository(Workspace(tmp_path))
    recipe, digest = repository.load("baseline-v1")
    classes = [node["class_type"] for node in recipe.graph.values()]
    assert classes.count("SaveImage") == 1
    assert recipe.output_node_id == "7"
    assert "LoadImage" not in classes
    assert recipe.capabilities == ()
    assert digest == recipe_digest(recipe)


def test_manga_storyboard_recipe_is_bundled_and_binds_the_operator_checkpoint(
    tmp_path: Path,
) -> None:
    repository = RenderRecipeRepository(Workspace(tmp_path))
    recipe, digest = repository.load("manga-storyboard-v1")
    assert recipe.id == "manga-storyboard-v1"
    assert recipe.version == 1
    assert recipe.bindings["checkpoint"].node_id == "1"
    assert recipe.graph["1"]["inputs"]["ckpt_name"] == {"bind": "checkpoint"}
    assert digest == recipe_digest(recipe)
    graph = materialize_graph(
        recipe,
        reference_names={},
        **_bindings(checkpoint="meinamix.safetensors", positive="manga panel"),
    )
    assert graph["1"]["inputs"]["ckpt_name"] == "meinamix.safetensors"
    assert graph["2"]["inputs"]["text"] == "manga panel"


def test_manga_v2_recipe_is_bundled_and_isolates_the_prompt_change(
    tmp_path: Path,
) -> None:
    repository = RenderRecipeRepository(Workspace(tmp_path))
    v1, v1_digest = repository.load("manga-storyboard-v1")
    v2, v2_digest = repository.load("manga-storyboard-v2")
    assert v2.id == "manga-storyboard-v2"
    assert v2.version == 2
    # The sampling graph and bindings match v1 so an A/B render isolates the
    # prompt profile rather than mixing in a sampler change.
    assert v2.graph == v1.graph
    assert v2.bindings == v1.bindings
    assert v2.output_node_id == v1.output_node_id
    assert v2_digest == recipe_digest(v2)
    assert v2_digest != v1_digest
    graph = materialize_graph(
        v2,
        reference_names={},
        **_bindings(checkpoint="animagine-xl-3.1.safetensors"),
    )
    assert graph["1"]["inputs"]["ckpt_name"] == "animagine-xl-3.1.safetensors"


def test_materialization_is_deterministic_and_does_not_mutate_the_recipe(
    tmp_path: Path,
) -> None:
    recipe, _ = RenderRecipeRepository(Workspace(tmp_path)).load("baseline-v1")
    before = copy.deepcopy(recipe.graph)
    first = materialize_graph(recipe, reference_names={}, **_bindings())
    second = materialize_graph(recipe, reference_names={}, **_bindings())
    assert first == second
    assert recipe.graph == before
    assert first["2"]["inputs"]["text"] == "rainy stop"
    assert first["3"]["inputs"]["text"] == ""
    assert first["7"]["inputs"]["filename_prefix"] == "nemu/abc"


def test_project_recipe_cannot_shadow_the_reserved_baseline(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    payload = _baseline_payload()
    payload["version"] = 9
    (directory / "baseline-v1.json").write_text(json.dumps(payload), encoding="utf-8")
    recipe, _ = RenderRecipeRepository(workspace).load("baseline-v1")
    assert recipe.version == 1


def test_project_recipe_cannot_shadow_the_reserved_manga_recipe(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    payload = _baseline_payload()
    payload["id"] = "manga-storyboard-v1"
    payload["version"] = 9
    (directory / "manga-storyboard-v1.json").write_text(json.dumps(payload), encoding="utf-8")
    recipe, _ = RenderRecipeRepository(workspace).load("manga-storyboard-v1")
    assert recipe.version == 1
    assert recipe.id == "manga-storyboard-v1"


def test_project_recipe_cannot_shadow_the_reserved_manga_v2_recipe(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    payload = _baseline_payload()
    payload["id"] = "manga-storyboard-v2"
    payload["version"] = 9
    (directory / "manga-storyboard-v2.json").write_text(json.dumps(payload), encoding="utf-8")
    recipe, _ = RenderRecipeRepository(workspace).load("manga-storyboard-v2")
    assert recipe.version == 2
    assert recipe.id == "manga-storyboard-v2"


def test_trusted_project_recipe_loads_by_logical_id(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    payload = _baseline_payload()
    payload["id"] = "project-custom"
    (directory / "project-custom.json").write_text(json.dumps(payload), encoding="utf-8")
    recipe, _ = RenderRecipeRepository(workspace).load("project-custom")
    assert recipe.id == "project-custom"


def test_untrusted_recipe_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(InvalidDataError):
        RenderRecipeRepository(Workspace(tmp_path)).load("custom")
    with pytest.raises(NotFoundError):
        RenderRecipeRepository(Workspace(tmp_path)).load("project-missing")


def test_editor_format_and_extra_outputs_are_rejected() -> None:
    with pytest.raises(ValueError):
        parse_render_recipe(
            json.dumps({"nodes": [], "links": []}).encode(), expected_id="baseline-v1"
        )
    payload = _baseline_payload()
    payload["graph"]["8"] = {
        "class_type": "SaveImage",
        "inputs": {"images": ["6", 0], "filename_prefix": "other"},
    }
    with pytest.raises(ValueError):
        parse_render_recipe(json.dumps(payload).encode(), expected_id="baseline-v1")


def test_output_prefix_must_be_the_reserved_binding() -> None:
    payload = _baseline_payload()
    payload["graph"]["7"]["inputs"]["filename_prefix"] = "literal/path"
    with pytest.raises(ValueError):
        parse_render_recipe(json.dumps(payload).encode(), expected_id="baseline-v1")


def test_unbound_load_image_is_rejected() -> None:
    payload = _baseline_payload()
    payload["graph"]["9"] = {
        "class_type": "LoadImage",
        "inputs": {"image": "unbound.png"},
    }
    with pytest.raises(ValueError):
        parse_render_recipe(json.dumps(payload).encode(), expected_id="baseline-v1")


def test_oversize_project_recipe_is_rejected(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    (directory / "project-large.json").write_bytes(b"{" + b" " * (512 * 1024) + b"}")
    with pytest.raises(InvalidDataError):
        RenderRecipeRepository(workspace).load("project-large")


def test_project_recipe_symlink_is_rejected(tmp_path: Path) -> None:
    workspace = Workspace(tmp_path)
    directory = tmp_path / ".nemu" / "render-recipes"
    directory.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text(json.dumps(_baseline_payload()), encoding="utf-8")
    (directory / "project-link.json").symlink_to(target)
    with pytest.raises(InvalidDataError):
        RenderRecipeRepository(workspace).load("project-link")


def test_conflicting_binding_is_rejected() -> None:
    payload = _baseline_payload()
    payload["bindings"]["seed"] = {"node_id": "7", "input_name": "filename_prefix"}
    with pytest.raises(ValueError):
        parse_render_recipe(json.dumps(payload).encode(), expected_id="baseline-v1")


def test_duplicate_json_keys_are_rejected() -> None:
    text = '{"id":"baseline-v1","id":"baseline-v1","version":1}'
    with pytest.raises(ValueError):
        parse_render_recipe(text.encode(), expected_id="baseline-v1")


def test_recipe_id_must_match_its_logical_name() -> None:
    payload = _baseline_payload()
    payload["id"] = "other"
    with pytest.raises(ValueError):
        parse_render_recipe(json.dumps(payload).encode(), expected_id="baseline-v1")


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8188",
        "http://example.com:8188",
        "http://127.0.0.1:8188/api",
        "http://user:pass@127.0.0.1:8188",
        "http://127.0.0.1:99999",
    ],
)
def test_non_loopback_or_unsafe_base_urls_are_rejected(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("NEMU_COMFYUI_BASE_URL", url)
    with pytest.raises(ConfigError):
        load_settings()
