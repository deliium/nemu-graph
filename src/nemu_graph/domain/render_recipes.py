"""Versioned, IO-free ComfyUI API-format recipe contracts.

Recipes are validated once and materialized into a fresh API graph per render.
Only declared bindings may change; a literal graph value is never overridden by
story content, a filesystem path or a URL.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field, model_validator

from nemu_graph.domain.values import FrozenDomainModel, NonBlankText, PositiveInt

MAX_RECIPE_BYTES = 512 * 1024
MAX_RECIPE_NODES = 256
BASELINE_RECIPE_ID = "baseline-v1"
MANGA_STORYBOARD_RECIPE_ID = "manga-storyboard-v1"
MANGA_STORYBOARD_V2_RECIPE_ID = "manga-storyboard-v2"
MANGA_COMPOSITION_RECIPE_ID = "manga-composition-img2img-v1"
BUNDLED_RECIPE_IDS = (
    BASELINE_RECIPE_ID,
    MANGA_STORYBOARD_RECIPE_ID,
    MANGA_STORYBOARD_V2_RECIPE_ID,
    MANGA_COMPOSITION_RECIPE_ID,
)
REQUIRED_BINDINGS = (
    "checkpoint",
    "positive",
    "negative",
    "seed",
    "width",
    "height",
    "filename_prefix",
)
OPTIONAL_BINDING_KEYS = frozenset({"denoise"})
SCALAR_BINDING_KEYS = frozenset((*REQUIRED_BINDINGS, *OPTIONAL_BINDING_KEYS))
NodeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class NodeBindingV1(FrozenDomainModel):
    node_id: NodeId
    input_name: NonBlankText


class ReferenceBindingV1(FrozenDomainModel):
    asset_id: NonBlankText | None = None
    asset_version: PositiveInt | None = None
    role: Literal["composition_guide"] | None = None
    node_id: NodeId
    input_name: NonBlankText = "image"

    @model_validator(mode="after")
    def _binding_selects_one_reference(self) -> ReferenceBindingV1:
        if (self.asset_id is None) == (self.role is None):
            raise ValueError("recipe reference binding is ambiguous")
        if self.asset_version is not None and self.asset_id is None:
            raise ValueError("recipe reference version has no asset")
        return self


class RenderRecipeV1(FrozenDomainModel):
    schema_version: Literal[1] = 1
    id: NonBlankText
    version: PositiveInt
    graph: dict[NodeId, dict[str, object]]
    bindings: dict[NonBlankText, NodeBindingV1]
    references: tuple[ReferenceBindingV1, ...] = ()
    capabilities: tuple[NonBlankText, ...] = ()
    output_node_id: NodeId

    @model_validator(mode="after")
    def _recipe_is_bindable(self) -> RenderRecipeV1:
        if not self.graph or len(self.graph) > MAX_RECIPE_NODES:
            raise ValueError("recipe graph size is invalid")
        for _node_id, node in self.graph.items():
            if not isinstance(node, dict) or set(node) != {"class_type", "inputs"}:
                raise ValueError("recipe node shape is invalid")
            if not isinstance(node["class_type"], str) or not node["class_type"].strip():
                raise ValueError("recipe node class is invalid")
            inputs = node["inputs"]
            if not isinstance(inputs, dict):
                raise ValueError("recipe node inputs are invalid")
            for value in inputs.values():
                _validate_value(value, self.graph)
        declared_bindings = set(self.bindings)
        if not set(REQUIRED_BINDINGS).issubset(declared_bindings):
            raise ValueError("recipe scalar bindings are incomplete")
        if not declared_bindings.issubset(SCALAR_BINDING_KEYS):
            raise ValueError("recipe scalar bindings are unsupported")
        claimed: set[tuple[str, str]] = set()
        for name, binding in self.bindings.items():
            _require_slot(self.graph, binding.node_id, binding.input_name)
            key = (binding.node_id, binding.input_name)
            if key in claimed:
                raise ValueError("recipe bindings conflict")
            claimed.add(key)
            del name
        output = self.graph[self.output_node_id]
        if output["class_type"] != "SaveImage":
            raise ValueError("recipe output must be stock SaveImage")
        save_nodes = [
            node_id for node_id, node in self.graph.items() if node["class_type"] == "SaveImage"
        ]
        if save_nodes != [self.output_node_id]:
            raise ValueError("recipe must declare exactly one output")
        prefix = self.bindings["filename_prefix"]
        if (prefix.node_id, prefix.input_name) != (self.output_node_id, "filename_prefix"):
            raise ValueError("recipe output prefix must be the reserved binding")
        if self._literal(self.output_node_id, "filename_prefix") is not None:
            raise ValueError("recipe output prefix must not be a literal")
        for reference in self.references:
            _require_slot(self.graph, reference.node_id, reference.input_name)
            if self.graph[reference.node_id]["class_type"] != "LoadImage":
                raise ValueError("recipe reference must bind LoadImage")
            key = (reference.node_id, reference.input_name)
            if key in claimed:
                raise ValueError("recipe bindings conflict")
            claimed.add(key)
        for reference in self.references:
            if reference.asset_id is not None and not reference.asset_id.strip():
                raise ValueError("recipe reference asset is invalid")
        for capability in self.capabilities:
            if capability not in self.graph:
                raise ValueError("recipe capability node is missing")
        for node_id, node in self.graph.items():
            if node["class_type"] == "LoadImage" and (node_id, "image") not in claimed:
                raise ValueError("recipe has an unbound LoadImage")
        return self

    def _literal(self, node_id: str, input_name: str) -> object | None:
        inputs = self.graph[node_id]["inputs"]
        assert isinstance(inputs, dict)
        value = inputs.get(input_name)
        if isinstance(value, dict) and set(value) == {"bind"}:
            return None
        return value


def _validate_value(value: object, graph: dict[str, dict[str, object]]) -> None:
    if isinstance(value, dict):
        if set(value) == {"bind"}:
            if not isinstance(value["bind"], str):
                raise ValueError("recipe binding reference is invalid")
            return
        raise ValueError("recipe value is unsupported")
    if isinstance(value, list):
        if len(value) != 2:
            raise ValueError("recipe link is invalid")
        node_id, index = value
        if not isinstance(node_id, str) or node_id not in graph:
            raise ValueError("recipe link target is missing")
        if type(index) is not int or index < 0:
            raise ValueError("recipe link index is invalid")
        return
    if isinstance(value, bool) or isinstance(value, (int, float, str)) or value is None:
        return
    raise ValueError("recipe value is unsupported")


def _require_slot(graph: dict[str, dict[str, object]], node_id: str, input_name: str) -> None:
    node = graph.get(node_id)
    if node is None:
        raise ValueError("recipe binding node is missing")
    inputs = node.get("inputs")
    if not isinstance(inputs, dict) or input_name not in inputs:
        raise ValueError("recipe binding slot is missing")


def parse_render_recipe(data: bytes, *, expected_id: str) -> RenderRecipeV1:
    """Parse one bounded API-format recipe, rejecting editor-format graphs."""

    if not data or len(data) > MAX_RECIPE_BYTES:
        raise ValueError("recipe size is invalid")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("recipe is not UTF-8") from None
    try:
        payload = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (json.JSONDecodeError, ValueError):
        raise ValueError("recipe is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError("recipe root is invalid")
    if "nodes" in payload or "links" in payload:
        raise ValueError("recipe must use the API format")
    try:
        recipe = RenderRecipeV1.model_validate(payload)
    except Exception:
        raise ValueError("recipe is invalid") from None
    if recipe.id != expected_id:
        raise ValueError("recipe id does not match its logical name")
    return recipe


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def canonical_recipe(recipe: RenderRecipeV1) -> bytes:
    text = json.dumps(
        recipe.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def recipe_digest(recipe: RenderRecipeV1) -> str:
    return hashlib.sha256(canonical_recipe(recipe)).hexdigest()


def materialize_graph(
    recipe: RenderRecipeV1,
    *,
    checkpoint: str,
    positive: str,
    negative: str,
    seed: int,
    width: int,
    height: int,
    output_prefix: str,
    reference_names: dict[str, str],
    denoise: float | None = None,
) -> dict[str, dict[str, object]]:
    """Return a fresh API graph with only declared slots bound."""

    graph = copy.deepcopy(recipe.graph)
    values: dict[str, object] = {
        "checkpoint": checkpoint,
        "positive": positive,
        "negative": negative,
        "seed": seed,
        "width": width,
        "height": height,
        "filename_prefix": output_prefix,
    }
    if "denoise" in recipe.bindings:
        if denoise is None:
            raise ValueError("recipe denoise is not bound")
        values["denoise"] = denoise
    for name, binding in recipe.bindings.items():
        _set_slot(graph, binding.node_id, binding.input_name, values[name])
    for reference in recipe.references:
        if reference.role is not None:
            key = f"role:{reference.role}"
            if key not in reference_names:
                raise ValueError("recipe reference is not bound")
            name = reference_names[key]
        else:
            assert reference.asset_id is not None
            exact = f"{reference.asset_id}@{reference.asset_version}"
            loose = reference.asset_id
            if reference.asset_version is not None and exact in reference_names:
                name = reference_names[exact]
            elif reference.asset_version is None and loose in reference_names:
                name = reference_names[loose]
            else:
                raise ValueError("recipe reference is not bound")
        _set_slot(graph, reference.node_id, reference.input_name, name)
    return graph


def _set_slot(
    graph: dict[str, dict[str, object]],
    node_id: str,
    input_name: str,
    value: object,
) -> None:
    node = graph[node_id]
    inputs = node["inputs"]
    assert isinstance(inputs, dict)
    inputs[input_name] = value


__all__ = [
    "BASELINE_RECIPE_ID",
    "BUNDLED_RECIPE_IDS",
    "MANGA_COMPOSITION_RECIPE_ID",
    "MANGA_STORYBOARD_RECIPE_ID",
    "MANGA_STORYBOARD_V2_RECIPE_ID",
    "MAX_RECIPE_BYTES",
    "NodeBindingV1",
    "OPTIONAL_BINDING_KEYS",
    "REQUIRED_BINDINGS",
    "ReferenceBindingV1",
    "RenderRecipeV1",
    "canonical_recipe",
    "materialize_graph",
    "parse_render_recipe",
    "recipe_digest",
]
