"""Composition img2img recipe shape, role binding, and denoise propagation."""

from __future__ import annotations

from pathlib import Path

import pytest

from nemu_graph.domain.render_recipes import (
    MANGA_COMPOSITION_RECIPE_ID,
    materialize_graph,
    recipe_digest,
)
from nemu_graph.repositories.render_recipes import RenderRecipeRepository
from nemu_graph.repositories.workspace import Workspace


def _materialize(recipe, **updates):
    values = {
        "checkpoint": "animagine-xl-3.1.safetensors",
        "positive": "monochrome manga, bus",
        "negative": "photorealistic",
        "seed": 42,
        "width": 768,
        "height": 1152,
        "output_prefix": "nemu/test",
        "denoise": 0.55,
        "reference_names": {"role:composition_guide": "nemu-references/x/guide.png"},
    }
    values.update(updates)
    return materialize_graph(recipe, **values)


def test_composition_recipe_is_stock_img2img_with_one_output(tmp_path: Path) -> None:
    recipe, digest = RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)
    assert recipe.id == MANGA_COMPOSITION_RECIPE_ID
    assert digest == recipe_digest(recipe)
    classes = [node["class_type"] for node in recipe.graph.values()]
    assert classes.count("LoadImage") == 1
    assert classes.count("VAEEncode") == 1
    assert classes.count("KSampler") == 1
    assert classes.count("SaveImage") == 1
    assert "denoise" in recipe.bindings
    assert recipe.references[0].role == "composition_guide"
    assert recipe.references[0].asset_id is None


def test_role_binding_and_denoise_are_materialized(tmp_path: Path) -> None:
    recipe, _ = RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)
    graph = _materialize(recipe)
    assert graph["4"]["inputs"]["image"] == "nemu-references/x/guide.png"
    assert graph["7"]["inputs"]["denoise"] == 0.55
    assert graph["5"]["inputs"]["width"] == 768
    assert graph["5"]["inputs"]["height"] == 1152
    assert graph["1"]["inputs"]["ckpt_name"] == "animagine-xl-3.1.safetensors"


def test_graph_has_one_unbroken_img2img_path(tmp_path: Path) -> None:
    recipe, _ = RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)
    graph = _materialize(recipe)
    assert graph["4"]["class_type"] == "LoadImage"
    assert graph["5"]["inputs"]["image"] == ["4", 0]
    assert graph["6"]["inputs"]["pixels"] == ["5", 0]
    assert graph["6"]["inputs"]["vae"] == ["1", 2]
    assert graph["7"]["inputs"]["latent_image"] == ["6", 0]
    assert graph["7"]["inputs"]["model"] == ["1", 0]
    assert graph["7"]["inputs"]["positive"] == ["2", 0]
    assert graph["7"]["inputs"]["negative"] == ["3", 0]
    assert graph["8"]["inputs"]["samples"] == ["7", 0]
    assert graph["8"]["inputs"]["vae"] == ["1", 2]
    assert graph["9"]["inputs"]["images"] == ["8", 0]
    assert graph["9"]["class_type"] == "SaveImage"
    # The guide must never feed SaveImage directly, and SaveImage must not
    # reuse the loaded guide or the VAEEncode output.
    assert ["4", 0] not in [
        value for value in graph["9"]["inputs"].values() if isinstance(value, list)
    ]
    assert ["6", 0] not in [
        value for value in graph["9"]["inputs"].values() if isinstance(value, list)
    ]
    assert ["4", 0] not in [
        value for value in graph["7"]["inputs"].values() if isinstance(value, list)
    ]


def test_missing_guide_reference_fails_closed(tmp_path: Path) -> None:
    recipe, _ = RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)
    with pytest.raises(ValueError):
        _materialize(recipe, reference_names={})


def test_missing_denoise_fails_closed(tmp_path: Path) -> None:
    recipe, _ = RenderRecipeRepository(Workspace(tmp_path)).load(MANGA_COMPOSITION_RECIPE_ID)
    with pytest.raises(ValueError):
        _materialize(recipe, denoise=None)


def test_existing_text2img_recipes_keep_their_literal_denoise(tmp_path: Path) -> None:
    repository = RenderRecipeRepository(Workspace(tmp_path))
    v2, _ = repository.load("manga-storyboard-v2")
    graph = materialize_graph(
        v2,
        checkpoint="animagine-xl-3.1.safetensors",
        positive="manga",
        negative="photo",
        seed=42,
        width=768,
        height=1152,
        output_prefix="nemu/test",
        reference_names={},
    )
    assert graph["5"]["inputs"]["denoise"] == 1.0
    assert "denoise" not in v2.bindings
