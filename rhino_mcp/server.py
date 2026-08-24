"""
rhino_mcp.server
~~~~~~~~~~~~~~~~

Professional-grade MCP server for Rhino 3D.

Exposes 90+ tools for controlling Rhino through AI agents (Claude, Cursor, etc.),
covering geometry creation, advanced surface modeling (loft, sweep, revolve),
transformations, booleans, layers, materials, analysis, diagnostics,
Grasshopper integration, block/instance management, and more.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP, Context
from pydantic import BaseModel, ConfigDict, Field

from .connection import RhinoConnection, RhinoConnectionError
from .protocol import Actions

# ---------------------------------------------------------------------------
# Logging (to stderr -- stdout is reserved for MCP stdio transport)
# ---------------------------------------------------------------------------

logger = logging.getLogger("rhino_mcp")
_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s -- %(message)s"))
logger.addHandler(_handler)
logger.setLevel(logging.INFO)

# ---------------------------------------------------------------------------
# Configuration from environment
# ---------------------------------------------------------------------------

RHINO_HOST = os.environ.get("RHINO_MCP_HOST", "127.0.0.1")
RHINO_PORT = int(os.environ.get("RHINO_MCP_PORT", "9876"))
RHINO_TIMEOUT = float(os.environ.get("RHINO_MCP_TIMEOUT", "30"))


# ---------------------------------------------------------------------------
# Lifespan -- manage the Rhino TCP connection
# ---------------------------------------------------------------------------

@asynccontextmanager
async def rhino_lifespan(app):
    conn = RhinoConnection(host=RHINO_HOST, port=RHINO_PORT, timeout=RHINO_TIMEOUT)
    try:
        await conn.connect()
        logger.info("Rhino MCP server started -- connected to Rhino on %s:%s", RHINO_HOST, RHINO_PORT)
    except RhinoConnectionError:
        logger.warning(
            "Could not connect to Rhino on startup. "
            "Tools will attempt to reconnect when called."
        )
    yield {"rhino": conn}
    await conn.close()


mcp = FastMCP(
    "rhino_mcp",
    lifespan=rhino_lifespan,
)

# ---------------------------------------------------------------------------
# Helper: get connection from context
# ---------------------------------------------------------------------------

async def _conn(ctx: Context) -> RhinoConnection:
    return ctx.request_context.lifespan_context["rhino"]


async def _exec(ctx: Context, action: str, params: dict[str, Any] | None = None) -> Any:
    """Execute a command on Rhino and return the result."""
    conn = await _conn(ctx)
    return await conn.execute(action, params)


def _format_result(result: Any) -> str:
    """Return a human-friendly JSON string."""
    if isinstance(result, str):
        return result
    return json.dumps(result, indent=2, default=str)


def _error_response(exc: Exception) -> str:
    """Format an error as a user-facing string."""
    if isinstance(exc, RhinoConnectionError):
        return (
            f"Connection error: {exc}\n\n"
            "Make sure the Rhino listener script is running inside Rhino:\n"
            "  Rhino > Tools > PythonScript > Run > select rhino/listener.py"
        )
    if isinstance(exc, RuntimeError):
        return f"Rhino error: {exc}"
    return f"Unexpected error: {type(exc).__name__}: {exc}"


# =========================================================================
#  PYDANTIC INPUT MODELS
# =========================================================================

_MODEL_CONFIG = ConfigDict(str_strip_whitespace=True, validate_assignment=True, extra="forbid")


# --- Common field types ---

class Point3d(BaseModel):
    model_config = _MODEL_CONFIG
    x: float = Field(0.0, description="X coordinate")
    y: float = Field(0.0, description="Y coordinate")
    z: float = Field(0.0, description="Z coordinate")

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.z]


class Vector3d(BaseModel):
    model_config = _MODEL_CONFIG
    x: float = Field(0.0, description="X component")
    y: float = Field(0.0, description="Y component")
    z: float = Field(0.0, description="Z component")

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.z]


class Color(BaseModel):
    model_config = _MODEL_CONFIG
    r: int = Field(..., ge=0, le=255, description="Red (0-255)")
    g: int = Field(..., ge=0, le=255, description="Green (0-255)")
    b: int = Field(..., ge=0, le=255, description="Blue (0-255)")
    a: int = Field(255, ge=0, le=255, description="Alpha (0-255, default 255 = opaque)")

    def to_list(self) -> list[int]:
        return [self.r, self.g, self.b, self.a]


# --- Scene ---

class GetObjectsInput(BaseModel):
    model_config = _MODEL_CONFIG
    object_type: Optional[str] = Field(None, description="Filter by type: point, curve, surface, brep, mesh, extrusion, text, etc.")
    layer: Optional[str] = Field(None, description="Filter by layer name")
    name: Optional[str] = Field(None, description="Filter by object name (substring match)")
    limit: int = Field(50, ge=1, le=500, description="Max objects to return")


class GetObjectInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID (unique identifier in Rhino)")


class SelectObjectsInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="List of GUIDs to select", min_length=1)


# --- Geometry Creation ---

class CreatePointInput(BaseModel):
    model_config = _MODEL_CONFIG
    point: Point3d = Field(default_factory=Point3d, description="3D coordinates")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreatePointsInput(BaseModel):
    model_config = _MODEL_CONFIG
    points: list[Point3d] = Field(..., description="List of 3D points", min_length=1)
    layer: Optional[str] = Field(None, description="Target layer name")


class CreateLineInput(BaseModel):
    model_config = _MODEL_CONFIG
    start: Point3d = Field(..., description="Start point")
    end: Point3d = Field(..., description="End point")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreatePolylineInput(BaseModel):
    model_config = _MODEL_CONFIG
    points: list[Point3d] = Field(..., description="Ordered list of vertices", min_length=2)
    closed: bool = Field(False, description="Close the polyline into a polygon")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateCurveInput(BaseModel):
    model_config = _MODEL_CONFIG
    points: list[Point3d] = Field(..., description="Control points for interpolated curve", min_length=2)
    degree: int = Field(3, ge=1, le=11, description="Curve degree (1=linear, 3=cubic)")
    closed: bool = Field(False, description="Close the curve")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateCircleInput(BaseModel):
    model_config = _MODEL_CONFIG
    center: Point3d = Field(default_factory=Point3d, description="Center point")
    radius: float = Field(..., gt=0, description="Circle radius")
    normal: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Plane normal (default Z-up)")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateArcInput(BaseModel):
    model_config = _MODEL_CONFIG
    center: Point3d = Field(default_factory=Point3d, description="Center point")
    radius: float = Field(..., gt=0, description="Arc radius")
    start_angle: float = Field(0.0, description="Start angle in degrees")
    end_angle: float = Field(90.0, description="End angle in degrees")
    normal: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Plane normal")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateEllipseInput(BaseModel):
    model_config = _MODEL_CONFIG
    center: Point3d = Field(default_factory=Point3d, description="Center point")
    radius_x: float = Field(..., gt=0, description="Radius along X axis")
    radius_y: float = Field(..., gt=0, description="Radius along Y axis")
    normal: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Plane normal")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateRectangleInput(BaseModel):
    model_config = _MODEL_CONFIG
    origin: Point3d = Field(default_factory=Point3d, description="Corner origin point")
    width: float = Field(..., gt=0, description="Width (X direction)")
    height: float = Field(..., gt=0, description="Height (Y direction)")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateSphereInput(BaseModel):
    model_config = _MODEL_CONFIG
    center: Point3d = Field(default_factory=Point3d, description="Center point")
    radius: float = Field(..., gt=0, description="Sphere radius")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateBoxInput(BaseModel):
    model_config = _MODEL_CONFIG
    origin: Point3d = Field(default_factory=Point3d, description="Base corner point")
    width: float = Field(..., gt=0, description="Width (X)")
    depth: float = Field(..., gt=0, description="Depth (Y)")
    height: float = Field(..., gt=0, description="Height (Z)")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateCylinderInput(BaseModel):
    model_config = _MODEL_CONFIG
    base_center: Point3d = Field(default_factory=Point3d, description="Base center point")
    radius: float = Field(..., gt=0, description="Cylinder radius")
    height: float = Field(..., gt=0, description="Cylinder height")
    cap: bool = Field(True, description="Cap the ends")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateConeInput(BaseModel):
    model_config = _MODEL_CONFIG
    base_center: Point3d = Field(default_factory=Point3d, description="Base center point")
    radius: float = Field(..., gt=0, description="Base radius")
    height: float = Field(..., gt=0, description="Cone height")
    cap: bool = Field(True, description="Cap the base")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateTorusInput(BaseModel):
    model_config = _MODEL_CONFIG
    center: Point3d = Field(default_factory=Point3d, description="Center point")
    major_radius: float = Field(..., gt=0, description="Major (ring) radius")
    minor_radius: float = Field(..., gt=0, description="Minor (tube) radius")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateExtrusionInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the curve to extrude")
    direction: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Extrusion direction")
    distance: float = Field(..., description="Extrusion distance")
    cap: bool = Field(True, description="Cap the ends if the curve is closed")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreatePipeInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the rail curve")
    radius: float = Field(..., gt=0, description="Pipe radius")
    cap: bool = Field(True, description="Cap the ends")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateSurfaceFromPointsInput(BaseModel):
    model_config = _MODEL_CONFIG
    points: list[Point3d] = Field(..., description="Grid of control points (row-major)", min_length=4)
    u_count: int = Field(..., ge=2, description="Number of points in U direction")
    v_count: int = Field(..., ge=2, description="Number of points in V direction")
    u_degree: int = Field(3, ge=1, le=11, description="Degree in U direction")
    v_degree: int = Field(3, ge=1, le=11, description="Degree in V direction")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateMeshInput(BaseModel):
    model_config = _MODEL_CONFIG
    vertices: list[Point3d] = Field(..., description="Mesh vertex positions", min_length=3)
    faces: list[list[int]] = Field(..., description="Face index lists (triangles=[i,j,k], quads=[i,j,k,l])", min_length=1)
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateTextInput(BaseModel):
    model_config = _MODEL_CONFIG
    text: str = Field(..., description="Text content", min_length=1)
    point: Point3d = Field(default_factory=Point3d, description="Insertion point")
    height: float = Field(1.0, gt=0, description="Text height")
    font: str = Field("Arial", description="Font name")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


# --- Advanced Geometry Creation ---

class CreateLoftInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guids: list[str] = Field(..., description="GUIDs of cross-section curves (ordered)", min_length=2)
    loft_type: str = Field("Normal", description="Loft type: Normal, Loose, Tight, Straight, Uniform")
    closed: bool = Field(False, description="Close the loft (wrap around)")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateSweep1Input(BaseModel):
    model_config = _MODEL_CONFIG
    rail_guid: str = Field(..., description="GUID of the rail curve")
    section_guids: list[str] = Field(..., description="GUIDs of the cross-section curves", min_length=1)
    closed: bool = Field(False, description="Close the sweep")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateSweep2Input(BaseModel):
    model_config = _MODEL_CONFIG
    rail1_guid: str = Field(..., description="GUID of the first rail curve")
    rail2_guid: str = Field(..., description="GUID of the second rail curve")
    section_guids: list[str] = Field(..., description="GUIDs of the cross-section curves", min_length=1)
    closed: bool = Field(False, description="Close the sweep")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreateRevolveInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the profile curve to revolve")
    axis_start: Point3d = Field(default_factory=Point3d, description="Start point of revolve axis")
    axis_end: Point3d = Field(default_factory=lambda: Point3d(x=0, y=0, z=1), description="End point of revolve axis")
    start_angle: float = Field(0.0, description="Start angle in degrees")
    end_angle: float = Field(360.0, description="End angle in degrees (360 = full revolution)")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreatePlanarSurfaceInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guids: list[str] = Field(..., description="GUIDs of closed planar curves", min_length=1)
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


class CreatePatchInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guids: Optional[list[str]] = Field(None, description="GUIDs of boundary curves")
    points: Optional[list[Point3d]] = Field(None, description="Interior points for the patch")
    u_spans: int = Field(10, ge=1, description="U surface spans")
    v_spans: int = Field(10, ge=1, description="V surface spans")
    layer: Optional[str] = Field(None, description="Target layer name")
    name: Optional[str] = Field(None, description="Object name")


# --- Transforms ---

class MoveInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to move", min_length=1)
    translation: Vector3d = Field(..., description="Translation vector")


class RotateInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to rotate", min_length=1)
    angle_degrees: float = Field(..., description="Rotation angle in degrees")
    axis: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Rotation axis")
    center: Point3d = Field(default_factory=Point3d, description="Center of rotation")


class ScaleInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to scale", min_length=1)
    factor: float = Field(..., gt=0, description="Uniform scale factor")
    center: Point3d = Field(default_factory=Point3d, description="Center of scaling")


class ScaleNonUniformInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to scale", min_length=1)
    factor_x: float = Field(1.0, gt=0, description="Scale factor in X")
    factor_y: float = Field(1.0, gt=0, description="Scale factor in Y")
    factor_z: float = Field(1.0, gt=0, description="Scale factor in Z")
    center: Point3d = Field(default_factory=Point3d, description="Center of scaling")


class MirrorInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to mirror", min_length=1)
    plane_origin: Point3d = Field(default_factory=Point3d, description="Mirror plane origin")
    plane_normal: Vector3d = Field(default_factory=lambda: Vector3d(x=1, y=0, z=0), description="Mirror plane normal")


class CopyInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to copy", min_length=1)
    translation: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=0), description="Translation for copies")


class ArrayLinearInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to array", min_length=1)
    direction: Vector3d = Field(..., description="Direction of the array")
    count: int = Field(..., ge=2, description="Total number of items (including original)")
    spacing: float = Field(1.0, description="Distance between items along the direction")


class ArrayPolarInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to array", min_length=1)
    center: Point3d = Field(default_factory=Point3d, description="Center of rotation")
    axis: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Rotation axis")
    count: int = Field(..., ge=2, description="Total items (including original)")
    total_angle: float = Field(360.0, description="Total angle span in degrees")


# --- Booleans ---

class BooleanInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid_a: str = Field(..., description="GUID of the first solid")
    guid_b: str = Field(..., description="GUID of the second solid")
    delete_input: bool = Field(True, description="Delete original objects after operation")


# --- Modification ---

class DeleteInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to delete", min_length=1)


class SetColorInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects", min_length=1)
    color: Color = Field(..., description="RGBA color")


class SetMaterialInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects", min_length=1)
    material_name: str = Field(..., description="Material name to assign")


class SetNameInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID")
    name: str = Field(..., description="New object name")


class SetLayerInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects", min_length=1)
    layer: str = Field(..., description="Target layer name")


class GroupInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to group", min_length=2)
    group_name: Optional[str] = Field(None, description="Optional group name")


class UngroupInput(BaseModel):
    model_config = _MODEL_CONFIG
    group_name: str = Field(..., description="Name of the group to ungroup")


class JoinInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of curves/surfaces to join", min_length=2)


class ExplodeInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects to explode", min_length=1)


class TrimInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the curve to trim")
    cutter_guid: str = Field(..., description="GUID of the cutting object (curve, surface, or brep)")
    side: int = Field(0, ge=0, description="Which side to discard (0 = first segment)")


class SplitInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the curve to split")
    cutter_guid: str = Field(..., description="GUID of the cutting object")


class OffsetCurveInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the curve to offset")
    distance: float = Field(..., description="Offset distance (positive=right, negative=left)")
    plane_normal: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=1), description="Offset plane normal")


class OffsetSurfaceInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the brep/surface to offset")
    distance: float = Field(..., description="Offset distance")
    solid: bool = Field(False, description="Create a solid between original and offset")


class FilletEdgeInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the brep/solid")
    edge_indices: list[int] = Field(..., description="Edge indices to fillet (use get_object to find indices)", min_length=1)
    radius: float = Field(..., gt=0, description="Fillet radius")


class ChamferEdgeInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the brep/solid")
    edge_indices: list[int] = Field(..., description="Edge indices to chamfer", min_length=1)
    distance: float = Field(..., gt=0, description="Chamfer distance")


class FilletCurvesInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve1_guid: str = Field(..., description="GUID of the first curve")
    curve2_guid: str = Field(..., description="GUID of the second curve")
    radius: float = Field(..., gt=0, description="Fillet radius")
    join: bool = Field(False, description="Join result into a single curve")


class CapPlanarHolesInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the open brep to cap")


class ExtendCurveInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the curve to extend")
    length: float = Field(1.0, gt=0, description="Extension length")
    side: str = Field("both", description="Side to extend: 'start', 'end', or 'both'")
    style: str = Field("Line", description="Extension style: 'Line', 'Arc', or 'Smooth'")


class RebuildCurveInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guid: str = Field(..., description="GUID of the curve to rebuild")
    point_count: int = Field(10, ge=2, description="Number of control points in rebuilt curve")
    degree: int = Field(3, ge=1, le=11, description="Degree of rebuilt curve")


class ProjectToSurfaceInput(BaseModel):
    model_config = _MODEL_CONFIG
    curve_guids: list[str] = Field(..., description="GUIDs of curves to project", min_length=1)
    target_guid: str = Field(..., description="GUID of the target surface/brep")
    direction: Vector3d = Field(default_factory=lambda: Vector3d(x=0, y=0, z=-1), description="Projection direction")


class DuplicateEdgeInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the brep whose edges to duplicate")
    edge_indices: Optional[list[int]] = Field(None, description="Specific edge indices (None = all edges)")


class DuplicateBorderInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the surface/brep/mesh")


# --- Blocks / Instances ---

class CreateBlockInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Block definition name")
    guids: list[str] = Field(..., description="GUIDs of objects to include", min_length=1)
    base_point: Point3d = Field(default_factory=Point3d, description="Block insertion base point")
    delete_originals: bool = Field(True, description="Delete original objects after block creation")


class InsertBlockInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Block definition name to insert")
    insertion_point: Point3d = Field(default_factory=Point3d, description="Insertion point")
    scale: float = Field(1.0, gt=0, description="Scale factor")
    rotation: float = Field(0.0, description="Rotation angle in degrees")
    layer: Optional[str] = Field(None, description="Target layer name")


class ExplodeBlockInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="GUID of the block instance to explode")


# --- User Text ---

class SetUserTextInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects", min_length=1)
    key: str = Field(..., description="User text key")
    value: str = Field(..., description="User text value")


class GetUserTextInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID")
    key: Optional[str] = Field(None, description="Specific key to retrieve (None = all keys)")


# --- Layers ---

class CreateLayerInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Layer name (use :: for nested, e.g. 'Walls::Interior')")
    color: Optional[Color] = Field(None, description="Layer color")
    parent: Optional[str] = Field(None, description="Parent layer name")


class DeleteLayerInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Layer name to delete")


class SetLayerColorInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Layer name")
    color: Color = Field(..., description="New layer color")


class SetLayerVisibilityInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Layer name")
    visible: bool = Field(..., description="Visibility state")


class SetCurrentLayerInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Layer name to make current")


# --- Materials ---

class CreateMaterialInput(BaseModel):
    model_config = _MODEL_CONFIG
    name: str = Field(..., description="Material name")
    diffuse_color: Optional[Color] = Field(None, description="Diffuse color")
    transparency: float = Field(0.0, ge=0, le=1, description="Transparency (0=opaque, 1=fully transparent)")
    reflectivity: float = Field(0.0, ge=0, le=1, description="Reflectivity (0=matte, 1=mirror)")
    ior: float = Field(1.0, ge=1, le=3, description="Index of refraction (glass~1.52)")


class AssignMaterialInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: list[str] = Field(..., description="GUIDs of objects", min_length=1)
    material_name: str = Field(..., description="Material name to assign")


# --- Analysis ---

class GuidInput(BaseModel):
    """Single-GUID input for analysis commands."""
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID")


class DistanceInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid_a: str = Field(..., description="First object GUID")
    guid_b: str = Field(..., description="Second object GUID")


class ClosestPointInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID to query")
    point: Point3d = Field(..., description="Test point")


class IntersectInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid_a: str = Field(..., description="First object GUID")
    guid_b: str = Field(..., description="Second object GUID")


class CurvatureInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Object GUID (curve or surface)")
    parameter: Optional[float] = Field(None, description="Parameter on curve (None = midpoint)")
    u: Optional[float] = Field(None, description="U parameter on surface")
    v: Optional[float] = Field(None, description="V parameter on surface")


class PointOnSurfaceInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Surface/brep GUID")
    point: Point3d = Field(..., description="Test point")
    tolerance: Optional[float] = Field(None, description="Distance tolerance")


class PointInSolidInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Closed solid GUID")
    point: Point3d = Field(..., description="Test point")


# --- Diagnostics ---

class CheckObjectsInput(BaseModel):
    model_config = _MODEL_CONFIG
    guids: Optional[list[str]] = Field(None, description="GUIDs to check (None = check all objects)")


class RepairMeshInput(BaseModel):
    model_config = _MODEL_CONFIG
    guid: str = Field(..., description="Mesh GUID to repair")
    fill_holes: bool = Field(False, description="Attempt to fill mesh holes")


# --- View ---

class SetViewInput(BaseModel):
    model_config = _MODEL_CONFIG
    view_name: str = Field(
        ..., description="Named view: 'Top', 'Front', 'Right', 'Left', 'Back', 'Bottom', 'Perspective'"
    )


class CaptureViewInput(BaseModel):
    model_config = _MODEL_CONFIG
    width: int = Field(1920, ge=100, le=8192, description="Image width in pixels")
    height: int = Field(1080, ge=100, le=8192, description="Image height in pixels")
    filename: Optional[str] = Field(None, description="Output filename (default: capture.png)")
    include_base64: bool = Field(False, description="Include base64-encoded image data in response")


class SetDisplayModeInput(BaseModel):
    model_config = _MODEL_CONFIG
    mode: str = Field(..., description="Display mode: 'Wireframe', 'Shaded', 'Rendered', 'Ghosted', 'Artistic', 'Pen', 'Technical'")


# --- Import / Export ---

class ExportInput(BaseModel):
    model_config = _MODEL_CONFIG
    filepath: str = Field(..., description="Output file path (.3dm, .obj, .stl, .step, .iges, .fbx)")
    guids: Optional[list[str]] = Field(None, description="Specific GUIDs to export (None = entire scene)")


class ImportFileInput(BaseModel):
    model_config = _MODEL_CONFIG
    filepath: str = Field(..., description="File to import (.3dm, .obj, .stl, .step, .iges, .fbx, .dwg)")


# --- Grasshopper ---

class GHRunScriptInput(BaseModel):
    model_config = _MODEL_CONFIG
    code: str = Field(..., description="GHPython script code to execute in Grasshopper")
    inputs: Optional[dict[str, Any]] = Field(None, description="Input variable values for the script")


class GHSetSliderInput(BaseModel):
    model_config = _MODEL_CONFIG
    slider_name: str = Field(..., description="Grasshopper slider component name or nickname")
    value: float = Field(..., description="New slider value")


# --- Code Execution ---

class RunPythonInput(BaseModel):
    model_config = _MODEL_CONFIG
    code: str = Field(..., description="Python code to execute inside Rhino (has access to rhinoscriptsyntax, RhinoCommon, scriptcontext)")


class RunRhinoCommandInput(BaseModel):
    model_config = _MODEL_CONFIG
    command: str = Field(..., description="Rhino command string (e.g., '_Circle 0,0,0 5')")


# =========================================================================
#  SHARED CREATION HELPER
# =========================================================================

async def _create(ctx: Context, action: str, params: BaseModel) -> str:
    """Shared logic: serialize params and execute."""
    try:
        data = params.model_dump(exclude_none=True)
        # Convert nested Point3d/Vector3d/Color to lists for wire format
        for key, val in list(data.items()):
            if isinstance(val, dict) and set(val.keys()) <= {"x", "y", "z"}:
                data[key] = [val.get("x", 0), val.get("y", 0), val.get("z", 0)]
            elif isinstance(val, dict) and set(val.keys()) <= {"r", "g", "b", "a"}:
                data[key] = [val["r"], val["g"], val["b"], val.get("a", 255)]
            elif isinstance(val, list) and val and isinstance(val[0], dict):
                if set(val[0].keys()) <= {"x", "y", "z"}:
                    data[key] = [[p.get("x", 0), p.get("y", 0), p.get("z", 0)] for p in val]
        result = await _exec(ctx, action, data)
        return _format_result(result)
    except Exception as e:
        return _error_response(e)


async def _read(ctx: Context, action: str, params: dict[str, Any] | None = None) -> str:
    """Execute a read-only command."""
    try:
        result = await _exec(ctx, action, params)
        return _format_result(result)
    except Exception as e:
        return _error_response(e)


# =========================================================================
#  TOOLS
# =========================================================================

# Annotation shorthand for read-only tools
_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
# Annotation shorthand for creation tools
_CR = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
# Annotation shorthand for modification tools
_MOD = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
# Annotation shorthand for destructive tools
_DEL = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}


# ---------------------------------------------------------------------------
# Scene / Document
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_scene_info", annotations={"title": "Get Scene Info", **_RO})
async def rhino_scene_info(ctx: Context) -> str:
    """Get an overview of the current Rhino document: filename, unit system,
    tolerances, object count by type, layers, and active view."""
    return await _read(ctx, Actions.SCENE_INFO)


@mcp.tool(name="rhino_get_objects", annotations={"title": "List Objects", **_RO})
async def rhino_get_objects(params: GetObjectsInput, ctx: Context) -> str:
    """List objects in the scene with optional filters by type, layer, or name.
    Returns guid, name, type, layer, color, and bounding box for each."""
    return await _read(ctx, Actions.GET_OBJECTS, params.model_dump(exclude_none=True))


@mcp.tool(name="rhino_get_object", annotations={"title": "Get Object Details", **_RO})
async def rhino_get_object(params: GetObjectInput, ctx: Context) -> str:
    """Get detailed information about a specific object by GUID, including
    geometry type, dimensions, area, volume, edge info, material, and user data."""
    return await _read(ctx, Actions.GET_OBJECT, params.model_dump())


@mcp.tool(name="rhino_select_objects", annotations={"title": "Select Objects", **_MOD})
async def rhino_select_objects(params: SelectObjectsInput, ctx: Context) -> str:
    """Select objects in the Rhino viewport by their GUIDs."""
    return await _create(ctx, Actions.SELECT_OBJECTS, params)


# ---------------------------------------------------------------------------
# Geometry Creation
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_create_point", annotations={"title": "Create Point", **_CR})
async def rhino_create_point(params: CreatePointInput, ctx: Context) -> str:
    """Create a point object in Rhino."""
    return await _create(ctx, Actions.CREATE_POINT, params)


@mcp.tool(name="rhino_create_points", annotations={"title": "Create Multiple Points", **_CR})
async def rhino_create_points(params: CreatePointsInput, ctx: Context) -> str:
    """Create multiple point objects at once."""
    return await _create(ctx, Actions.CREATE_POINTS, params)


@mcp.tool(name="rhino_create_line", annotations={"title": "Create Line", **_CR})
async def rhino_create_line(params: CreateLineInput, ctx: Context) -> str:
    """Create a line from start to end point."""
    return await _create(ctx, Actions.CREATE_LINE, params)


@mcp.tool(name="rhino_create_polyline", annotations={"title": "Create Polyline", **_CR})
async def rhino_create_polyline(params: CreatePolylineInput, ctx: Context) -> str:
    """Create a polyline through ordered vertices. Optionally close it into a polygon."""
    return await _create(ctx, Actions.CREATE_POLYLINE, params)


@mcp.tool(name="rhino_create_curve", annotations={"title": "Create Curve", **_CR})
async def rhino_create_curve(params: CreateCurveInput, ctx: Context) -> str:
    """Create an interpolated NURBS curve through control points."""
    return await _create(ctx, Actions.CREATE_CURVE, params)


@mcp.tool(name="rhino_create_circle", annotations={"title": "Create Circle", **_CR})
async def rhino_create_circle(params: CreateCircleInput, ctx: Context) -> str:
    """Create a circle with given center, radius, and optional plane normal."""
    return await _create(ctx, Actions.CREATE_CIRCLE, params)


@mcp.tool(name="rhino_create_arc", annotations={"title": "Create Arc", **_CR})
async def rhino_create_arc(params: CreateArcInput, ctx: Context) -> str:
    """Create an arc from center, radius, and angle range."""
    return await _create(ctx, Actions.CREATE_ARC, params)


@mcp.tool(name="rhino_create_ellipse", annotations={"title": "Create Ellipse", **_CR})
async def rhino_create_ellipse(params: CreateEllipseInput, ctx: Context) -> str:
    """Create an ellipse with separate X and Y radii."""
    return await _create(ctx, Actions.CREATE_ELLIPSE, params)


@mcp.tool(name="rhino_create_rectangle", annotations={"title": "Create Rectangle", **_CR})
async def rhino_create_rectangle(params: CreateRectangleInput, ctx: Context) -> str:
    """Create a rectangle from origin, width, and height."""
    return await _create(ctx, Actions.CREATE_RECTANGLE, params)


@mcp.tool(name="rhino_create_sphere", annotations={"title": "Create Sphere", **_CR})
async def rhino_create_sphere(params: CreateSphereInput, ctx: Context) -> str:
    """Create a solid sphere with given center and radius."""
    return await _create(ctx, Actions.CREATE_SPHERE, params)


@mcp.tool(name="rhino_create_box", annotations={"title": "Create Box", **_CR})
async def rhino_create_box(params: CreateBoxInput, ctx: Context) -> str:
    """Create a box/cuboid with origin, width, depth, and height."""
    return await _create(ctx, Actions.CREATE_BOX, params)


@mcp.tool(name="rhino_create_cylinder", annotations={"title": "Create Cylinder", **_CR})
async def rhino_create_cylinder(params: CreateCylinderInput, ctx: Context) -> str:
    """Create a cylinder with base center, radius, and height."""
    return await _create(ctx, Actions.CREATE_CYLINDER, params)


@mcp.tool(name="rhino_create_cone", annotations={"title": "Create Cone", **_CR})
async def rhino_create_cone(params: CreateConeInput, ctx: Context) -> str:
    """Create a cone with base center, radius, and height."""
    return await _create(ctx, Actions.CREATE_CONE, params)


@mcp.tool(name="rhino_create_torus", annotations={"title": "Create Torus", **_CR})
async def rhino_create_torus(params: CreateTorusInput, ctx: Context) -> str:
    """Create a torus (donut shape) with major and minor radii."""
    return await _create(ctx, Actions.CREATE_TORUS, params)


@mcp.tool(name="rhino_create_extrusion", annotations={"title": "Create Extrusion", **_CR})
async def rhino_create_extrusion(params: CreateExtrusionInput, ctx: Context) -> str:
    """Extrude an existing curve along a direction. Caps closed curves."""
    return await _create(ctx, Actions.CREATE_EXTRUSION, params)


@mcp.tool(name="rhino_create_pipe", annotations={"title": "Create Pipe", **_CR})
async def rhino_create_pipe(params: CreatePipeInput, ctx: Context) -> str:
    """Create a pipe (tube) along an existing rail curve."""
    return await _create(ctx, Actions.CREATE_PIPE, params)


@mcp.tool(name="rhino_create_surface_from_points", annotations={"title": "Create NURBS Surface", **_CR})
async def rhino_create_surface_from_points(params: CreateSurfaceFromPointsInput, ctx: Context) -> str:
    """Create a NURBS surface from a grid of control points."""
    return await _create(ctx, Actions.CREATE_SURFACE_FROM_POINTS, params)


@mcp.tool(name="rhino_create_mesh", annotations={"title": "Create Mesh", **_CR})
async def rhino_create_mesh(params: CreateMeshInput, ctx: Context) -> str:
    """Create a mesh from vertices and face indices (triangles or quads)."""
    return await _create(ctx, Actions.CREATE_MESH, params)


@mcp.tool(name="rhino_create_text", annotations={"title": "Create Text Dot", **_CR})
async def rhino_create_text(params: CreateTextInput, ctx: Context) -> str:
    """Create a text dot (always-facing label) at a point."""
    return await _create(ctx, Actions.CREATE_TEXT, params)


# ---------------------------------------------------------------------------
# Advanced Geometry Creation
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_create_loft", annotations={"title": "Loft Surface", **_CR})
async def rhino_create_loft(params: CreateLoftInput, ctx: Context) -> str:
    """Loft a surface through multiple cross-section curves. Great for
    creating smooth transitions between different profile shapes."""
    return await _create(ctx, Actions.CREATE_LOFT, params)


@mcp.tool(name="rhino_create_sweep1", annotations={"title": "Sweep 1 Rail", **_CR})
async def rhino_create_sweep1(params: CreateSweep1Input, ctx: Context) -> str:
    """Sweep one or more cross-section curves along a single rail curve.
    Useful for creating moldings, pipes with varying cross-sections, etc."""
    return await _create(ctx, Actions.CREATE_SWEEP1, params)


@mcp.tool(name="rhino_create_sweep2", annotations={"title": "Sweep 2 Rails", **_CR})
async def rhino_create_sweep2(params: CreateSweep2Input, ctx: Context) -> str:
    """Sweep cross-section curves along two rail curves. Gives more control
    over the shape of the resulting surface than single-rail sweep."""
    return await _create(ctx, Actions.CREATE_SWEEP2, params)


@mcp.tool(name="rhino_create_revolve", annotations={"title": "Revolve Surface", **_CR})
async def rhino_create_revolve(params: CreateRevolveInput, ctx: Context) -> str:
    """Revolve a profile curve around an axis to create a surface of revolution.
    Use for creating vases, goblets, turned parts, etc."""
    return await _create(ctx, Actions.CREATE_REVOLVE, params)


@mcp.tool(name="rhino_create_planar_surface", annotations={"title": "Planar Surface", **_CR})
async def rhino_create_planar_surface(params: CreatePlanarSurfaceInput, ctx: Context) -> str:
    """Create a planar surface from one or more closed planar curves."""
    return await _create(ctx, Actions.CREATE_PLANAR_SURFACE, params)


@mcp.tool(name="rhino_create_patch", annotations={"title": "Patch Surface", **_CR})
async def rhino_create_patch(params: CreatePatchInput, ctx: Context) -> str:
    """Create a patch surface from boundary curves and/or interior points."""
    return await _create(ctx, Actions.CREATE_PATCH, params)


# ---------------------------------------------------------------------------
# Transformations
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_move", annotations={"title": "Move Objects", **_CR})
async def rhino_move(params: MoveInput, ctx: Context) -> str:
    """Move objects by a translation vector."""
    return await _create(ctx, Actions.MOVE, params)


@mcp.tool(name="rhino_rotate", annotations={"title": "Rotate Objects", **_CR})
async def rhino_rotate(params: RotateInput, ctx: Context) -> str:
    """Rotate objects around an axis through a center point."""
    return await _create(ctx, Actions.ROTATE, params)


@mcp.tool(name="rhino_scale", annotations={"title": "Scale Objects", **_CR})
async def rhino_scale(params: ScaleInput, ctx: Context) -> str:
    """Uniformly scale objects from a center point."""
    return await _create(ctx, Actions.SCALE, params)


@mcp.tool(name="rhino_scale_non_uniform", annotations={"title": "Scale Non-Uniform", **_CR})
async def rhino_scale_non_uniform(params: ScaleNonUniformInput, ctx: Context) -> str:
    """Scale objects with separate X, Y, Z factors."""
    return await _create(ctx, Actions.SCALE_NON_UNIFORM, params)


@mcp.tool(name="rhino_mirror", annotations={"title": "Mirror Objects", **_CR})
async def rhino_mirror(params: MirrorInput, ctx: Context) -> str:
    """Mirror objects across a plane, creating copies."""
    return await _create(ctx, Actions.MIRROR, params)


@mcp.tool(name="rhino_copy", annotations={"title": "Copy Objects", **_CR})
async def rhino_copy(params: CopyInput, ctx: Context) -> str:
    """Duplicate objects with an optional translation offset."""
    return await _create(ctx, Actions.COPY, params)


@mcp.tool(name="rhino_array_linear", annotations={"title": "Linear Array", **_CR})
async def rhino_array_linear(params: ArrayLinearInput, ctx: Context) -> str:
    """Create a linear array of objects along a direction with even spacing."""
    return await _create(ctx, Actions.ARRAY_LINEAR, params)


@mcp.tool(name="rhino_array_polar", annotations={"title": "Polar Array", **_CR})
async def rhino_array_polar(params: ArrayPolarInput, ctx: Context) -> str:
    """Create a polar (circular) array of objects around a center point."""
    return await _create(ctx, Actions.ARRAY_POLAR, params)


# ---------------------------------------------------------------------------
# Booleans
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_boolean_union", annotations={"title": "Boolean Union", **_DEL})
async def rhino_boolean_union(params: BooleanInput, ctx: Context) -> str:
    """Boolean union of two solids (merge into one)."""
    return await _create(ctx, Actions.BOOLEAN_UNION, params)


@mcp.tool(name="rhino_boolean_difference", annotations={"title": "Boolean Difference", **_DEL})
async def rhino_boolean_difference(params: BooleanInput, ctx: Context) -> str:
    """Subtract solid B from solid A."""
    return await _create(ctx, Actions.BOOLEAN_DIFFERENCE, params)


@mcp.tool(name="rhino_boolean_intersection", annotations={"title": "Boolean Intersection", **_DEL})
async def rhino_boolean_intersection(params: BooleanInput, ctx: Context) -> str:
    """Keep only the intersecting volume of two solids."""
    return await _create(ctx, Actions.BOOLEAN_INTERSECTION, params)


# ---------------------------------------------------------------------------
# Modification
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_delete", annotations={"title": "Delete Objects", **_DEL})
async def rhino_delete(params: DeleteInput, ctx: Context) -> str:
    """Permanently delete objects by GUID."""
    return await _create(ctx, Actions.DELETE, params)


@mcp.tool(name="rhino_set_color", annotations={"title": "Set Object Color", **_MOD})
async def rhino_set_color(params: SetColorInput, ctx: Context) -> str:
    """Set the display color on objects."""
    return await _create(ctx, Actions.SET_COLOR, params)


@mcp.tool(name="rhino_set_material", annotations={"title": "Set Object Material", **_MOD})
async def rhino_set_material(params: SetMaterialInput, ctx: Context) -> str:
    """Assign a named material to objects."""
    return await _create(ctx, Actions.SET_MATERIAL, params)


@mcp.tool(name="rhino_set_name", annotations={"title": "Set Object Name", **_MOD})
async def rhino_set_name(params: SetNameInput, ctx: Context) -> str:
    """Set or change the name of a Rhino object."""
    return await _create(ctx, Actions.SET_NAME, params)


@mcp.tool(name="rhino_set_layer", annotations={"title": "Move to Layer", **_MOD})
async def rhino_set_layer(params: SetLayerInput, ctx: Context) -> str:
    """Move objects to a specified layer."""
    return await _create(ctx, Actions.SET_LAYER, params)


@mcp.tool(name="rhino_group", annotations={"title": "Group Objects", **_CR})
async def rhino_group(params: GroupInput, ctx: Context) -> str:
    """Group objects together with an optional name."""
    return await _create(ctx, Actions.GROUP, params)


@mcp.tool(name="rhino_ungroup", annotations={"title": "Ungroup Objects", **_MOD})
async def rhino_ungroup(params: UngroupInput, ctx: Context) -> str:
    """Ungroup a named group, releasing its members."""
    return await _create(ctx, Actions.UNGROUP, params)


@mcp.tool(name="rhino_join", annotations={"title": "Join Curves/Surfaces", **_DEL})
async def rhino_join(params: JoinInput, ctx: Context) -> str:
    """Join adjacent curves or surfaces into a single object."""
    return await _create(ctx, Actions.JOIN, params)


@mcp.tool(name="rhino_explode", annotations={"title": "Explode Objects", **_DEL})
async def rhino_explode(params: ExplodeInput, ctx: Context) -> str:
    """Explode compound objects into individual components."""
    return await _create(ctx, Actions.EXPLODE, params)


@mcp.tool(name="rhino_trim", annotations={"title": "Trim Curve", **_DEL})
async def rhino_trim(params: TrimInput, ctx: Context) -> str:
    """Trim a curve at its intersection with a cutting object."""
    return await _create(ctx, Actions.TRIM, params)


@mcp.tool(name="rhino_split", annotations={"title": "Split Curve", **_DEL})
async def rhino_split(params: SplitInput, ctx: Context) -> str:
    """Split a curve at its intersection with a cutting object."""
    return await _create(ctx, Actions.SPLIT, params)


@mcp.tool(name="rhino_offset_curve", annotations={"title": "Offset Curve", **_CR})
async def rhino_offset_curve(params: OffsetCurveInput, ctx: Context) -> str:
    """Create an offset copy of a curve at a given distance."""
    return await _create(ctx, Actions.OFFSET_CURVE, params)


@mcp.tool(name="rhino_offset_surface", annotations={"title": "Offset Surface", **_CR})
async def rhino_offset_surface(params: OffsetSurfaceInput, ctx: Context) -> str:
    """Offset a surface or brep by a distance. Optionally create a solid."""
    return await _create(ctx, Actions.OFFSET_SURFACE, params)


@mcp.tool(name="rhino_fillet_edge", annotations={"title": "Fillet Edges", **_DEL})
async def rhino_fillet_edge(params: FilletEdgeInput, ctx: Context) -> str:
    """Apply a fillet (rounded edge) to specified edges of a solid.
    Use get_object first to see available edge indices."""
    return await _create(ctx, Actions.FILLET_EDGE, params)


@mcp.tool(name="rhino_chamfer_edge", annotations={"title": "Chamfer Edges", **_DEL})
async def rhino_chamfer_edge(params: ChamferEdgeInput, ctx: Context) -> str:
    """Apply a chamfer (beveled edge) to specified edges of a solid.
    Use get_object first to see available edge indices."""
    return await _create(ctx, Actions.CHAMFER_EDGE, params)


@mcp.tool(name="rhino_fillet_curves", annotations={"title": "Fillet Curves", **_CR})
async def rhino_fillet_curves(params: FilletCurvesInput, ctx: Context) -> str:
    """Create a fillet arc between two curves at their intersection."""
    return await _create(ctx, Actions.FILLET_CURVES, params)


@mcp.tool(name="rhino_cap_planar_holes", annotations={"title": "Cap Planar Holes", **_DEL})
async def rhino_cap_planar_holes(params: CapPlanarHolesInput, ctx: Context) -> str:
    """Cap all planar openings on an open brep to make it solid."""
    return await _create(ctx, Actions.CAP_PLANAR_HOLES, params)


@mcp.tool(name="rhino_extend_curve", annotations={"title": "Extend Curve", **_DEL})
async def rhino_extend_curve(params: ExtendCurveInput, ctx: Context) -> str:
    """Extend a curve by a given length from start, end, or both ends."""
    return await _create(ctx, Actions.EXTEND_CURVE, params)


@mcp.tool(name="rhino_rebuild_curve", annotations={"title": "Rebuild Curve", **_DEL})
async def rhino_rebuild_curve(params: RebuildCurveInput, ctx: Context) -> str:
    """Rebuild a curve with a new point count and degree for a smoother result."""
    return await _create(ctx, Actions.REBUILD_CURVE, params)


@mcp.tool(name="rhino_project_to_surface", annotations={"title": "Project to Surface", **_CR})
async def rhino_project_to_surface(params: ProjectToSurfaceInput, ctx: Context) -> str:
    """Project curves onto a brep/surface along a direction."""
    return await _create(ctx, Actions.PROJECT_TO_SURFACE, params)


@mcp.tool(name="rhino_duplicate_edge", annotations={"title": "Duplicate Edges", **_CR})
async def rhino_duplicate_edge(params: DuplicateEdgeInput, ctx: Context) -> str:
    """Duplicate the edges of a brep as individual curves."""
    return await _create(ctx, Actions.DUPLICATE_EDGE, params)


@mcp.tool(name="rhino_duplicate_border", annotations={"title": "Duplicate Border", **_CR})
async def rhino_duplicate_border(params: DuplicateBorderInput, ctx: Context) -> str:
    """Duplicate the border/naked edge curves of a surface, brep, or mesh."""
    return await _create(ctx, Actions.DUPLICATE_BORDER, params)


# ---------------------------------------------------------------------------
# Blocks / Instances
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_create_block", annotations={"title": "Create Block Definition", **_CR})
async def rhino_create_block(params: CreateBlockInput, ctx: Context) -> str:
    """Create a block definition from existing objects. Blocks are reusable
    geometry instances that save memory and allow batch updates."""
    return await _create(ctx, Actions.CREATE_BLOCK, params)


@mcp.tool(name="rhino_insert_block", annotations={"title": "Insert Block Instance", **_CR})
async def rhino_insert_block(params: InsertBlockInput, ctx: Context) -> str:
    """Insert a block instance at a point with optional scale and rotation."""
    return await _create(ctx, Actions.INSERT_BLOCK, params)


@mcp.tool(name="rhino_list_blocks", annotations={"title": "List Block Definitions", **_RO})
async def rhino_list_blocks(ctx: Context) -> str:
    """List all block definitions in the document."""
    return await _read(ctx, Actions.LIST_BLOCKS)


@mcp.tool(name="rhino_explode_block", annotations={"title": "Explode Block", **_DEL})
async def rhino_explode_block(params: ExplodeBlockInput, ctx: Context) -> str:
    """Explode a block instance into its constituent objects."""
    return await _create(ctx, Actions.EXPLODE_BLOCK, params)


# ---------------------------------------------------------------------------
# User Text
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_set_user_text", annotations={"title": "Set User Text", **_MOD})
async def rhino_set_user_text(params: SetUserTextInput, ctx: Context) -> str:
    """Set a user text key/value pair on objects. Useful for storing metadata,
    BIM data, cost information, etc."""
    return await _create(ctx, Actions.SET_USER_TEXT, params)


@mcp.tool(name="rhino_get_user_text", annotations={"title": "Get User Text", **_RO})
async def rhino_get_user_text(params: GetUserTextInput, ctx: Context) -> str:
    """Get user text from an object. Returns a specific key or all key/value pairs."""
    return await _read(ctx, Actions.GET_USER_TEXT, params.model_dump(exclude_none=True))


# ---------------------------------------------------------------------------
# Layers
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_list_layers", annotations={"title": "List Layers", **_RO})
async def rhino_list_layers(ctx: Context) -> str:
    """List all layers with colors, visibility, lock state, and object counts."""
    return await _read(ctx, Actions.LIST_LAYERS)


@mcp.tool(name="rhino_create_layer", annotations={"title": "Create Layer", **_CR})
async def rhino_create_layer(params: CreateLayerInput, ctx: Context) -> str:
    """Create a new layer. Use :: for nesting (e.g., 'Walls::Interior')."""
    return await _create(ctx, Actions.CREATE_LAYER, params)


@mcp.tool(name="rhino_delete_layer", annotations={"title": "Delete Layer", **_DEL})
async def rhino_delete_layer(params: DeleteLayerInput, ctx: Context) -> str:
    """Delete a layer and its objects."""
    return await _create(ctx, Actions.DELETE_LAYER, params)


@mcp.tool(name="rhino_set_layer_color", annotations={"title": "Set Layer Color", **_MOD})
async def rhino_set_layer_color(params: SetLayerColorInput, ctx: Context) -> str:
    """Change the color of a layer."""
    return await _create(ctx, Actions.SET_LAYER_COLOR, params)


@mcp.tool(name="rhino_set_layer_visibility", annotations={"title": "Set Layer Visibility", **_MOD})
async def rhino_set_layer_visibility(params: SetLayerVisibilityInput, ctx: Context) -> str:
    """Show or hide a layer."""
    return await _create(ctx, Actions.SET_LAYER_VISIBILITY, params)


@mcp.tool(name="rhino_set_current_layer", annotations={"title": "Set Current Layer", **_MOD})
async def rhino_set_current_layer(params: SetCurrentLayerInput, ctx: Context) -> str:
    """Set the active/current layer."""
    return await _create(ctx, Actions.SET_CURRENT_LAYER, params)


# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_list_materials", annotations={"title": "List Materials", **_RO})
async def rhino_list_materials(ctx: Context) -> str:
    """List all render materials in the document."""
    return await _read(ctx, Actions.LIST_MATERIALS)


@mcp.tool(name="rhino_create_material", annotations={"title": "Create Material", **_CR})
async def rhino_create_material(params: CreateMaterialInput, ctx: Context) -> str:
    """Create a new render material with color, transparency, and reflectivity."""
    return await _create(ctx, Actions.CREATE_MATERIAL, params)


@mcp.tool(name="rhino_assign_material", annotations={"title": "Assign Material", **_MOD})
async def rhino_assign_material(params: AssignMaterialInput, ctx: Context) -> str:
    """Assign an existing material to objects."""
    return await _create(ctx, Actions.ASSIGN_MATERIAL, params)


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_get_bounding_box", annotations={"title": "Bounding Box", **_RO})
async def rhino_get_bounding_box(params: GuidInput, ctx: Context) -> str:
    """Get the axis-aligned bounding box of an object: min/max points, dimensions, center."""
    return await _read(ctx, Actions.GET_BOUNDING_BOX, params.model_dump())


@mcp.tool(name="rhino_get_area", annotations={"title": "Get Area", **_RO})
async def rhino_get_area(params: GuidInput, ctx: Context) -> str:
    """Calculate the surface area of a surface, brep, or mesh."""
    return await _read(ctx, Actions.GET_AREA, params.model_dump())


@mcp.tool(name="rhino_get_volume", annotations={"title": "Get Volume", **_RO})
async def rhino_get_volume(params: GuidInput, ctx: Context) -> str:
    """Calculate the volume of a closed solid."""
    return await _read(ctx, Actions.GET_VOLUME, params.model_dump())


@mcp.tool(name="rhino_get_length", annotations={"title": "Get Length", **_RO})
async def rhino_get_length(params: GuidInput, ctx: Context) -> str:
    """Calculate the length of a curve."""
    return await _read(ctx, Actions.GET_LENGTH, params.model_dump())


@mcp.tool(name="rhino_distance", annotations={"title": "Distance", **_RO})
async def rhino_distance(params: DistanceInput, ctx: Context) -> str:
    """Calculate the distance between two objects."""
    return await _read(ctx, Actions.DISTANCE, params.model_dump())


@mcp.tool(name="rhino_closest_point", annotations={"title": "Closest Point", **_RO})
async def rhino_closest_point(params: ClosestPointInput, ctx: Context) -> str:
    """Find the closest point on an object to a test point."""
    try:
        data = params.model_dump()
        data["point"] = [data["point"]["x"], data["point"]["y"], data["point"]["z"]]
        result = await _exec(ctx, Actions.CLOSEST_POINT, data)
        return _format_result(result)
    except Exception as e:
        return _error_response(e)


@mcp.tool(name="rhino_intersect", annotations={"title": "Intersect Objects", **_RO})
async def rhino_intersect(params: IntersectInput, ctx: Context) -> str:
    """Find intersection between two geometric objects. Creates intersection
    curves if surfaces/breps intersect."""
    return await _read(ctx, Actions.INTERSECT, params.model_dump())


@mcp.tool(name="rhino_get_curvature", annotations={"title": "Get Curvature", **_RO})
async def rhino_get_curvature(params: CurvatureInput, ctx: Context) -> str:
    """Get curvature at a point on a curve or surface. Returns curvature,
    radius of curvature, tangent, and (for surfaces) gaussian/mean curvature."""
    return await _read(ctx, Actions.GET_CURVATURE, params.model_dump(exclude_none=True))


@mcp.tool(name="rhino_is_point_on_surface", annotations={"title": "Point on Surface?", **_RO})
async def rhino_is_point_on_surface(params: PointOnSurfaceInput, ctx: Context) -> str:
    """Check if a point lies on a surface within tolerance."""
    try:
        data = params.model_dump(exclude_none=True)
        data["point"] = [data["point"]["x"], data["point"]["y"], data["point"]["z"]]
        result = await _exec(ctx, Actions.IS_POINT_ON_SURFACE, data)
        return _format_result(result)
    except Exception as e:
        return _error_response(e)


@mcp.tool(name="rhino_is_point_in_solid", annotations={"title": "Point in Solid?", **_RO})
async def rhino_is_point_in_solid(params: PointInSolidInput, ctx: Context) -> str:
    """Check if a point is inside a closed solid."""
    try:
        data = params.model_dump()
        data["point"] = [data["point"]["x"], data["point"]["y"], data["point"]["z"]]
        result = await _exec(ctx, Actions.IS_POINT_IN_SOLID, data)
        return _format_result(result)
    except Exception as e:
        return _error_response(e)


# ---------------------------------------------------------------------------
# Diagnostics / Checks
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_check_objects", annotations={"title": "Check Objects", **_RO})
async def rhino_check_objects(params: CheckObjectsInput, ctx: Context) -> str:
    """Check objects for validity, bad geometry, naked edges, and common problems.
    Provide specific GUIDs or leave empty to check the entire scene."""
    return await _read(ctx, Actions.CHECK_OBJECTS, params.model_dump(exclude_none=True) if params.guids else {})


@mcp.tool(name="rhino_get_naked_edges", annotations={"title": "Get Naked Edges", **_CR})
async def rhino_get_naked_edges(params: GuidInput, ctx: Context) -> str:
    """Find and duplicate the naked (unjoined) edges of a brep. These indicate
    gaps in the surface that prevent it from being a closed solid."""
    return await _read(ctx, Actions.GET_NAKED_EDGES, params.model_dump())


@mcp.tool(name="rhino_check_mesh", annotations={"title": "Check Mesh Quality", **_RO})
async def rhino_check_mesh(params: GuidInput, ctx: Context) -> str:
    """Check mesh quality: closed, normals, degenerate faces, naked edges."""
    return await _read(ctx, Actions.CHECK_MESH, params.model_dump())


@mcp.tool(name="rhino_repair_mesh", annotations={"title": "Repair Mesh", **_DEL})
async def rhino_repair_mesh(params: RepairMeshInput, ctx: Context) -> str:
    """Attempt to repair common mesh issues: degenerate faces, duplicate vertices,
    unified normals, and optionally fill holes."""
    return await _create(ctx, Actions.REPAIR_MESH, params)


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_zoom_extents", annotations={"title": "Zoom Extents", **_MOD})
async def rhino_zoom_extents(ctx: Context) -> str:
    """Zoom the active viewport to show the entire scene."""
    return await _read(ctx, Actions.ZOOM_EXTENTS)


@mcp.tool(name="rhino_set_view", annotations={"title": "Set View", **_MOD})
async def rhino_set_view(params: SetViewInput, ctx: Context) -> str:
    """Switch the viewport to a named view (Top, Front, Right, Perspective, etc.)."""
    return await _create(ctx, Actions.SET_VIEW, params)


@mcp.tool(name="rhino_capture_view", annotations={"title": "Capture Viewport", **_RO})
async def rhino_capture_view(params: CaptureViewInput, ctx: Context) -> str:
    """Capture the active viewport as a PNG image. Set include_base64=true
    to get the image data directly in the response."""
    return await _create(ctx, Actions.CAPTURE_VIEW, params)


@mcp.tool(name="rhino_list_views", annotations={"title": "List Views", **_RO})
async def rhino_list_views(ctx: Context) -> str:
    """List all viewports and named views with their display modes."""
    return await _read(ctx, Actions.LIST_VIEWS)


@mcp.tool(name="rhino_set_display_mode", annotations={"title": "Set Display Mode", **_MOD})
async def rhino_set_display_mode(params: SetDisplayModeInput, ctx: Context) -> str:
    """Set the display mode of the active viewport (Wireframe, Shaded, Rendered, etc.)."""
    return await _create(ctx, Actions.SET_DISPLAY_MODE, params)


# ---------------------------------------------------------------------------
# Import / Export
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_export", annotations={"title": "Export", **_RO})
async def rhino_export(params: ExportInput, ctx: Context) -> str:
    """Export objects or the entire scene to a file (.3dm, .obj, .stl, .step, .iges, .fbx)."""
    return await _create(ctx, Actions.EXPORT, params)


@mcp.tool(name="rhino_import_file", annotations={"title": "Import File", **_CR})
async def rhino_import_file(params: ImportFileInput, ctx: Context) -> str:
    """Import geometry from a file into the current document."""
    return await _create(ctx, Actions.IMPORT_FILE, params)


# ---------------------------------------------------------------------------
# Grasshopper
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_gh_run_script", annotations={"title": "Run GH Script", **_CR})
async def rhino_gh_run_script(params: GHRunScriptInput, ctx: Context) -> str:
    """Execute a GHPython script inside Grasshopper. Has access to
    all Grasshopper and RhinoCommon APIs."""
    return await _create(ctx, Actions.GH_RUN_SCRIPT, params)


@mcp.tool(name="rhino_gh_set_slider", annotations={"title": "Set GH Slider", **_MOD})
async def rhino_gh_set_slider(params: GHSetSliderInput, ctx: Context) -> str:
    """Set the value of a Grasshopper slider to drive parametric updates."""
    return await _create(ctx, Actions.GH_SET_SLIDER, params)


@mcp.tool(name="rhino_gh_get_outputs", annotations={"title": "Get GH Outputs", **_RO})
async def rhino_gh_get_outputs(ctx: Context) -> str:
    """Read current output values from the active Grasshopper definition."""
    return await _read(ctx, Actions.GH_GET_OUTPUTS)


# ---------------------------------------------------------------------------
# Code Execution -- Advanced / Escape Hatch
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_run_python", annotations={"title": "Run Python in Rhino", **_CR})
async def rhino_run_python(params: RunPythonInput, ctx: Context) -> str:
    """Execute arbitrary Python code inside Rhino. Has access to
    rhinoscriptsyntax (rs), RhinoCommon (Rhino.*), and scriptcontext (sc).
    Use this for advanced operations not covered by other tools."""
    return await _create(ctx, Actions.RUN_PYTHON, params)


@mcp.tool(name="rhino_run_command", annotations={"title": "Run Rhino Command", **_CR})
async def rhino_run_command(params: RunRhinoCommandInput, ctx: Context) -> str:
    """Execute a Rhino command string as if typed in the command line."""
    return await _create(ctx, Actions.RUN_RHINOCOMMAND, params)


# ---------------------------------------------------------------------------
# Undo / Redo
# ---------------------------------------------------------------------------

@mcp.tool(name="rhino_undo", annotations={"title": "Undo", **_CR})
async def rhino_undo(ctx: Context) -> str:
    """Undo the last operation in Rhino."""
    return await _read(ctx, Actions.UNDO)


@mcp.tool(name="rhino_redo", annotations={"title": "Redo", **_CR})
async def rhino_redo(ctx: Context) -> str:
    """Redo the last undone operation."""
    return await _read(ctx, Actions.REDO)


# =========================================================================
#  RESOURCES
# =========================================================================

@mcp.resource("rhino://scene/info")
async def scene_info_resource(ctx: Context) -> str:
    """Current scene overview as a resource."""
    try:
        conn = ctx.request_context.lifespan_context["rhino"]
        result = await conn.execute(Actions.SCENE_INFO)
        return json.dumps(result, indent=2, default=str)
    except Exception:
        return '{"error": "Not connected to Rhino"}'


@mcp.resource("rhino://layers")
async def layers_resource(ctx: Context) -> str:
    """Current layer tree as a resource."""
    try:
        conn = ctx.request_context.lifespan_context["rhino"]
        result = await conn.execute(Actions.LIST_LAYERS)
        return json.dumps(result, indent=2, default=str)
    except Exception:
        return '{"error": "Not connected to Rhino"}'


@mcp.resource("rhino://materials")
async def materials_resource(ctx: Context) -> str:
    """Current materials list as a resource."""
    try:
        conn = ctx.request_context.lifespan_context["rhino"]
        result = await conn.execute(Actions.LIST_MATERIALS)
        return json.dumps(result, indent=2, default=str)
    except Exception:
        return '{"error": "Not connected to Rhino"}'


@mcp.resource("rhino://blocks")
async def blocks_resource(ctx: Context) -> str:
    """Block definitions as a resource."""
    try:
        conn = ctx.request_context.lifespan_context["rhino"]
        result = await conn.execute(Actions.LIST_BLOCKS)
        return json.dumps(result, indent=2, default=str)
    except Exception:
        return '{"error": "Not connected to Rhino"}'


# =========================================================================
#  PROMPTS -- Guided Workflows
# =========================================================================

@mcp.prompt("model-from-description")
async def model_from_description() -> str:
    """Guide the AI through creating a 3D model from a natural language description."""
    return """You are a professional 3D modeler using Rhino through MCP tools.
When the user describes a 3D model they want, follow this workflow:

1. UNDERSTAND: Ask clarifying questions about dimensions, style, and purpose.
2. PLAN: Break the model into components and describe your approach.
3. SETUP: Create organized layers (e.g., 'Base', 'Details', 'Trim').
4. BUILD: Create geometry systematically, starting with major forms:
   - Use primitives (box, cylinder, sphere) for simple shapes
   - Use loft/sweep/revolve for complex surfaces
   - Use boolean operations to combine/subtract shapes
   - Use fillet/chamfer for edge treatments
5. REFINE: Add details, materials, and proper naming.
6. VERIFY: Use check_objects and capture_view to review the result.

Always name objects descriptively and organize them on appropriate layers."""


@mcp.prompt("diagnose-model")
async def diagnose_model() -> str:
    """Guide the AI through diagnosing problems in a 3D model."""
    return """You are a Rhino 3D diagnostics expert. When asked to check a model:

1. GET OVERVIEW: Use rhino_scene_info to understand what's in the model.
2. LIST OBJECTS: Use rhino_get_objects to see all objects.
3. CHECK VALIDITY: Use rhino_check_objects to find bad geometry.
4. FOR EACH ISSUE:
   - Bad breps: Check for naked edges (rhino_get_naked_edges), try cap_planar_holes
   - Open solids: Check if they should be closed, suggest fixes
   - Bad meshes: Use rhino_check_mesh, then rhino_repair_mesh
   - Duplicate objects: Look for overlapping geometry
5. REPORT: Summarize findings with specific GUIDs and suggested fixes.
6. FIX: Offer to automatically repair what you can."""


@mcp.prompt("parametric-design")
async def parametric_design() -> str:
    """Guide the AI through creating parametric designs with Grasshopper."""
    return """You are a computational design expert using Rhino + Grasshopper via MCP.

When creating parametric designs:
1. Create the base geometry in Rhino using MCP tools
2. Use rhino_gh_run_script to execute Grasshopper Python scripts
3. Use rhino_gh_set_slider to adjust parameters
4. Use rhino_gh_get_outputs to read computed values
5. Use rhino_run_python for complex operations that combine both environments

For custom scripts, you have access to:
- rhinoscriptsyntax (rs), RhinoCommon (Rhino.*), scriptcontext (sc)
- Full Grasshopper API via GHPython components

Always explain the parametric relationships you're creating."""


# =========================================================================
#  ENTRY POINT
# =========================================================================

def main():
    """Run the Rhino MCP server with stdio transport."""
    mcp.run()


if __name__ == "__main__":
    main()
