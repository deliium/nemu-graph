"""Owned ComfyUI recipe resource and project-local recipe loading."""

from __future__ import annotations

from importlib.resources import files

from nemu_graph.domain.render_recipes import (
    BASELINE_RECIPE_ID,
    BUNDLED_RECIPE_IDS,
    MANGA_COMPOSITION_RECIPE_ID,
    MANGA_STORYBOARD_RECIPE_ID,
    MANGA_STORYBOARD_V2_RECIPE_ID,
    MAX_RECIPE_BYTES,
    RenderRecipeV1,
    parse_render_recipe,
    recipe_digest,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path

_RECIPE_DIRECTORY = ".nemu/render-recipes"
_PROJECT_RECIPE_ID = "project-"
_BUNDLED_RECIPE_FILES = {
    BASELINE_RECIPE_ID: "comfyui-baseline-v1.json",
    MANGA_STORYBOARD_RECIPE_ID: "comfyui-manga-storyboard-v1.json",
    MANGA_STORYBOARD_V2_RECIPE_ID: "comfyui-manga-storyboard-v2.json",
    MANGA_COMPOSITION_RECIPE_ID: "comfyui-manga-composition-img2img-v1.json",
}
assert set(_BUNDLED_RECIPE_FILES) == set(BUNDLED_RECIPE_IDS)


class RenderRecipeRepository:
    """Read the reserved baseline or one explicitly trusted project recipe."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    def load(self, recipe_id: str) -> tuple[RenderRecipeV1, str]:
        if not isinstance(recipe_id, str) or not recipe_id.strip():
            raise InvalidDataError("render recipe is invalid")
        bundled = _BUNDLED_RECIPE_FILES.get(recipe_id)
        if bundled is not None:
            data = _bundled_bytes(bundled)
        else:
            if not recipe_id.startswith(_PROJECT_RECIPE_ID) or "/" in recipe_id:
                raise InvalidDataError("render recipe is not trusted")
            relative = f"{_RECIPE_DIRECTORY}/{recipe_id}.json"
            path = owned_path(self._workspace.root, relative)
            if not path.exists():
                raise NotFoundError("render recipe not found")
            if not path.is_file():
                raise StorageError("render recipe is not a regular file")
            try:
                if path.stat().st_size > MAX_RECIPE_BYTES:
                    raise InvalidDataError("render recipe is too large")
                data = path.read_bytes()
            except OSError:
                raise StorageError("render recipe could not be read") from None
        try:
            recipe = parse_render_recipe(data, expected_id=recipe_id)
        except ValueError:
            raise InvalidDataError("render recipe is invalid") from None
        return recipe, recipe_digest(recipe)


def _bundled_bytes(filename: str) -> bytes:
    try:
        resource = files("nemu_graph.integrations.data").joinpath(filename)
        return resource.read_bytes()
    except (OSError, ModuleNotFoundError):
        raise StorageError("bundled render recipe is missing") from None


__all__ = [
    "BASELINE_RECIPE_ID",
    "BUNDLED_RECIPE_IDS",
    "MANGA_COMPOSITION_RECIPE_ID",
    "MANGA_STORYBOARD_RECIPE_ID",
    "MANGA_STORYBOARD_V2_RECIPE_ID",
    "RenderRecipeRepository",
]
