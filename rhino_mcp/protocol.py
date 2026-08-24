"""
rhino_mcp.protocol
~~~~~~~~~~~~~~~~~~

Defines the wire protocol for communication between the MCP server and
the Rhino listener.  Every command is a single JSON object terminated by
a newline.  Every response is likewise a single JSON object + newline.

Command format:
    {
        "id": "<uuid>",
        "action": "create_point",
        "params": { ... }
    }

Response format -- success:
    {
        "id": "<uuid>",
        "ok": true,
        "result": { ... }
    }

Response format -- error:
    {
        "id": "<uuid>",
        "ok": false,
        "error": "Human-readable message"
    }
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Command:
    """A command to be sent to the Rhino listener."""

    action: str
    params: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def serialize(self) -> bytes:
        payload = {"id": self.id, "action": self.action, "params": self.params}
        return (json.dumps(payload) + "\n").encode("utf-8")


@dataclass(frozen=True)
class Response:
    """A parsed response from the Rhino listener."""

    id: str
    ok: bool
    result: Any = None
    error: str | None = None

    @classmethod
    def from_bytes(cls, data: bytes) -> "Response":
        obj = json.loads(data.decode("utf-8").strip())
        return cls(
            id=obj["id"],
            ok=obj.get("ok", False),
            result=obj.get("result"),
            error=obj.get("error"),
        )


# ---------------------------------------------------------------------------
# Action name constants -- single source of truth
# ---------------------------------------------------------------------------

class Actions:
    """All supported Rhino listener action names."""

    # ── Scene / Document ──────────────────────────────────────────────
    SCENE_INFO = "scene_info"
    GET_OBJECT = "get_object"
    GET_OBJECTS = "get_objects"
    SELECT_OBJECTS = "select_objects"

    # ── Geometry Creation ─────────────────────────────────────────────
    CREATE_POINT = "create_point"
    CREATE_POINTS = "create_points"
    CREATE_LINE = "create_line"
    CREATE_POLYLINE = "create_polyline"
    CREATE_CURVE = "create_curve"
    CREATE_CIRCLE = "create_circle"
    CREATE_ARC = "create_arc"
    CREATE_ELLIPSE = "create_ellipse"
    CREATE_RECTANGLE = "create_rectangle"
    CREATE_SPHERE = "create_sphere"
    CREATE_BOX = "create_box"
    CREATE_CYLINDER = "create_cylinder"
    CREATE_CONE = "create_cone"
    CREATE_TORUS = "create_torus"
    CREATE_SURFACE_FROM_POINTS = "create_surface_from_points"
    CREATE_EXTRUSION = "create_extrusion"
    CREATE_PIPE = "create_pipe"
    CREATE_MESH = "create_mesh"
    CREATE_TEXT = "create_text"
    CREATE_TEXT_OBJECT = "create_text_object"

    # ── Advanced Geometry Creation ────────────────────────────────────
    CREATE_LOFT = "create_loft"
    CREATE_SWEEP1 = "create_sweep1"
    CREATE_SWEEP2 = "create_sweep2"
    CREATE_REVOLVE = "create_revolve"
    CREATE_PLANAR_SURFACE = "create_planar_surface"
    CREATE_PATCH = "create_patch"

    # ── Transforms ────────────────────────────────────────────────────
    MOVE = "move"
    ROTATE = "rotate"
    SCALE = "scale"
    SCALE_NON_UNIFORM = "scale_non_uniform"
    MIRROR = "mirror"
    COPY = "copy"
    ORIENT = "orient"
    ARRAY_LINEAR = "array_linear"
    ARRAY_POLAR = "array_polar"

    # ── Booleans ──────────────────────────────────────────────────────
    BOOLEAN_UNION = "boolean_union"
    BOOLEAN_DIFFERENCE = "boolean_difference"
    BOOLEAN_INTERSECTION = "boolean_intersection"

    # ── Modification ──────────────────────────────────────────────────
    DELETE = "delete"
    SET_COLOR = "set_color"
    SET_MATERIAL = "set_material"
    SET_NAME = "set_name"
    SET_LAYER = "set_layer"
    GROUP = "group"
    UNGROUP = "ungroup"
    JOIN = "join"
    EXPLODE = "explode"
    TRIM = "trim"
    SPLIT = "split"
    OFFSET_CURVE = "offset_curve"
    OFFSET_SURFACE = "offset_surface"
    FILLET_EDGE = "fillet_edge"
    CHAMFER_EDGE = "chamfer_edge"
    FILLET_CURVES = "fillet_curves"
    CAP_PLANAR_HOLES = "cap_planar_holes"
    EXTEND_CURVE = "extend_curve"
    REBUILD_CURVE = "rebuild_curve"
    PROJECT_TO_SURFACE = "project_to_surface"
    DUPLICATE_EDGE = "duplicate_edge"
    DUPLICATE_BORDER = "duplicate_border"

    # ── Blocks / Instances ────────────────────────────────────────────
    CREATE_BLOCK = "create_block"
    INSERT_BLOCK = "insert_block"
    LIST_BLOCKS = "list_blocks"
    EXPLODE_BLOCK = "explode_block"

    # ── User Text / Attributes ────────────────────────────────────────
    SET_USER_TEXT = "set_user_text"
    GET_USER_TEXT = "get_user_text"

    # ── Layers ────────────────────────────────────────────────────────
    LIST_LAYERS = "list_layers"
    CREATE_LAYER = "create_layer"
    DELETE_LAYER = "delete_layer"
    SET_LAYER_COLOR = "set_layer_color"
    SET_LAYER_VISIBILITY = "set_layer_visibility"
    SET_CURRENT_LAYER = "set_current_layer"

    # ── Materials ─────────────────────────────────────────────────────
    LIST_MATERIALS = "list_materials"
    CREATE_MATERIAL = "create_material"
    ASSIGN_MATERIAL = "assign_material"

    # ── Analysis ──────────────────────────────────────────────────────
    GET_BOUNDING_BOX = "get_bounding_box"
    GET_AREA = "get_area"
    GET_VOLUME = "get_volume"
    GET_LENGTH = "get_length"
    CLOSEST_POINT = "closest_point"
    DISTANCE = "distance"
    INTERSECT = "intersect"
    GET_CURVATURE = "get_curvature"
    IS_POINT_ON_SURFACE = "is_point_on_surface"
    IS_POINT_IN_SOLID = "is_point_in_solid"

    # ── Diagnostics / Checks ──────────────────────────────────────────
    CHECK_OBJECTS = "check_objects"
    GET_NAKED_EDGES = "get_naked_edges"
    CHECK_MESH = "check_mesh"
    REPAIR_MESH = "repair_mesh"

    # ── View ──────────────────────────────────────────────────────────
    ZOOM_EXTENTS = "zoom_extents"
    SET_VIEW = "set_view"
    CAPTURE_VIEW = "capture_view"
    LIST_VIEWS = "list_views"
    SET_DISPLAY_MODE = "set_display_mode"

    # ── Import / Export ───────────────────────────────────────────────
    EXPORT = "export"
    IMPORT_FILE = "import_file"

    # ── Grasshopper ───────────────────────────────────────────────────
    GH_RUN_SCRIPT = "gh_run_script"
    GH_SET_SLIDER = "gh_set_slider"
    GH_GET_OUTPUTS = "gh_get_outputs"

    # ── Code Execution ────────────────────────────────────────────────
    RUN_PYTHON = "run_python"
    RUN_RHINOCOMMAND = "run_rhinocommand"

    # ── Undo / Redo ───────────────────────────────────────────────────
    UNDO = "undo"
    REDO = "redo"
