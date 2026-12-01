"""Owned ComfyUI recipe resource and project-local recipe loading."""

from __future__ import annotations

from importlib.resources import files

from nemu_graph.domain.render_recipes import (
    MAX_RECIPE_BYTES,
    RenderRecipeV1,
    parse_render_recipe,
    recipe_digest,
)
from nemu_graph.errors import InvalidDataError, NotFoundError, StorageError
from nemu_graph.repositories.workspace import Workspace, owned_path

BASELINE_RECIPE_ID = "baseline-v1"
_RECIPE_DIRECTORY = ".nemu/render-recipes"
_PROJECT_RECIPE_ID = "project-"


class RenderRecipeRepository:
    """Read the reserved baseline or one explicitly trusted project recipe."""

    def __init__(self, workspace: Workspace) -> None:
        self._workspace = workspace

    def load(self, recipe_id: str) -> tuple[RenderRecipeV1, str]:
        if not isinstance(recipe_id, str) or not recipe_id.strip():
            raise InvalidDataError("render recipe is invalid")
        if recipe_id == BASELINE_RECIPE_ID:
            data = _baseline_bytes()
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


def _baseline_bytes() -> bytes:
    try:
        resource = files("nemu_graph.integrations.data").joinpath("comfyui-baseline-v1.json")
        return resource.read_bytes()
    except (OSError, ModuleNotFoundError):
        raise StorageError("baseline render recipe is missing") from None


__all__ = ["BASELINE_RECIPE_ID", "RenderRecipeRepository"]
