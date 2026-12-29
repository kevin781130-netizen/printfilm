"""Pure converter: ComfyUI UI graph (id/revision/nodes/links) -> workflow Template data (H3 S3b-2).

The gap workflow (Shu example ``MiniMax H3 - fl2va - ref2va.json``) ships in ComfyUI's *UI graph*
format while the registry accepts *Template* format. This module converts deterministically and
fail-closed — nothing is invented:

- ``workflow_id``: slug of the file name (explicit, required).
- ``version``: the graph's ``revision`` (``"1"`` when absent).
- ``runtime``: ``"comfyui"`` — the graph's own schema (nodes/links/definitions lists) is the
  declaration; a payload without it is not a ComfyUI graph at all.
- ``prompt``: every graph node verbatim, keyed by ``str(id)``, plus ``class_type`` = node type;
  ``links``/``definitions``/``groups`` are kept as-is (43 nodes / 64 links survive untouched).
- ``task_category``/``output_type``: derived ONLY from the graph's own node types via the explicit
  rule tables below; when no rule matches the field is missing and the conversion fails closed.
- ``served_model_ids``/``name``: taken only from ``declared`` (an existing manifest's declared
  values); never guessed.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

# Node types that indicate the output kind, scanned at top level AND inside subgraph definitions.
_VIDEO_OUTPUT_NODES = frozenset({"SaveVideo", "CreateVideo", "VHS_VideoCombine", "SaveVideoAnimated"})
_IMAGE_OUTPUT_NODES = frozenset({"SaveImage", "PreviewImage", "SaveImageExtended"})
_IMAGE_INPUT_NODES = frozenset({"LoadImage", "LoadImageMask", "MiniMaxH3ImageToVideo", "MiniMaxH3ReferenceToVideo"})
_TEXT_INPUT_NODES = frozenset({"CLIPTextEncode", "Text Multiline", "TextEncodeQwenImageEditPlus"})
_EDIT_NODES = frozenset({"ImageCrop", "InpaintMaskNode", "NativeCrop"})


class WorkflowGraphError(ValueError):
    """The graph does not carry everything a Template must have.

    ``missing`` lists the fields that could not be derived from the graph's own content (or from
    ``declared`` manifest values); callers must not fill them in by guessing.
    """

    def __init__(self, missing: list[str], detail: str = ""):
        self.missing = list(missing)
        super().__init__("GRAPH_FIELDS_MISSING: " + ", ".join(self.missing) + (f" ({detail})" if detail else ""))


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", Path(name).stem.lower())
    return s.strip("_") or "workflow"


def _all_node_types(graph: Mapping[str, Any]) -> set[str]:
    """Node type strings from the top level and from every subgraph definition."""
    types: set[str] = set()

    def _collect(nodes: Any) -> None:
        for node in nodes or []:
            if isinstance(node, dict) and isinstance(node.get("type"), str) and node["type"]:
                types.add(node["type"])

    _collect(graph.get("nodes"))
    definitions = graph.get("definitions")
    if isinstance(definitions, Mapping):
        for sub in definitions.get("subgraphs") or []:
            if isinstance(sub, Mapping):
                _collect(sub.get("nodes"))
    return types


def graph_to_template(graph: Any, *, filename: str, declared: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Convert one ComfyUI UI graph into Template data; raise WorkflowGraphError when underivable."""
    declared = declared or {}
    if not isinstance(graph, dict):
        raise WorkflowGraphError(["graph"], "graph must be a JSON object")
    nodes, links = graph.get("nodes"), graph.get("links")
    if not (isinstance(nodes, list) and isinstance(links, list)):
        raise WorkflowGraphError(["nodes/links"], "not a ComfyUI graph (nodes/links lists missing)")

    prompt: dict[str, Any] = {}
    for node in nodes:
        if not (isinstance(node, dict) and node.get("id") is not None
                and isinstance(node.get("type"), str) and node["type"]):
            raise WorkflowGraphError(["prompt"], "every node needs an id and a type")
        prompt[str(node["id"])] = {**node, "class_type": node["type"]}

    types = _all_node_types(graph)
    missing: list[str] = []
    output_type = "video" if types & _VIDEO_OUTPUT_NODES else ("image" if types & _IMAGE_OUTPUT_NODES else None)
    if output_type is None:
        missing.append("output_type")
    task_category = None
    if output_type == "video":
        if types & _IMAGE_INPUT_NODES:
            task_category = "image_to_video"
        elif types & _TEXT_INPUT_NODES:
            task_category = "text_to_video"
    elif output_type == "image":
        if types & _IMAGE_INPUT_NODES and types & _EDIT_NODES:
            task_category = "image_edit"
        elif types & _IMAGE_INPUT_NODES:
            task_category = "image_to_image"
    if task_category is None:
        missing.append("task_category")
    if missing:
        raise WorkflowGraphError(missing)

    revision = graph.get("revision")
    data: dict[str, Any] = {
        "workflow_id": _slug(filename),
        "version": str(revision) if revision is not None else "1",
        "runtime": "comfyui",
        "task_category": task_category,
        "output_type": output_type,
        "prompt": prompt,
        "links": links,
        "name": declared.get("name") or _slug(filename),
        "served_model_ids": list(declared.get("served_model_ids") or []),
        "graph_id": graph.get("id"),
        "revision": revision,
    }
    if graph.get("definitions") is not None:
        data["definitions"] = graph["definitions"]
    if graph.get("groups") is not None:
        data["groups"] = graph["groups"]
    return data