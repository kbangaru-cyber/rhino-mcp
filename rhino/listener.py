"""
rhino_listener.py
~~~~~~~~~~~~~~~~~

TCP socket server that runs INSIDE Rhino.  It receives JSON commands from the
MCP server over localhost and executes them using rhinoscriptsyntax and
RhinoCommon.

Compatibility:
    - Rhino 7 (IronPython 2.7)
    - Rhino 8 (CPython 3.x)

USAGE:
    Open Rhino -> Tools -> PythonScript -> Run -> Select this file
    (Or drag-and-drop onto the Rhino viewport)

    The listener will start on 127.0.0.1:9876 by default.
"""

from __future__ import print_function

import json
import math
import socket
import threading
import traceback
import sys
import os
import time
import base64

# -- Rhino-specific imports -------------------------------------------------
try:
    import rhinoscriptsyntax as rs
    import scriptcontext as sc
    import Rhino
    import Rhino.Geometry as rg
    import Rhino.DocObjects as rdo
    import Rhino.Display as rd
    import Rhino.Input as ri
    import System
    from System.Drawing import Color as SysColor
    from System.Drawing import Size as SysSize
    from System import Guid as SysGuid
    from System import Array
except ImportError as e:
    print("ERROR: This script must be run inside Rhino. ({})".format(e))
    sys.exit(1)

# -- Configuration ----------------------------------------------------------
HOST = "127.0.0.1"
PORT = int(os.environ.get("RHINO_MCP_PORT", "9876"))
ENCODING = "utf-8"
VERSION = "2.0.0"

# -- Global state -----------------------------------------------------------
_server_socket = None
_running = False
_rhino_doc = None  # captured on main thread


# ==========================================================================
#  HELPERS
# ==========================================================================

def _doc():
    """Get the active Rhino document."""
    return _rhino_doc or Rhino.RhinoDoc.ActiveDoc


def _guid(s):
    """Parse a string GUID."""
    return SysGuid.Parse(s)


def _to_point3d(p):
    """Convert [x, y, z] list to Rhino Point3d."""
    if isinstance(p, (list, tuple)):
        return rg.Point3d(float(p[0]), float(p[1]), float(p[2]))
    return p


def _to_vector3d(v):
    """Convert [x, y, z] list to Rhino Vector3d."""
    if isinstance(v, (list, tuple)):
        return rg.Vector3d(float(v[0]), float(v[1]), float(v[2]))
    return v


def _to_color(c):
    """Convert [r, g, b, a?] list to System.Drawing.Color."""
    if isinstance(c, (list, tuple)):
        if len(c) >= 4:
            return SysColor.FromArgb(int(c[3]), int(c[0]), int(c[1]), int(c[2]))
        return SysColor.FromArgb(255, int(c[0]), int(c[1]), int(c[2]))
    return c


def _guid_str(guid):
    """Convert a .NET Guid to string."""
    return str(guid)


def _obj_info(rhobj):
    """Build a summary dict for a Rhino object."""
    attr = rhobj.Attributes
    geo = rhobj.Geometry
    bb = geo.GetBoundingBox(True)
    info = {
        "guid": _guid_str(rhobj.Id),
        "name": attr.Name or "",
        "type": geo.ObjectType.ToString(),
        "layer": _doc().Layers[attr.LayerIndex].FullPath,
        "color": [attr.ObjectColor.R, attr.ObjectColor.G, attr.ObjectColor.B, attr.ObjectColor.A],
        "bounding_box": {
            "min": [bb.Min.X, bb.Min.Y, bb.Min.Z],
            "max": [bb.Max.X, bb.Max.Y, bb.Max.Z],
        },
    }
    # Add user text if any
    user_strings = attr.GetUserStrings()
    if user_strings and user_strings.Count > 0:
        info["user_text"] = {}
        for key in user_strings.AllKeys:
            info["user_text"][key] = user_strings.Get(key)
    return info


def _find_layer_index(name):
    """Find layer index by full name."""
    idx = _doc().Layers.FindByFullPath(name, -1)
    if idx < 0:
        # Try short name match
        idx = _doc().Layers.FindByFullPath(name, True)
    return idx


def _set_obj_attributes(guid, layer=None, name=None, color=None):
    """Set optional layer, name, and color on an object."""
    if layer or name or color:
        obj = _doc().Objects.FindId(guid)
        if obj is None:
            return
        attr = obj.Attributes.Duplicate()
        if layer:
            li = _find_layer_index(layer)
            if li >= 0:
                attr.LayerIndex = li
        if name:
            attr.Name = name
        if color:
            attr.ObjectColor = _to_color(color)
            attr.ColorSource = rdo.ObjectColorSource.ColorFromObject
        _doc().Objects.ModifyAttributes(obj, attr, True)


def _redraw():
    """Redraw all viewports."""
    _doc().Views.Redraw()


def _get_brep(guid_str):
    """Get a Brep from a GUID string, converting Extrusions as needed."""
    obj = _doc().Objects.FindId(_guid(guid_str))
    if obj is None:
        raise ValueError("Object not found: " + guid_str)
    geo = obj.Geometry
    if isinstance(geo, rg.Brep):
        return geo
    if isinstance(geo, rg.Extrusion):
        return geo.ToBrep()
    raise ValueError("Object is not a solid/brep: " + guid_str)


def _get_curve(guid_str):
    """Get a Curve from a GUID string."""
    obj = _doc().Objects.FindId(_guid(guid_str))
    if obj is None:
        raise ValueError("Curve not found: " + guid_str)
    geo = obj.Geometry
    if isinstance(geo, rg.Curve):
        return geo
    raise ValueError("Object is not a curve: " + guid_str)


def _get_geometry(guid_str):
    """Get geometry from a GUID string."""
    obj = _doc().Objects.FindId(_guid(guid_str))
    if obj is None:
        raise ValueError("Object not found: " + guid_str)
    return obj.Geometry


# ==========================================================================
#  COMMAND HANDLERS
# ==========================================================================

# -- Scene / Document -------------------------------------------------------

def handle_scene_info(params):
    doc = _doc()
    objects = doc.Objects
    unit = doc.ModelUnitSystem.ToString()
    abs_tol = doc.ModelAbsoluteTolerance
    angle_tol = doc.ModelAngleToleranceDegrees
    type_counts = {}
    for obj in objects:
        if not obj.IsDeleted:
            t = obj.Geometry.ObjectType.ToString()
            type_counts[t] = type_counts.get(t, 0) + 1

    layers = []
    for layer in doc.Layers:
        if not layer.IsDeleted:
            layers.append({
                "name": layer.FullPath,
                "color": [layer.Color.R, layer.Color.G, layer.Color.B],
                "visible": layer.IsVisible,
                "locked": layer.IsLocked,
                "current": layer.Index == doc.Layers.CurrentLayerIndex,
            })

    return {
        "filename": doc.Name or "Untitled",
        "filepath": doc.Path or "",
        "unit_system": unit,
        "absolute_tolerance": abs_tol,
        "angle_tolerance_degrees": angle_tol,
        "object_count": sum(type_counts.values()),
        "object_types": type_counts,
        "layer_count": len(layers),
        "layers": layers[:50],  # Limit to prevent overwhelming responses
        "active_view": doc.Views.ActiveView.ActiveViewport.Name if doc.Views.ActiveView else "None",
    }


def handle_get_objects(params):
    doc = _doc()
    results = []
    limit = params.get("limit", 50)
    obj_type = params.get("object_type")
    layer_filter = params.get("layer")
    name_filter = params.get("name")

    for obj in doc.Objects:
        if obj.IsDeleted:
            continue
        if obj_type:
            if obj.Geometry.ObjectType.ToString().lower() != obj_type.lower():
                continue
        if layer_filter:
            layer_name = doc.Layers[obj.Attributes.LayerIndex].FullPath
            if layer_filter.lower() not in layer_name.lower():
                continue
        if name_filter:
            if name_filter.lower() not in (obj.Attributes.Name or "").lower():
                continue
        results.append(_obj_info(obj))
        if len(results) >= limit:
            break

    return {"count": len(results), "objects": results}


def handle_get_object(params):
    guid = _guid(params["guid"])
    obj = _doc().Objects.FindId(guid)
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    info = _obj_info(obj)
    geo = obj.Geometry
    # Add type-specific details
    if isinstance(geo, rg.Curve):
        info["length"] = geo.GetLength()
        info["is_closed"] = geo.IsClosed
        info["degree"] = geo.Degree if hasattr(geo, "Degree") else None
        info["domain"] = [geo.Domain.Min, geo.Domain.Max]
        info["start_point"] = [geo.PointAtStart.X, geo.PointAtStart.Y, geo.PointAtStart.Z]
        info["end_point"] = [geo.PointAtEnd.X, geo.PointAtEnd.Y, geo.PointAtEnd.Z]
        if hasattr(geo, "IsPlanar"):
            info["is_planar"] = geo.IsPlanar()
    elif isinstance(geo, rg.Brep):
        info["is_solid"] = geo.IsSolid
        info["face_count"] = geo.Faces.Count
        info["edge_count"] = geo.Edges.Count
        info["vertex_count"] = geo.Vertices.Count
        info["is_manifold"] = geo.IsManifold
        amp = rg.AreaMassProperties.Compute(geo)
        if amp:
            info["area"] = amp.Area
            info["area_centroid"] = [amp.Centroid.X, amp.Centroid.Y, amp.Centroid.Z]
        if geo.IsSolid:
            vmp = rg.VolumeMassProperties.Compute(geo)
            if vmp:
                info["volume"] = vmp.Volume
                info["volume_centroid"] = [vmp.Centroid.X, vmp.Centroid.Y, vmp.Centroid.Z]
        # List edge indices for fillet/chamfer operations
        edge_info = []
        for i in range(geo.Edges.Count):
            e = geo.Edges[i]
            edge_info.append({
                "index": i,
                "length": e.GetLength(),
                "start": [e.PointAtStart.X, e.PointAtStart.Y, e.PointAtStart.Z],
                "end": [e.PointAtEnd.X, e.PointAtEnd.Y, e.PointAtEnd.Z],
            })
        if len(edge_info) <= 50:
            info["edges"] = edge_info
        else:
            info["edges"] = edge_info[:50]
            info["edges_truncated"] = True
    elif isinstance(geo, rg.Mesh):
        info["vertex_count"] = geo.Vertices.Count
        info["face_count"] = geo.Faces.Count
        info["is_closed"] = geo.IsClosed
        info["has_normals"] = geo.Normals.Count > 0
        disjoint = geo.DisjointMeshCount
        info["disjoint_pieces"] = disjoint
    elif isinstance(geo, rg.Surface) or isinstance(geo, rg.NurbsSurface):
        info["is_closed_u"] = geo.IsClosed(0)
        info["is_closed_v"] = geo.IsClosed(1)
        if hasattr(geo, "IsPlanar"):
            info["is_planar"] = geo.IsPlanar()
    elif isinstance(geo, rg.Point):
        loc = geo.Location
        info["coordinates"] = [loc.X, loc.Y, loc.Z]

    return info


def handle_select_objects(params):
    guids = params["guids"]
    rs.UnselectAllObjects()
    count = 0
    for g in guids:
        if rs.SelectObject(_guid(g)):
            count += 1
    _redraw()
    return {"selected": count}


# -- Geometry Creation -------------------------------------------------------

def handle_create_point(params):
    pt = _to_point3d(params.get("point", [0, 0, 0]))
    guid = _doc().Objects.AddPoint(pt)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_points(params):
    guids = []
    for p in params["points"]:
        pt = _to_point3d(p)
        guid = _doc().Objects.AddPoint(pt)
        guids.append(_guid_str(guid))
    if params.get("layer"):
        for g in guids:
            _set_obj_attributes(SysGuid.Parse(g), params["layer"])
    _redraw()
    return {"guids": guids, "count": len(guids)}


def handle_create_line(params):
    start = _to_point3d(params["start"])
    end = _to_point3d(params["end"])
    line = rg.Line(start, end)
    guid = _doc().Objects.AddLine(line)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_polyline(params):
    pts = [_to_point3d(p) for p in params["points"]]
    if params.get("closed", False) and len(pts) > 2:
        pts.append(pts[0])
    pline = rg.Polyline(pts)
    guid = _doc().Objects.AddPolyline(pline)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_curve(params):
    pts = [_to_point3d(p) for p in params["points"]]
    degree = params.get("degree", 3)
    curve = rg.Curve.CreateInterpolatedCurve(pts, degree)
    if params.get("closed", False) and curve:
        curve.MakeClosed(0.001)
    guid = _doc().Objects.AddCurve(curve)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_circle(params):
    center = _to_point3d(params.get("center", [0, 0, 0]))
    radius = params["radius"]
    normal = _to_vector3d(params.get("normal", [0, 0, 1]))
    plane = rg.Plane(center, normal)
    circle = rg.Circle(plane, radius)
    guid = _doc().Objects.AddCircle(circle)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_arc(params):
    center = _to_point3d(params.get("center", [0, 0, 0]))
    radius = params["radius"]
    normal = _to_vector3d(params.get("normal", [0, 0, 1]))
    plane = rg.Plane(center, normal)
    sa = math.radians(params.get("start_angle", 0))
    ea = math.radians(params.get("end_angle", 90))
    arc = rg.Arc(rg.Circle(plane, radius), rg.Interval(sa, ea))
    guid = _doc().Objects.AddArc(arc)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_ellipse(params):
    center = _to_point3d(params.get("center", [0, 0, 0]))
    rx = params["radius_x"]
    ry = params["radius_y"]
    normal = _to_vector3d(params.get("normal", [0, 0, 1]))
    plane = rg.Plane(center, normal)
    ellipse = rg.Ellipse(plane, rx, ry)
    curve = ellipse.ToNurbsCurve()
    guid = _doc().Objects.AddCurve(curve)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_rectangle(params):
    origin = _to_point3d(params.get("origin", [0, 0, 0]))
    w = params["width"]
    h = params["height"]
    plane = rg.Plane(origin, rg.Vector3d.ZAxis)
    rect = rg.Rectangle3d(plane, w, h)
    pline = rect.ToPolyline()
    guid = _doc().Objects.AddPolyline(pline)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_sphere(params):
    center = _to_point3d(params.get("center", [0, 0, 0]))
    radius = params["radius"]
    sphere = rg.Sphere(center, radius)
    brep = sphere.ToBrep()
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_box(params):
    origin = _to_point3d(params.get("origin", [0, 0, 0]))
    w, d, h = params["width"], params["depth"], params["height"]
    plane = rg.Plane(origin, rg.Vector3d.ZAxis)
    interval_x = rg.Interval(0, w)
    interval_y = rg.Interval(0, d)
    interval_z = rg.Interval(0, h)
    box = rg.Box(plane, interval_x, interval_y, interval_z)
    brep = box.ToBrep()
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_cylinder(params):
    base = _to_point3d(params.get("base_center", [0, 0, 0]))
    radius = params["radius"]
    height = params["height"]
    circle = rg.Circle(rg.Plane(base, rg.Vector3d.ZAxis), radius)
    cyl = rg.Cylinder(circle, height)
    brep = cyl.ToBrep(params.get("cap", True), params.get("cap", True))
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_cone(params):
    base = _to_point3d(params.get("base_center", [0, 0, 0]))
    radius = params["radius"]
    height = params["height"]
    plane = rg.Plane(base, rg.Vector3d.ZAxis)
    cone = rg.Cone(plane, height, radius)
    brep = cone.ToBrep(params.get("cap", True))
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_torus(params):
    center = _to_point3d(params.get("center", [0, 0, 0]))
    major_r = params["major_radius"]
    minor_r = params["minor_radius"]
    plane = rg.Plane(center, rg.Vector3d.ZAxis)
    torus = rg.Torus(plane, major_r, minor_r)
    brep = torus.ToRevSurface().ToBrep()
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_extrusion(params):
    obj = _doc().Objects.FindId(_guid(params["curve_guid"]))
    if obj is None:
        raise ValueError("Curve not found: " + params["curve_guid"])
    curve = obj.Geometry
    direction = _to_vector3d(params.get("direction", [0, 0, 1]))
    vec = rg.Vector3d(direction)
    if "distance" in params:
        dist = params["distance"]
        vec.Unitize()
        vec = vec * dist
    # else: use direction vector as-is (magnitude = extrusion distance)
    srf = rg.Surface.CreateExtrusion(curve, vec)
    if srf is None:
        raise ValueError("Extrusion failed -- ensure the curve is valid.")
    brep = srf.ToBrep()
    if params.get("cap", True) and curve.IsClosed:
        capped = brep.CapPlanarHoles(0.001)
        if capped:
            brep = capped
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_pipe(params):
    obj = _doc().Objects.FindId(_guid(params["curve_guid"]))
    if obj is None:
        raise ValueError("Rail curve not found: " + params["curve_guid"])
    curve = obj.Geometry
    radius = params["radius"]
    cap_type = rg.PipeCapMode.Round if params.get("cap", True) else rg.PipeCapMode.None_
    breps = rg.Brep.CreatePipe(curve, radius, False, cap_type, True, 0.001, 0.001)
    guids = []
    for b in breps:
        g = _doc().Objects.AddBrep(b)
        _set_obj_attributes(g, params.get("layer"), params.get("name"))
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_create_surface_from_points(params):
    pts = [_to_point3d(p) for p in params["points"]]
    u_count = params["u_count"]
    v_count = params["v_count"]
    u_degree = params.get("u_degree", 3)
    v_degree = params.get("v_degree", 3)
    srf = rg.NurbsSurface.CreateFromPoints(pts, u_count, v_count, u_degree, v_degree)
    if srf is None:
        raise ValueError("Could not create surface from the given points.")
    guid = _doc().Objects.AddSurface(srf)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_mesh(params):
    verts = [_to_point3d(v) for v in params["vertices"]]
    faces = params["faces"]
    mesh = rg.Mesh()
    for v in verts:
        mesh.Vertices.Add(v)
    for f in faces:
        if len(f) == 3:
            mesh.Faces.AddFace(f[0], f[1], f[2])
        elif len(f) == 4:
            mesh.Faces.AddFace(f[0], f[1], f[2], f[3])
    mesh.Normals.ComputeNormals()
    mesh.Compact()
    guid = _doc().Objects.AddMesh(mesh)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_text(params):
    text = params["text"]
    pt = _to_point3d(params.get("point", [0, 0, 0]))
    guid = _doc().Objects.AddTextDot(text, pt)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_text_object(params):
    """Create a proper 3D text entity (not a text dot)."""
    text = params["text"]
    pt = _to_point3d(params.get("point", [0, 0, 0]))
    height = params.get("height", 1.0)
    font = params.get("font", "Arial")
    bold = params.get("bold", False)
    italic = params.get("italic", False)
    plane = rg.Plane(pt, rg.Vector3d.ZAxis)

    ds = _doc().DimStyles.Current
    ds_dup = ds.Duplicate()
    ds_dup.Font = Rhino.DocObjects.Font(font)
    ds_dup.TextHeight = height

    te = rg.TextEntity.Create(text, plane, ds_dup, False, 0, 0)
    if te is None:
        raise ValueError("Failed to create text entity.")
    guid = _doc().Objects.AddText(te)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


# -- Advanced Geometry Creation ----------------------------------------------

def handle_create_loft(params):
    """Loft a surface through multiple cross-section curves."""
    curve_guids = params["curve_guids"]
    if len(curve_guids) < 2:
        raise ValueError("Loft requires at least 2 curves.")
    curves = [_get_curve(g) for g in curve_guids]
    loft_type = getattr(rg.LoftType, params.get("loft_type", "Normal"), rg.LoftType.Normal)
    closed = params.get("closed", False)
    breps = rg.Brep.CreateFromLoft(curves, rg.Point3d.Unset, rg.Point3d.Unset,
                                    loft_type, closed)
    if not breps or len(breps) == 0:
        raise ValueError("Loft failed -- check that curves are valid and compatible.")
    guids = []
    for b in breps:
        g = _doc().Objects.AddBrep(b)
        _set_obj_attributes(g, params.get("layer"), params.get("name"))
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_create_sweep1(params):
    """Sweep cross-section curve(s) along a single rail curve."""
    rail = _get_curve(params["rail_guid"])
    section_guids = params["section_guids"]
    sections = [_get_curve(g) for g in section_guids]
    closed = params.get("closed", False)
    tol = _doc().ModelAbsoluteTolerance
    breps = rg.Brep.CreateFromSweep(rail, sections, closed, tol)
    if not breps or len(breps) == 0:
        raise ValueError("Sweep1 failed -- check rail and section curves.")
    guids = []
    for b in breps:
        g = _doc().Objects.AddBrep(b)
        _set_obj_attributes(g, params.get("layer"), params.get("name"))
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_create_sweep2(params):
    """Sweep cross-section curve(s) along two rail curves."""
    rail1 = _get_curve(params["rail1_guid"])
    rail2 = _get_curve(params["rail2_guid"])
    section_guids = params["section_guids"]
    sections = [_get_curve(g) for g in section_guids]
    closed = params.get("closed", False)
    tol = _doc().ModelAbsoluteTolerance
    breps = rg.Brep.CreateFromSweep(rail1, rail2, sections, closed, tol)
    if not breps or len(breps) == 0:
        raise ValueError("Sweep2 failed -- check rail and section curves.")
    guids = []
    for b in breps:
        g = _doc().Objects.AddBrep(b)
        _set_obj_attributes(g, params.get("layer"), params.get("name"))
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_create_revolve(params):
    """Revolve a profile curve around an axis."""
    profile = _get_curve(params["curve_guid"])
    axis_start = _to_point3d(params.get("axis_start", [0, 0, 0]))
    axis_end = _to_point3d(params.get("axis_end", [0, 0, 1]))
    axis = rg.Line(axis_start, axis_end)
    start_angle = math.radians(params.get("start_angle", 0))
    end_angle = math.radians(params.get("end_angle", 360))

    rev_srf = rg.RevSurface.Create(profile, axis, start_angle, end_angle)
    if rev_srf is None:
        raise ValueError("Revolve failed -- check the curve and axis.")
    brep = rev_srf.ToBrep()
    if brep is None:
        raise ValueError("Failed to convert revolve surface to brep.")
    guid = _doc().Objects.AddBrep(brep)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_create_planar_surface(params):
    """Create a planar surface from one or more closed planar curves."""
    curve_guids = params["curve_guids"]
    curves = [_get_curve(g) for g in curve_guids]
    tol = _doc().ModelAbsoluteTolerance
    breps = rg.Brep.CreatePlanarBreps(curves, tol)
    if not breps or len(breps) == 0:
        raise ValueError("Could not create planar surface -- ensure curves are closed and planar.")
    guids = []
    for b in breps:
        g = _doc().Objects.AddBrep(b)
        _set_obj_attributes(g, params.get("layer"), params.get("name"))
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_create_patch(params):
    """Create a patch surface from curves and/or points."""
    geo_list = []
    if params.get("curve_guids"):
        for g in params["curve_guids"]:
            geo_list.append(_get_curve(g))
    if params.get("points"):
        for p in params["points"]:
            geo_list.append(_to_point3d(p))

    if len(geo_list) == 0:
        raise ValueError("Patch requires at least one curve or set of points.")

    u_spans = params.get("u_spans", 10)
    v_spans = params.get("v_spans", 10)
    tol = _doc().ModelAbsoluteTolerance

    # Use rhinoscriptsyntax command-based approach for patch
    # since RhinoCommon's Brep.CreatePatch has complex overloads
    curve_ids = params.get("curve_guids", [])
    if curve_ids:
        rs.UnselectAllObjects()
        for g in curve_ids:
            rs.SelectObject(_guid(g))
        rs.Command("_-Patch _Enter", False)
        rs.UnselectAllObjects()
        # Find newly created surface
        last_obj = rs.LastCreatedObjects()
        if last_obj:
            _redraw()
            return {"guids": [str(g) for g in last_obj]}

    raise ValueError("Patch creation failed.")


# -- Transforms --------------------------------------------------------------

def handle_move(params):
    vec = _to_vector3d(params["translation"])
    xform = rg.Transform.Translation(vec)
    count = 0
    for g in params["guids"]:
        guid = _guid(g)
        if _doc().Objects.Transform(guid, xform, True):
            count += 1
    _redraw()
    return {"moved": count}


def handle_rotate(params):
    angle = math.radians(params["angle_degrees"])
    axis = _to_vector3d(params.get("axis", [0, 0, 1]))
    center = _to_point3d(params.get("center", [0, 0, 0]))
    xform = rg.Transform.Rotation(angle, axis, center)
    count = 0
    for g in params["guids"]:
        if _doc().Objects.Transform(_guid(g), xform, True):
            count += 1
    _redraw()
    return {"rotated": count}


def handle_scale(params):
    factor = params["factor"]
    center = _to_point3d(params.get("center", [0, 0, 0]))
    xform = rg.Transform.Scale(center, factor)
    count = 0
    for g in params["guids"]:
        if _doc().Objects.Transform(_guid(g), xform, True):
            count += 1
    _redraw()
    return {"scaled": count}


def handle_scale_non_uniform(params):
    """Scale non-uniformly with separate X, Y, Z factors."""
    center = _to_point3d(params.get("center", [0, 0, 0]))
    plane = rg.Plane(center, rg.Vector3d.ZAxis)
    fx = params.get("factor_x", 1.0)
    fy = params.get("factor_y", 1.0)
    fz = params.get("factor_z", 1.0)
    xform = rg.Transform.Scale(plane, fx, fy, fz)
    count = 0
    for g in params["guids"]:
        if _doc().Objects.Transform(_guid(g), xform, True):
            count += 1
    _redraw()
    return {"scaled": count}


def handle_mirror(params):
    origin = _to_point3d(params.get("plane_origin", [0, 0, 0]))
    normal = _to_vector3d(params.get("plane_normal", [1, 0, 0]))
    plane = rg.Plane(origin, normal)
    xform = rg.Transform.Mirror(plane)
    new_guids = []
    for g in params["guids"]:
        guid = _guid(g)
        obj = _doc().Objects.FindId(guid)
        if obj:
            new_geo = obj.Geometry.Duplicate()
            new_geo.Transform(xform)
            new_id = _doc().Objects.Add(new_geo, obj.Attributes)
            new_guids.append(_guid_str(new_id))
    _redraw()
    return {"guids": new_guids}


def handle_copy(params):
    vec = _to_vector3d(params.get("translation", [0, 0, 0]))
    xform = rg.Transform.Translation(vec)
    new_guids = []
    for g in params["guids"]:
        guid = _guid(g)
        obj = _doc().Objects.FindId(guid)
        if obj:
            new_geo = obj.Geometry.Duplicate()
            new_geo.Transform(xform)
            new_id = _doc().Objects.Add(new_geo, obj.Attributes)
            new_guids.append(_guid_str(new_id))
    _redraw()
    return {"guids": new_guids}


def handle_array_linear(params):
    """Create a linear array of objects."""
    direction = _to_vector3d(params["direction"])
    count = params["count"]
    spacing = params.get("spacing", 1.0)
    new_guids = []
    for i in range(1, count):
        vec = rg.Vector3d(direction)
        vec.Unitize()
        vec = vec * (spacing * i)
        xform = rg.Transform.Translation(vec)
        for g in params["guids"]:
            obj = _doc().Objects.FindId(_guid(g))
            if obj:
                new_geo = obj.Geometry.Duplicate()
                new_geo.Transform(xform)
                new_id = _doc().Objects.Add(new_geo, obj.Attributes)
                new_guids.append(_guid_str(new_id))
    _redraw()
    return {"guids": new_guids, "total_copies": len(new_guids)}


def handle_array_polar(params):
    """Create a polar (circular) array of objects."""
    center = _to_point3d(params.get("center", [0, 0, 0]))
    axis = _to_vector3d(params.get("axis", [0, 0, 1]))
    count = params["count"]
    total_angle = params.get("total_angle", 360.0)
    angle_step = math.radians(total_angle / count)
    new_guids = []
    for i in range(1, count):
        angle = angle_step * i
        xform = rg.Transform.Rotation(angle, axis, center)
        for g in params["guids"]:
            obj = _doc().Objects.FindId(_guid(g))
            if obj:
                new_geo = obj.Geometry.Duplicate()
                new_geo.Transform(xform)
                new_id = _doc().Objects.Add(new_geo, obj.Attributes)
                new_guids.append(_guid_str(new_id))
    _redraw()
    return {"guids": new_guids, "total_copies": len(new_guids)}


# -- Booleans ----------------------------------------------------------------

def handle_boolean_union(params):
    a = _get_brep(params["guid_a"])
    b = _get_brep(params["guid_b"])
    result = rg.Brep.CreateBooleanUnion([a, b], 0.001)
    if not result or len(result) == 0:
        raise ValueError("Boolean union failed -- solids may not overlap.")
    guids = []
    for brep in result:
        guids.append(_guid_str(_doc().Objects.AddBrep(brep)))
    if params.get("delete_input", True):
        _doc().Objects.Delete(_guid(params["guid_a"]), True)
        _doc().Objects.Delete(_guid(params["guid_b"]), True)
    _redraw()
    return {"guids": guids}


def handle_boolean_difference(params):
    a = _get_brep(params["guid_a"])
    b = _get_brep(params["guid_b"])
    result = rg.Brep.CreateBooleanDifference(a, b, 0.001)
    if not result or len(result) == 0:
        raise ValueError("Boolean difference failed -- solids may not overlap correctly.")
    guids = []
    for brep in result:
        guids.append(_guid_str(_doc().Objects.AddBrep(brep)))
    if params.get("delete_input", True):
        _doc().Objects.Delete(_guid(params["guid_a"]), True)
        _doc().Objects.Delete(_guid(params["guid_b"]), True)
    _redraw()
    return {"guids": guids}


def handle_boolean_intersection(params):
    a = _get_brep(params["guid_a"])
    b = _get_brep(params["guid_b"])
    result = rg.Brep.CreateBooleanIntersection(a, b, 0.001)
    if not result or len(result) == 0:
        raise ValueError("Boolean intersection failed -- solids may not overlap.")
    guids = []
    for brep in result:
        guids.append(_guid_str(_doc().Objects.AddBrep(brep)))
    if params.get("delete_input", True):
        _doc().Objects.Delete(_guid(params["guid_a"]), True)
        _doc().Objects.Delete(_guid(params["guid_b"]), True)
    _redraw()
    return {"guids": guids}


# -- Modification ------------------------------------------------------------

def handle_delete(params):
    count = 0
    for g in params["guids"]:
        if _doc().Objects.Delete(_guid(g), True):
            count += 1
    _redraw()
    return {"deleted": count}


def handle_set_color(params):
    color = _to_color(params["color"])
    count = 0
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.ObjectColor = color
            attr.ColorSource = rdo.ObjectColorSource.ColorFromObject
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    _redraw()
    return {"colored": count}


def handle_set_material(params):
    """Assign a material by name to objects."""
    mat_name = params["material_name"]
    mat_idx = -1
    for i in range(_doc().Materials.Count):
        if _doc().Materials[i].Name == mat_name:
            mat_idx = i
            break
    if mat_idx < 0:
        raise ValueError("Material not found: " + mat_name)
    count = 0
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.MaterialIndex = mat_idx
            attr.MaterialSource = rdo.ObjectMaterialSource.MaterialFromObject
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    _redraw()
    return {"assigned": count}


def handle_set_name(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    attr = obj.Attributes.Duplicate()
    attr.Name = params["name"]
    _doc().Objects.ModifyAttributes(obj, attr, True)
    return {"ok": True, "name": params["name"]}


def handle_set_layer(params):
    layer_idx = _find_layer_index(params["layer"])
    if layer_idx < 0:
        raise ValueError("Layer not found: " + params["layer"])
    count = 0
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.LayerIndex = layer_idx
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    return {"moved_to_layer": count}


def handle_group(params):
    idx = _doc().Groups.Add()
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.AddToGroup(idx)
            _doc().Objects.ModifyAttributes(obj, attr, True)
    if params.get("group_name"):
        _doc().Groups.ChangeGroupName(idx, params["group_name"])
    return {"group_index": idx}


def handle_ungroup(params):
    """Ungroup objects by group name."""
    group_name = params["group_name"]
    group_idx = _doc().Groups.Find(group_name, True)
    if group_idx < 0:
        raise ValueError("Group not found: " + group_name)
    members = _doc().Groups.GroupMembers(group_idx)
    count = 0
    if members:
        for obj in members:
            attr = obj.Attributes.Duplicate()
            attr.RemoveFromGroup(group_idx)
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    _doc().Groups.Delete(group_idx)
    return {"ungrouped": count}


def handle_join(params):
    curves = []
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj and isinstance(obj.Geometry, rg.Curve):
            curves.append(obj.Geometry)
    if len(curves) < 2:
        raise ValueError("Need at least 2 curves to join.")
    joined = rg.Curve.JoinCurves(curves, 0.001)
    guids = []
    for c in joined:
        guids.append(_guid_str(_doc().Objects.AddCurve(c)))
    for g in params["guids"]:
        _doc().Objects.Delete(_guid(g), True)
    _redraw()
    return {"guids": guids}


def handle_explode(params):
    new_guids = []
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            geo = obj.Geometry
            if isinstance(geo, rg.Brep):
                for face in geo.Faces:
                    face_brep = face.DuplicateFace(True)
                    new_guids.append(_guid_str(_doc().Objects.AddBrep(face_brep)))
            elif isinstance(geo, rg.Curve) and hasattr(geo, "Explode"):
                pieces = geo.Explode()
                if pieces:
                    for piece in pieces:
                        new_guids.append(_guid_str(_doc().Objects.AddCurve(piece)))
            _doc().Objects.Delete(_guid(g), True)
    _redraw()
    return {"guids": new_guids}


def handle_trim(params):
    """Trim a curve using a cutting object."""
    curve = _get_curve(params["curve_guid"])
    cutter_guid = params["cutter_guid"]
    cutter_geo = _get_geometry(cutter_guid)
    side = params.get("side", 0)  # 0 = keep first segment

    # Find intersection parameters
    if isinstance(cutter_geo, rg.Curve):
        events = rg.Intersect.Intersection.CurveCurve(
            curve, cutter_geo, 0.001, 0.001)
    elif isinstance(cutter_geo, (rg.Brep, rg.Surface)):
        events = rg.Intersect.Intersection.CurveBrep(
            curve, cutter_geo if isinstance(cutter_geo, rg.Brep) else cutter_geo.ToBrep(),
            0.001)
    else:
        raise ValueError("Cutter must be a curve, surface, or brep.")

    if not events or (hasattr(events, 'Count') and events.Count == 0):
        raise ValueError("No intersection found between curve and cutter.")

    # Get trim parameters
    trim_params = []
    if hasattr(events, '__iter__'):
        for ev in events:
            if hasattr(ev, 'ParameterA'):
                trim_params.append(ev.ParameterA)
    elif hasattr(events, 'Count'):  # CurveBrep returns tuple
        for i in range(events[0].Count if isinstance(events, tuple) else events.Count):
            ev = events[0][i] if isinstance(events, tuple) else events[i]
            if hasattr(ev, 'ParameterA'):
                trim_params.append(ev.ParameterA)

    if not trim_params:
        raise ValueError("No intersection parameters found.")

    trim_params.sort()
    parts = curve.Split(trim_params)
    if not parts or len(parts) == 0:
        raise ValueError("Trim failed -- could not split curve.")

    # Keep the requested side
    guids = []
    for i, part in enumerate(parts):
        if i != side:
            g = _doc().Objects.AddCurve(part)
            guids.append(_guid_str(g))

    _doc().Objects.Delete(_guid(params["curve_guid"]), True)
    _redraw()
    return {"guids": guids}


def handle_split(params):
    """Split a curve at intersection with a cutter."""
    curve = _get_curve(params["curve_guid"])
    cutter_guid = params["cutter_guid"]
    cutter_geo = _get_geometry(cutter_guid)

    if isinstance(cutter_geo, rg.Curve):
        events = rg.Intersect.Intersection.CurveCurve(
            curve, cutter_geo, 0.001, 0.001)
        split_params = []
        if events:
            for ev in events:
                split_params.append(ev.ParameterA)
    elif isinstance(cutter_geo, (rg.Brep, rg.Surface)):
        brep = cutter_geo if isinstance(cutter_geo, rg.Brep) else cutter_geo.ToBrep()
        result = rg.Intersect.Intersection.CurveBrep(curve, brep, 0.001)
        split_params = []
        if result and len(result) >= 3 and result[1]:
            for t in result[1]:
                split_params.append(t)
    else:
        raise ValueError("Cutter must be a curve, surface, or brep.")

    if not split_params:
        raise ValueError("No intersection found -- cannot split.")

    parts = curve.Split(split_params)
    if not parts:
        raise ValueError("Split failed.")

    guids = []
    for part in parts:
        g = _doc().Objects.AddCurve(part)
        guids.append(_guid_str(g))

    _doc().Objects.Delete(_guid(params["curve_guid"]), True)
    _redraw()
    return {"guids": guids, "pieces": len(guids)}


def handle_offset_curve(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None or not isinstance(obj.Geometry, rg.Curve):
        raise ValueError("Curve not found: " + params["guid"])
    normal = _to_vector3d(params.get("plane_normal", [0, 0, 1]))
    plane = rg.Plane(rg.Point3d.Origin, normal)
    offsets = obj.Geometry.Offset(plane, params["distance"], 0.001, rg.CurveOffsetCornerStyle.Sharp)
    guids = []
    if offsets:
        for c in offsets:
            guids.append(_guid_str(_doc().Objects.AddCurve(c)))
    _redraw()
    return {"guids": guids}


def handle_offset_surface(params):
    """Offset a surface or brep by a distance."""
    brep = _get_brep(params["guid"])
    distance = params["distance"]
    solid = params.get("solid", False)
    tol = _doc().ModelAbsoluteTolerance

    offset_breps = rg.Brep.CreateOffsetBrep(brep, distance, solid, True, tol)
    if not offset_breps or (hasattr(offset_breps, '__len__') and len(offset_breps) == 0):
        raise ValueError("Offset surface failed.")

    guids = []
    result = offset_breps[0] if isinstance(offset_breps, tuple) else offset_breps
    if hasattr(result, '__iter__'):
        for b in result:
            g = _doc().Objects.AddBrep(b)
            guids.append(_guid_str(g))
    else:
        g = _doc().Objects.AddBrep(result)
        guids.append(_guid_str(g))

    _redraw()
    return {"guids": guids}


def handle_fillet_edge(params):
    """Apply fillet to edges of a brep/solid."""
    brep = _get_brep(params["guid"])
    edge_indices = params["edge_indices"]
    radius = params["radius"]

    fillet_breps = rg.Brep.CreateFilletEdges(
        brep, edge_indices,
        [radius] * len(edge_indices),
        [radius] * len(edge_indices),
        rg.BlendType.Fillet, rg.RailType.DistanceFromEdge,
        _doc().ModelAbsoluteTolerance)

    if not fillet_breps or len(fillet_breps) == 0:
        raise ValueError("Fillet edge failed -- check edge indices and radius.")

    _doc().Objects.Delete(_guid(params["guid"]), True)
    guids = []
    for b in fillet_breps:
        g = _doc().Objects.AddBrep(b)
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_chamfer_edge(params):
    """Apply chamfer to edges of a brep/solid."""
    brep = _get_brep(params["guid"])
    edge_indices = params["edge_indices"]
    distance = params["distance"]

    chamfer_breps = rg.Brep.CreateChamferEdges(
        brep, edge_indices,
        [distance] * len(edge_indices),
        [distance] * len(edge_indices),
        _doc().ModelAbsoluteTolerance)

    if not chamfer_breps or len(chamfer_breps) == 0:
        raise ValueError("Chamfer edge failed -- check edge indices and distance.")

    _doc().Objects.Delete(_guid(params["guid"]), True)
    guids = []
    for b in chamfer_breps:
        g = _doc().Objects.AddBrep(b)
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_fillet_curves(params):
    """Create a fillet arc between two curves."""
    curve1 = _get_curve(params["curve1_guid"])
    curve2 = _get_curve(params["curve2_guid"])
    radius = params["radius"]
    join = params.get("join", False)
    tol = _doc().ModelAbsoluteTolerance

    # Use the mid-point of each curve as the pick point
    t1_mid = (curve1.Domain.Min + curve1.Domain.Max) / 2.0
    t2_mid = (curve2.Domain.Min + curve2.Domain.Max) / 2.0
    pt1 = curve1.PointAt(t1_mid)
    pt2 = curve2.PointAt(t2_mid)

    arc = rg.Curve.CreateFilletCurves(curve1, pt1, curve2, pt2, radius, join, True, True, tol, tol)
    if not arc or len(arc) == 0:
        raise ValueError("Fillet curves failed.")

    guids = []
    for c in arc:
        g = _doc().Objects.AddCurve(c)
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_cap_planar_holes(params):
    brep = _get_brep(params["guid"])
    capped = brep.CapPlanarHoles(0.001)
    if capped is None:
        raise ValueError("No planar holes to cap.")
    _doc().Objects.Delete(_guid(params["guid"]), True)
    guid = _doc().Objects.AddBrep(capped)
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_extend_curve(params):
    """Extend a curve by a given length or to a boundary."""
    curve = _get_curve(params["curve_guid"])
    length = params.get("length", 1.0)
    side = params.get("side", "both")  # "start", "end", "both"
    style = getattr(rg.CurveExtensionStyle, params.get("style", "Line"), rg.CurveExtensionStyle.Line)

    extended = curve
    if side in ("start", "both"):
        extended = extended.Extend(rg.CurveEnd.Start, style, rg.Point3d(
            extended.PointAtStart.X - length, extended.PointAtStart.Y, extended.PointAtStart.Z))
        if extended is None:
            extended = curve.Extend(rg.CurveEnd.Start, length, style)
    if side in ("end", "both"):
        ext = extended or curve
        extended = ext.Extend(rg.CurveEnd.End, length, style)

    if extended is None:
        raise ValueError("Curve extension failed.")

    _doc().Objects.Delete(_guid(params["curve_guid"]), True)
    guid = _doc().Objects.AddCurve(extended)
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_rebuild_curve(params):
    """Rebuild a curve with a new point count and degree."""
    curve = _get_curve(params["curve_guid"])
    point_count = params.get("point_count", 10)
    degree = params.get("degree", 3)
    nurbs = curve.Rebuild(point_count, degree, True)
    if nurbs is None:
        raise ValueError("Rebuild curve failed.")
    _doc().Objects.Delete(_guid(params["curve_guid"]), True)
    guid = _doc().Objects.AddCurve(nurbs)
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_project_to_surface(params):
    """Project curves onto a brep/surface."""
    curve_guids = params["curve_guids"]
    target_guid = params["target_guid"]
    direction = _to_vector3d(params.get("direction", [0, 0, -1]))

    curves = [_get_curve(g) for g in curve_guids]
    brep = _get_brep(target_guid)
    tol = _doc().ModelAbsoluteTolerance

    projected = rg.Curve.ProjectToBrep(curves, [brep], direction, tol)
    if not projected or len(projected) == 0:
        raise ValueError("Projection failed -- curves may not intersect the surface in the given direction.")

    guids = []
    for c in projected:
        g = _doc().Objects.AddCurve(c)
        guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_duplicate_edge(params):
    """Duplicate the edges of a brep."""
    brep = _get_brep(params["guid"])
    edge_indices = params.get("edge_indices")
    guids = []
    if edge_indices:
        for i in edge_indices:
            if i < brep.Edges.Count:
                curve = brep.Edges[i].DuplicateCurve()
                g = _doc().Objects.AddCurve(curve)
                guids.append(_guid_str(g))
    else:
        for edge in brep.Edges:
            curve = edge.DuplicateCurve()
            g = _doc().Objects.AddCurve(curve)
            guids.append(_guid_str(g))
    _redraw()
    return {"guids": guids}


def handle_duplicate_border(params):
    """Duplicate the border curves of a surface/brep/mesh."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    geo = obj.Geometry
    guids = []
    if isinstance(geo, rg.Brep):
        naked = geo.DuplicateNakedEdgeCurves(True, False)
        if naked:
            for c in naked:
                g = _doc().Objects.AddCurve(c)
                guids.append(_guid_str(g))
    elif isinstance(geo, rg.Mesh):
        polylines = geo.GetNakedEdges()
        if polylines:
            for pl in polylines:
                g = _doc().Objects.AddPolyline(pl)
                guids.append(_guid_str(g))
    else:
        raise ValueError("Object must be a brep or mesh for border duplication.")
    _redraw()
    return {"guids": guids}


# -- Blocks / Instances -------------------------------------------------------

def handle_create_block(params):
    """Create a block definition from existing objects."""
    name = params["name"]
    guids = [_guid(g) for g in params["guids"]]
    base_pt = _to_point3d(params.get("base_point", [0, 0, 0]))
    objects = []
    for g in guids:
        obj = _doc().Objects.FindId(g)
        if obj:
            objects.append(obj.Id)
    if not objects:
        raise ValueError("No valid objects found for block creation.")

    result = _doc().InstanceDefinitions.Add(name, "", base_pt, objects)
    if result < 0:
        raise ValueError("Failed to create block definition: " + name)
    # Delete originals if requested
    if params.get("delete_originals", True):
        for g in guids:
            _doc().Objects.Delete(g, True)
    _redraw()
    return {"block_name": name, "definition_index": result}


def handle_insert_block(params):
    """Insert a block instance."""
    name = params["name"]
    insertion_pt = _to_point3d(params.get("insertion_point", [0, 0, 0]))
    scale_factor = params.get("scale", 1.0)
    rotation = math.radians(params.get("rotation", 0.0))

    idef_idx = _doc().InstanceDefinitions.Find(name)
    if idef_idx is None:
        raise ValueError("Block definition not found: " + name)

    xform = rg.Transform.Translation(rg.Vector3d(insertion_pt))
    if scale_factor != 1.0:
        xform = xform * rg.Transform.Scale(rg.Point3d.Origin, scale_factor)
    if rotation != 0:
        xform = xform * rg.Transform.Rotation(rotation, rg.Vector3d.ZAxis, rg.Point3d.Origin)

    guid = _doc().Objects.AddInstanceObject(idef_idx.Index, xform)
    _set_obj_attributes(guid, params.get("layer"), params.get("name"))
    _redraw()
    return {"guid": _guid_str(guid)}


def handle_list_blocks(params):
    """List all block definitions."""
    blocks = []
    for idef in _doc().InstanceDefinitions:
        if not idef.IsDeleted:
            blocks.append({
                "name": idef.Name,
                "index": idef.Index,
                "description": idef.Description or "",
                "object_count": idef.ObjectCount,
                "in_use_count": idef.UseCount(0),
            })
    return {"blocks": blocks}


def handle_explode_block(params):
    """Explode a block instance into its constituent objects."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    if not isinstance(obj, rdo.InstanceObject):
        raise ValueError("Object is not a block instance.")

    pieces = obj.Explode()
    guids = []
    if pieces:
        for piece_geo, piece_attr in pieces:
            new_id = _doc().Objects.Add(piece_geo, piece_attr)
            guids.append(_guid_str(new_id))

    _doc().Objects.Delete(_guid(params["guid"]), True)
    _redraw()
    return {"guids": guids}


# -- User Text / Attributes ---------------------------------------------------

def handle_set_user_text(params):
    """Set user text key/value pair(s) on objects."""
    key = params["key"]
    value = params["value"]
    count = 0
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.SetUserString(key, value)
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    return {"updated": count}


def handle_get_user_text(params):
    """Get user text from an object."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    attr = obj.Attributes
    key = params.get("key")
    if key:
        value = attr.GetUserString(key)
        return {"key": key, "value": value}
    else:
        user_strings = attr.GetUserStrings()
        result = {}
        if user_strings:
            for k in user_strings.AllKeys:
                result[k] = user_strings.Get(k)
        return {"user_text": result}


# -- Layers -------------------------------------------------------------------

def handle_list_layers(params):
    layers = []
    for layer in _doc().Layers:
        if not layer.IsDeleted:
            obj_count = 0
            for o in _doc().Objects:
                if not o.IsDeleted and o.Attributes.LayerIndex == layer.Index:
                    obj_count += 1
            layers.append({
                "index": layer.Index,
                "name": layer.FullPath,
                "color": [layer.Color.R, layer.Color.G, layer.Color.B],
                "visible": layer.IsVisible,
                "locked": layer.IsLocked,
                "object_count": obj_count,
                "current": layer.Index == _doc().Layers.CurrentLayerIndex,
            })
    return {"layers": layers}


def handle_create_layer(params):
    layer = Rhino.DocObjects.Layer()
    layer.Name = params["name"]
    if params.get("color"):
        layer.Color = _to_color(params["color"])
    if params.get("parent"):
        parent_idx = _find_layer_index(params["parent"])
        if parent_idx >= 0:
            layer.ParentLayerId = _doc().Layers[parent_idx].Id
    idx = _doc().Layers.Add(layer)
    if idx < 0:
        raise ValueError("Failed to create layer: " + params["name"])
    return {"index": idx, "name": params["name"]}


def handle_delete_layer(params):
    idx = _find_layer_index(params["name"])
    if idx < 0:
        raise ValueError("Layer not found: " + params["name"])
    if _doc().Layers.Delete(idx, True):
        return {"deleted": params["name"]}
    raise ValueError("Cannot delete layer -- it may be the only or current layer.")


def handle_set_layer_color(params):
    idx = _find_layer_index(params["name"])
    if idx < 0:
        raise ValueError("Layer not found: " + params["name"])
    layer = _doc().Layers[idx]
    layer.Color = _to_color(params["color"])
    _doc().Layers.Modify(layer, idx, True)
    _redraw()
    return {"ok": True}


def handle_set_layer_visibility(params):
    idx = _find_layer_index(params["name"])
    if idx < 0:
        raise ValueError("Layer not found: " + params["name"])
    layer = _doc().Layers[idx]
    layer.IsVisible = params["visible"]
    _doc().Layers.Modify(layer, idx, True)
    _redraw()
    return {"ok": True, "visible": params["visible"]}


def handle_set_current_layer(params):
    idx = _find_layer_index(params["name"])
    if idx < 0:
        raise ValueError("Layer not found: " + params["name"])
    _doc().Layers.SetCurrentLayerIndex(idx, True)
    return {"ok": True, "current_layer": params["name"]}


# -- Materials ----------------------------------------------------------------

def handle_list_materials(params):
    materials = []
    for i in range(_doc().Materials.Count):
        mat = _doc().Materials[i]
        if not mat.IsDeleted:
            materials.append({
                "index": i,
                "name": mat.Name,
                "diffuse": [mat.DiffuseColor.R, mat.DiffuseColor.G, mat.DiffuseColor.B],
                "transparency": mat.Transparency,
                "reflectivity": mat.Reflectivity,
            })
    return {"materials": materials}


def handle_create_material(params):
    idx = _doc().Materials.Add()
    mat = _doc().Materials[idx]
    mat.Name = params["name"]
    if params.get("diffuse_color"):
        mat.DiffuseColor = _to_color(params["diffuse_color"])
    mat.Transparency = params.get("transparency", 0)
    mat.Reflectivity = params.get("reflectivity", 0)
    _doc().Materials.Modify(mat, idx, True)
    return {"index": idx, "name": params["name"]}


def handle_assign_material(params):
    mat_idx = -1
    for i in range(_doc().Materials.Count):
        if _doc().Materials[i].Name == params["material_name"]:
            mat_idx = i
            break
    if mat_idx < 0:
        raise ValueError("Material not found: " + params["material_name"])
    count = 0
    for g in params["guids"]:
        obj = _doc().Objects.FindId(_guid(g))
        if obj:
            attr = obj.Attributes.Duplicate()
            attr.MaterialIndex = mat_idx
            attr.MaterialSource = rdo.ObjectMaterialSource.MaterialFromObject
            _doc().Objects.ModifyAttributes(obj, attr, True)
            count += 1
    _redraw()
    return {"assigned": count}


# -- Analysis -----------------------------------------------------------------

def handle_get_bounding_box(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    bb = obj.Geometry.GetBoundingBox(True)
    dims = [bb.Max.X - bb.Min.X, bb.Max.Y - bb.Min.Y, bb.Max.Z - bb.Min.Z]
    return {
        "min": [bb.Min.X, bb.Min.Y, bb.Min.Z],
        "max": [bb.Max.X, bb.Max.Y, bb.Max.Z],
        "dimensions": dims,
        "center": [(bb.Min.X + bb.Max.X) / 2, (bb.Min.Y + bb.Max.Y) / 2, (bb.Min.Z + bb.Max.Z) / 2],
    }


def handle_get_area(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    amp = rg.AreaMassProperties.Compute(obj.Geometry)
    if amp is None:
        raise ValueError("Cannot compute area for this object type.")
    return {"area": amp.Area, "centroid": [amp.Centroid.X, amp.Centroid.Y, amp.Centroid.Z]}


def handle_get_volume(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    vmp = rg.VolumeMassProperties.Compute(obj.Geometry)
    if vmp is None:
        raise ValueError("Cannot compute volume -- object may not be a closed solid.")
    return {"volume": vmp.Volume, "centroid": [vmp.Centroid.X, vmp.Centroid.Y, vmp.Centroid.Z]}


def handle_get_length(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    if not isinstance(obj.Geometry, rg.Curve):
        raise ValueError("Object is not a curve.")
    return {"length": obj.Geometry.GetLength()}


def handle_distance(params):
    obj_a = _doc().Objects.FindId(_guid(params["guid_a"]))
    obj_b = _doc().Objects.FindId(_guid(params["guid_b"]))
    if not obj_a or not obj_b:
        raise ValueError("One or both objects not found.")
    # Use proper minimum distance computation
    geo_a = obj_a.Geometry
    geo_b = obj_b.Geometry
    pt_a = geo_a.GetBoundingBox(True).Center
    pt_b = geo_b.GetBoundingBox(True).Center
    center_dist = pt_a.DistanceTo(pt_b)

    result = {"center_distance": center_dist}

    # Try to compute minimum distance for curves/breps
    try:
        if isinstance(geo_a, rg.Curve) and isinstance(geo_b, rg.Curve):
            events = rg.Intersect.Intersection.CurveCurve(geo_a, geo_b, 0.001, 0.001)
            if events and events.Count > 0:
                result["minimum_distance"] = 0.0
                result["intersections"] = events.Count
            else:
                # Approximate minimum distance
                result["minimum_distance"] = center_dist
        else:
            result["minimum_distance"] = center_dist
    except Exception:
        result["minimum_distance"] = center_dist

    return result


def handle_closest_point(params):
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    test_pt = _to_point3d(params["point"])
    geo = obj.Geometry
    if isinstance(geo, rg.Curve):
        success, t = geo.ClosestPoint(test_pt)
        if success:
            cp = geo.PointAt(t)
            return {"point": [cp.X, cp.Y, cp.Z], "distance": test_pt.DistanceTo(cp), "parameter": t}
    elif isinstance(geo, rg.Brep):
        cp = geo.ClosestPoint(test_pt)
        return {"point": [cp.X, cp.Y, cp.Z], "distance": test_pt.DistanceTo(cp)}
    elif isinstance(geo, rg.Mesh):
        cp = geo.ClosestPoint(test_pt)
        return {"point": [cp.X, cp.Y, cp.Z], "distance": test_pt.DistanceTo(cp)}
    raise ValueError("Closest point not supported for this geometry type.")


def handle_intersect(params):
    """Find intersection between two geometric objects."""
    geo_a = _get_geometry(params["guid_a"])
    geo_b = _get_geometry(params["guid_b"])
    tol = _doc().ModelAbsoluteTolerance

    result = {"intersections": []}

    if isinstance(geo_a, rg.Curve) and isinstance(geo_b, rg.Curve):
        events = rg.Intersect.Intersection.CurveCurve(geo_a, geo_b, tol, tol)
        if events:
            for ev in events:
                result["intersections"].append({
                    "point": [ev.PointA.X, ev.PointA.Y, ev.PointA.Z],
                    "parameter_a": ev.ParameterA,
                    "parameter_b": ev.ParameterB,
                    "is_overlap": ev.IsOverlap,
                })
    elif isinstance(geo_a, rg.Curve) and isinstance(geo_b, (rg.Brep, rg.Surface)):
        brep = geo_b if isinstance(geo_b, rg.Brep) else geo_b.ToBrep()
        out = rg.Intersect.Intersection.CurveBrep(geo_a, brep, tol)
        if out and out[0]:
            for ev in out[0]:
                result["intersections"].append({
                    "point": [ev.PointA.X, ev.PointA.Y, ev.PointA.Z],
                    "parameter_a": ev.ParameterA,
                })
    elif isinstance(geo_a, (rg.Brep, rg.Surface)) and isinstance(geo_b, (rg.Brep, rg.Surface)):
        brep_a = geo_a if isinstance(geo_a, rg.Brep) else geo_a.ToBrep()
        brep_b = geo_b if isinstance(geo_b, rg.Brep) else geo_b.ToBrep()
        success, curves, pts = rg.Intersect.Intersection.BrepBrep(brep_a, brep_b, tol)
        if success:
            result["intersection_curve_count"] = len(curves) if curves else 0
            result["intersection_point_count"] = len(pts) if pts else 0
            # Add intersection curves to document
            guids = []
            if curves:
                for c in curves:
                    g = _doc().Objects.AddCurve(c)
                    guids.append(_guid_str(g))
            result["curve_guids"] = guids

    result["count"] = len(result["intersections"])
    return result


def handle_get_curvature(params):
    """Get curvature information at a point on a curve or surface."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    geo = obj.Geometry
    t = params.get("parameter")

    if isinstance(geo, rg.Curve):
        if t is None:
            t = (geo.Domain.Min + geo.Domain.Max) / 2.0
        pt = geo.PointAt(t)
        tangent = geo.TangentAt(t)
        curvature = geo.CurvatureAt(t)
        kappa = curvature.Length if curvature else 0
        radius = 1.0 / kappa if kappa > 0 else float('inf')
        return {
            "point": [pt.X, pt.Y, pt.Z],
            "parameter": t,
            "tangent": [tangent.X, tangent.Y, tangent.Z],
            "curvature": kappa,
            "radius_of_curvature": radius,
        }
    elif isinstance(geo, (rg.Surface, rg.BrepFace)):
        u = params.get("u", 0.5)
        v = params.get("v", 0.5)
        srf = geo
        if isinstance(geo, rg.BrepFace):
            srf = geo.UnderlyingSurface()
        sc_result = srf.CurvatureAt(u, v)
        if sc_result:
            return {
                "u": u, "v": v,
                "gaussian": sc_result.Gaussian,
                "mean": sc_result.Mean,
                "kappa1": sc_result.Kappa(0),
                "kappa2": sc_result.Kappa(1),
            }
    raise ValueError("Curvature not available for this geometry type.")


def handle_is_point_on_surface(params):
    """Check if a point lies on a surface."""
    brep = _get_brep(params["guid"])
    pt = _to_point3d(params["point"])
    tol = params.get("tolerance", _doc().ModelAbsoluteTolerance)
    cp = brep.ClosestPoint(pt)
    dist = pt.DistanceTo(cp)
    return {"on_surface": dist <= tol, "distance": dist, "closest_point": [cp.X, cp.Y, cp.Z]}


def handle_is_point_in_solid(params):
    """Check if a point is inside a closed solid."""
    brep = _get_brep(params["guid"])
    if not brep.IsSolid:
        raise ValueError("Object is not a closed solid.")
    pt = _to_point3d(params["point"])
    result = brep.IsPointInside(pt, _doc().ModelAbsoluteTolerance, False)
    return {"inside": result, "point": [pt.X, pt.Y, pt.Z]}


# -- Diagnostics / Checks ----------------------------------------------------

def handle_check_objects(params):
    """Check objects for validity and common problems."""
    guids = params.get("guids")
    results = []

    objects_to_check = []
    if guids:
        for g in guids:
            obj = _doc().Objects.FindId(_guid(g))
            if obj:
                objects_to_check.append(obj)
    else:
        for obj in _doc().Objects:
            if not obj.IsDeleted:
                objects_to_check.append(obj)

    for obj in objects_to_check[:100]:  # Limit to 100 objects
        info = {
            "guid": _guid_str(obj.Id),
            "name": obj.Attributes.Name or "",
            "type": obj.Geometry.ObjectType.ToString(),
            "valid": obj.Geometry.IsValid,
        }
        if not obj.Geometry.IsValid:
            log = obj.Geometry.IsValidWithLog()
            if hasattr(log, '__len__') and len(log) > 1:
                info["validation_log"] = str(log[1])

        geo = obj.Geometry
        if isinstance(geo, rg.Brep):
            info["is_solid"] = geo.IsSolid
            info["is_manifold"] = geo.IsManifold
            # Check for naked edges
            naked = geo.DuplicateNakedEdgeCurves(True, False)
            info["naked_edge_count"] = len(naked) if naked else 0
        elif isinstance(geo, rg.Mesh):
            info["is_closed"] = geo.IsClosed
            info["degenerate_faces"] = 0
            # Check for degenerate faces
            for i in range(geo.Faces.Count):
                f = geo.Faces[i]
                if f.IsDegenerate(0.001) > 0:
                    info["degenerate_faces"] = info.get("degenerate_faces", 0) + 1

        results.append(info)

    bad_count = sum(1 for r in results if not r.get("valid", True))
    return {"checked": len(results), "bad_objects": bad_count, "objects": results}


def handle_get_naked_edges(params):
    """Get naked (unjoined) edges of a brep."""
    brep = _get_brep(params["guid"])
    naked = brep.DuplicateNakedEdgeCurves(True, False)
    guids = []
    edges = []
    if naked:
        for c in naked:
            g = _doc().Objects.AddCurve(c)
            guids.append(_guid_str(g))
            edges.append({
                "guid": _guid_str(g),
                "length": c.GetLength(),
                "start": [c.PointAtStart.X, c.PointAtStart.Y, c.PointAtStart.Z],
                "end": [c.PointAtEnd.X, c.PointAtEnd.Y, c.PointAtEnd.Z],
            })
    _redraw()
    return {"naked_edge_count": len(guids), "edges": edges, "guids": guids}


def handle_check_mesh(params):
    """Check mesh quality and report issues."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    geo = obj.Geometry
    if not isinstance(geo, rg.Mesh):
        raise ValueError("Object is not a mesh.")

    result = {
        "vertex_count": geo.Vertices.Count,
        "face_count": geo.Faces.Count,
        "is_closed": geo.IsClosed,
        "is_manifold": True,  # simplified
        "has_normals": geo.Normals.Count > 0,
        "disjoint_pieces": geo.DisjointMeshCount,
        "issues": [],
    }

    # Check for degenerate faces
    degen_count = 0
    for i in range(geo.Faces.Count):
        if geo.Faces[i].IsDegenerate(0.001) > 0:
            degen_count += 1
    if degen_count > 0:
        result["issues"].append("Degenerate faces: {}".format(degen_count))
        result["degenerate_face_count"] = degen_count

    if not geo.IsClosed:
        result["issues"].append("Mesh is not closed (has holes/naked edges)")
        naked = geo.GetNakedEdges()
        if naked:
            result["naked_edge_count"] = len(naked)

    if not geo.Normals.Count > 0:
        result["issues"].append("Mesh has no normals")

    result["issue_count"] = len(result["issues"])
    return result


def handle_repair_mesh(params):
    """Attempt to repair common mesh issues."""
    obj = _doc().Objects.FindId(_guid(params["guid"]))
    if obj is None:
        raise ValueError("Object not found: " + params["guid"])
    geo = obj.Geometry
    if not isinstance(geo, rg.Mesh):
        raise ValueError("Object is not a mesh.")

    mesh = geo.Duplicate()
    repairs = []

    # Remove degenerate faces
    before = mesh.Faces.Count
    mesh.Faces.RemoveZeroAreaFaces(0.001)
    after = mesh.Faces.Count
    if before != after:
        repairs.append("Removed {} degenerate faces".format(before - after))

    # Unify normals
    mesh.UnifyNormals()
    repairs.append("Unified normals")

    # Recompute normals
    mesh.Normals.ComputeNormals()
    repairs.append("Recomputed normals")

    # Remove duplicate vertices
    before = mesh.Vertices.Count
    mesh.Vertices.CombineIdentical(True, True)
    mesh.Compact()
    after = mesh.Vertices.Count
    if before != after:
        repairs.append("Removed {} duplicate vertices".format(before - after))

    # Fill holes if requested
    if params.get("fill_holes", False):
        filled = rg.Mesh.CreateFromClosedPolyline(rg.Polyline())
        # Use command-based fill
        rs.UnselectAllObjects()
        rs.SelectObject(obj.Id)
        rs.Command("_-FillMeshHoles _Enter", False)
        rs.UnselectAllObjects()
        repairs.append("Attempted to fill holes")

    # Replace original
    _doc().Objects.Delete(obj.Id, True)
    new_guid = _doc().Objects.AddMesh(mesh)
    _redraw()
    return {"guid": _guid_str(new_guid), "repairs": repairs}


# -- View ---------------------------------------------------------------------

def handle_zoom_extents(params):
    view = _doc().Views.ActiveView
    if view:
        view.ActiveViewport.ZoomExtents()
        view.Redraw()
    return {"ok": True}


def handle_set_view(params):
    name = params["view_name"]
    name_lower = name.lower()
    # Use Rhino commands -- reliable across all Rhino versions
    standard_views = {
        "top": "_Top", "front": "_Front", "right": "_Right",
        "left": "_Left", "back": "_Back", "bottom": "_Bottom",
        "perspective": "_Perspective",
    }
    view_flag = standard_views.get(name_lower)
    if view_flag:
        rs.Command("_-SetView _World {}".format(view_flag), False)
    else:
        # Try as a named view
        rs.Command('_-SetView _Named "{}"'.format(name), False)
    # Zoom to fit
    view = _doc().Views.ActiveView
    if view:
        view.ActiveViewport.ZoomExtents()
        view.Redraw()
    return {"ok": True, "view": name}


def handle_capture_view(params):
    """Capture viewport as image. Returns file path and optionally base64 data."""
    view = _doc().Views.ActiveView
    if not view:
        raise ValueError("No active view.")
    w = params.get("width", 1920)
    h = params.get("height", 1080)
    filename = params.get("filename", "capture.png")
    if not os.path.isabs(filename):
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        filename = os.path.join(desktop, filename)

    bitmap = None
    # Try the direct API first
    try:
        bitmap = view.CaptureToBitmap(SysSize(w, h))
    except Exception:
        pass

    # Fallback: capture without explicit size
    if bitmap is None:
        try:
            bitmap = view.CaptureToBitmap()
        except Exception:
            pass

    # Fallback: use the Rhino command to capture to file directly
    if bitmap is None:
        rs.Command(
            '_-ViewCaptureToFile "{}" _Width={} _Height={} _Enter'.format(
                filename, w, h
            ),
            False,
        )
        if os.path.isfile(filename):
            result = {"filepath": filename, "width": w, "height": h}
            if params.get("include_base64", False):
                with open(filename, "rb") as f:
                    img_bytes = f.read()
                result["base64"] = base64.b64encode(img_bytes).decode("ascii")
                result["mime_type"] = "image/png"
            return result
        raise ValueError(
            "Failed to capture viewport. "
            "Make sure the viewport is visible and not minimized."
        )

    bitmap.Save(filename)
    result = {"filepath": filename, "width": w, "height": h}

    # Optionally include base64 data for AI vision
    if params.get("include_base64", False):
        ms = System.IO.MemoryStream()
        bitmap.Save(ms, System.Drawing.Imaging.ImageFormat.Png)
        img_bytes = bytes(bytearray(ms.ToArray()))
        result["base64"] = base64.b64encode(img_bytes).decode("ascii")
        result["mime_type"] = "image/png"
        ms.Dispose()

    bitmap.Dispose()
    return result


def handle_list_views(params):
    """List all viewports and named views."""
    views = []
    for view in _doc().Views:
        vp = view.ActiveViewport
        views.append({
            "name": vp.Name,
            "is_active": view == _doc().Views.ActiveView,
            "projection": "Perspective" if vp.IsPerspectiveProjection else "Parallel",
            "display_mode": vp.DisplayMode.EnglishName if vp.DisplayMode else "Unknown",
        })

    named_views = []
    for i in range(_doc().NamedViews.Count):
        nv = _doc().NamedViews[i]
        named_views.append({
            "name": nv.Name,
            "index": i,
        })

    return {"viewports": views, "named_views": named_views}


def handle_set_display_mode(params):
    """Set the display mode of the active viewport."""
    mode_name = params["mode"]
    view = _doc().Views.ActiveView
    if not view:
        raise ValueError("No active view.")

    # Find display mode by name
    modes = rd.DisplayModeDescription.GetDisplayModes()
    target = None
    for m in modes:
        if m.EnglishName.lower() == mode_name.lower() or m.LocalName.lower() == mode_name.lower():
            target = m
            break

    if target is None:
        available = [m.EnglishName for m in modes]
        raise ValueError("Display mode '{}' not found. Available: {}".format(mode_name, ", ".join(available)))

    view.ActiveViewport.DisplayMode = target
    view.Redraw()
    return {"ok": True, "display_mode": target.EnglishName}


# -- Export / Import ----------------------------------------------------------

def handle_export(params):
    filepath = params["filepath"]
    guids = params.get("guids")
    if guids:
        rs.UnselectAllObjects()
        for g in guids:
            rs.SelectObject(_guid(g))
        rs.Command('_-Export "' + filepath + '" _Enter', False)
        rs.UnselectAllObjects()
    else:
        rs.Command('_-SaveAs "' + filepath + '" _Enter', False)
    return {"filepath": filepath}


def handle_import_file(params):
    before = set(_guid_str(o.Id) for o in _doc().Objects if not o.IsDeleted)
    rs.Command('_-Import "' + params["filepath"] + '" _Enter', False)
    after = set(_guid_str(o.Id) for o in _doc().Objects if not o.IsDeleted)
    new_guids = list(after - before)
    _redraw()
    return {"guids": new_guids, "count": len(new_guids)}


# -- Grasshopper --------------------------------------------------------------

def handle_gh_run_script(params):
    try:
        import Grasshopper
    except ImportError:
        raise ValueError("Grasshopper is not loaded. Open Grasshopper first.")
    code = params["code"]
    output = {"stdout": "", "result": None}
    import io
    old_stdout = sys.stdout
    sys.stdout = buffer = io.StringIO()
    try:
        exec_globals = {
            "rs": rs, "Rhino": Rhino, "rg": rg, "sc": sc,
            "Grasshopper": Grasshopper,
        }
        if params.get("inputs"):
            exec_globals.update(params["inputs"])
        exec(code, exec_globals)
        output["result"] = exec_globals.get("result", exec_globals.get("a", None))
    except Exception as e:
        output["error"] = str(e)
    finally:
        output["stdout"] = buffer.getvalue()
        sys.stdout = old_stdout
    return output


def handle_gh_set_slider(params):
    try:
        import Grasshopper
        gh = Grasshopper.Instances.ActiveCanvas
        if not gh:
            raise ValueError("No active Grasshopper canvas.")
        doc = gh.Document
        for obj in doc.Objects:
            if hasattr(obj, "NickName") and obj.NickName == params["slider_name"]:
                if hasattr(obj, "Slider"):
                    obj.Slider.Value = params["value"]
                    obj.ExpireSolution(True)
                    return {"ok": True, "slider": params["slider_name"], "value": params["value"]}
        raise ValueError("Slider not found: " + params["slider_name"])
    except ImportError:
        raise ValueError("Grasshopper is not loaded.")


def handle_gh_get_outputs(params):
    try:
        import Grasshopper
        gh = Grasshopper.Instances.ActiveCanvas
        if not gh:
            raise ValueError("No active Grasshopper canvas.")
        doc = gh.Document
        outputs = {}
        for obj in doc.Objects:
            if hasattr(obj, "NickName") and hasattr(obj, "VolatileData"):
                data = obj.VolatileData
                if data.DataCount > 0:
                    values = []
                    for branch in data.Branches:
                        for item in branch:
                            values.append(str(item))
                    outputs[obj.NickName] = values
        return {"outputs": outputs}
    except ImportError:
        raise ValueError("Grasshopper is not loaded.")


# -- Code Execution -----------------------------------------------------------

def handle_run_python(params):
    import io
    old_stdout = sys.stdout
    sys.stdout = buffer = io.StringIO()
    output = {"stdout": "", "result": None, "error": None}
    try:
        exec_globals = {
            "rs": rs, "Rhino": Rhino, "rg": rg, "rdo": rdo,
            "sc": sc, "__name__": "__main__",
        }
        exec(params["code"], exec_globals)
        output["result"] = exec_globals.get("result", None)
    except Exception as e:
        output["error"] = str(e) + "\n" + traceback.format_exc()
    finally:
        output["stdout"] = buffer.getvalue()
        sys.stdout = old_stdout
    return output


def handle_run_rhinocommand(params):
    success = rs.Command(params["command"], False)
    _redraw()
    return {"success": success, "command": params["command"]}


# -- Undo / Redo --------------------------------------------------------------

def handle_undo(params):
    success = _doc().Undo()
    _redraw()
    return {"undone": success}


def handle_redo(params):
    success = _doc().Redo()
    _redraw()
    return {"redone": success}


# ==========================================================================
#  COMMAND DISPATCH TABLE
# ==========================================================================

HANDLERS = {
    # Scene / Document
    "scene_info": handle_scene_info,
    "get_objects": handle_get_objects,
    "get_object": handle_get_object,
    "select_objects": handle_select_objects,

    # Geometry Creation
    "create_point": handle_create_point,
    "create_points": handle_create_points,
    "create_line": handle_create_line,
    "create_polyline": handle_create_polyline,
    "create_curve": handle_create_curve,
    "create_circle": handle_create_circle,
    "create_arc": handle_create_arc,
    "create_ellipse": handle_create_ellipse,
    "create_rectangle": handle_create_rectangle,
    "create_sphere": handle_create_sphere,
    "create_box": handle_create_box,
    "create_cylinder": handle_create_cylinder,
    "create_cone": handle_create_cone,
    "create_torus": handle_create_torus,
    "create_extrusion": handle_create_extrusion,
    "create_pipe": handle_create_pipe,
    "create_surface_from_points": handle_create_surface_from_points,
    "create_mesh": handle_create_mesh,
    "create_text": handle_create_text,
    "create_text_object": handle_create_text_object,

    # Advanced Geometry Creation
    "create_loft": handle_create_loft,
    "create_sweep1": handle_create_sweep1,
    "create_sweep2": handle_create_sweep2,
    "create_revolve": handle_create_revolve,
    "create_planar_surface": handle_create_planar_surface,
    "create_patch": handle_create_patch,

    # Transforms
    "move": handle_move,
    "rotate": handle_rotate,
    "scale": handle_scale,
    "scale_non_uniform": handle_scale_non_uniform,
    "mirror": handle_mirror,
    "copy": handle_copy,
    "array_linear": handle_array_linear,
    "array_polar": handle_array_polar,

    # Booleans
    "boolean_union": handle_boolean_union,
    "boolean_difference": handle_boolean_difference,
    "boolean_intersection": handle_boolean_intersection,

    # Modification
    "delete": handle_delete,
    "set_color": handle_set_color,
    "set_material": handle_set_material,
    "set_name": handle_set_name,
    "set_layer": handle_set_layer,
    "group": handle_group,
    "ungroup": handle_ungroup,
    "join": handle_join,
    "explode": handle_explode,
    "trim": handle_trim,
    "split": handle_split,
    "offset_curve": handle_offset_curve,
    "offset_surface": handle_offset_surface,
    "fillet_edge": handle_fillet_edge,
    "chamfer_edge": handle_chamfer_edge,
    "fillet_curves": handle_fillet_curves,
    "cap_planar_holes": handle_cap_planar_holes,
    "extend_curve": handle_extend_curve,
    "rebuild_curve": handle_rebuild_curve,
    "project_to_surface": handle_project_to_surface,
    "duplicate_edge": handle_duplicate_edge,
    "duplicate_border": handle_duplicate_border,

    # Blocks / Instances
    "create_block": handle_create_block,
    "insert_block": handle_insert_block,
    "list_blocks": handle_list_blocks,
    "explode_block": handle_explode_block,

    # User Text
    "set_user_text": handle_set_user_text,
    "get_user_text": handle_get_user_text,

    # Layers
    "list_layers": handle_list_layers,
    "create_layer": handle_create_layer,
    "delete_layer": handle_delete_layer,
    "set_layer_color": handle_set_layer_color,
    "set_layer_visibility": handle_set_layer_visibility,
    "set_current_layer": handle_set_current_layer,

    # Materials
    "list_materials": handle_list_materials,
    "create_material": handle_create_material,
    "assign_material": handle_assign_material,

    # Analysis
    "get_bounding_box": handle_get_bounding_box,
    "get_area": handle_get_area,
    "get_volume": handle_get_volume,
    "get_length": handle_get_length,
    "distance": handle_distance,
    "closest_point": handle_closest_point,
    "intersect": handle_intersect,
    "get_curvature": handle_get_curvature,
    "is_point_on_surface": handle_is_point_on_surface,
    "is_point_in_solid": handle_is_point_in_solid,

    # Diagnostics
    "check_objects": handle_check_objects,
    "get_naked_edges": handle_get_naked_edges,
    "check_mesh": handle_check_mesh,
    "repair_mesh": handle_repair_mesh,

    # View
    "zoom_extents": handle_zoom_extents,
    "set_view": handle_set_view,
    "capture_view": handle_capture_view,
    "list_views": handle_list_views,
    "set_display_mode": handle_set_display_mode,

    # Export / Import
    "export": handle_export,
    "import_file": handle_import_file,

    # Grasshopper
    "gh_run_script": handle_gh_run_script,
    "gh_set_slider": handle_gh_set_slider,
    "gh_get_outputs": handle_gh_get_outputs,

    # Code Execution
    "run_python": handle_run_python,
    "run_rhinocommand": handle_run_rhinocommand,

    # Undo / Redo
    "undo": handle_undo,
    "redo": handle_redo,
}


# ==========================================================================
#  TCP SERVER
# ==========================================================================

def _handle_client(conn, addr):
    """Handle a single connected MCP server client."""
    print("[RhinoMCP Listener] Client connected: {}".format(addr))
    buffer = ""
    try:
        while _running:
            data = conn.recv(65536)
            if not data:
                break
            buffer += data.decode(ENCODING)

            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.strip()
                if not line:
                    continue

                response = _process_command(line)
                response_str = json.dumps(response, default=str) + "\n"
                conn.sendall(response_str.encode(ENCODING))
    except Exception as e:
        print("[RhinoMCP Listener] Client error: {}".format(e))
    finally:
        conn.close()
        print("[RhinoMCP Listener] Client disconnected: {}".format(addr))


def _process_command(raw_json):
    """Parse and dispatch a single command."""
    try:
        cmd = json.loads(raw_json)
    except json.JSONDecodeError as e:
        return {"id": "?", "ok": False, "error": "Invalid JSON: " + str(e)}

    cmd_id = cmd.get("id", "?")
    action = cmd.get("action", "")
    params = cmd.get("params", {})

    handler = HANDLERS.get(action)
    if handler is None:
        return {"id": cmd_id, "ok": False, "error": "Unknown action: " + action}

    try:
        result = _invoke_on_ui_thread(handler, params)
        return {"id": cmd_id, "ok": True, "result": result}
    except Exception as e:
        print("[RhinoMCP] ERROR in '{}': {}".format(action, e))
        traceback.print_exc()
        return {"id": cmd_id, "ok": False, "error": str(e)}


def _invoke_on_ui_thread(func, params):
    """
    Execute a handler function, marshalling to the UI thread.

    Some operations (e.g. viewport capture) MUST run on Rhino's UI thread.
    We use InvokeOnUiThread with a threading.Event to synchronize.
    """
    result_holder = [None]
    error_holder = [None]
    done_event = threading.Event()

    def _run():
        try:
            result_holder[0] = func(params)
        except Exception as ex:
            error_holder[0] = ex
        finally:
            done_event.set()

    try:
        Rhino.RhinoApp.InvokeOnUiThread(System.Action(_run))
    except Exception:
        # Fallback: direct execution (works for most operations)
        return func(params)

    done_event.wait(timeout=60)
    if not done_event.is_set():
        raise TimeoutError("UI thread handler timed out after 60 seconds.")
    if error_holder[0] is not None:
        raise error_holder[0]
    return result_holder[0]


def start_server():
    global _server_socket, _running, _rhino_doc
    _rhino_doc = Rhino.RhinoDoc.ActiveDoc

    if _running:
        print("[RhinoMCP Listener] Already running on {}:{}".format(HOST, PORT))
        return

    _server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _server_socket.settimeout(1.0)

    try:
        _server_socket.bind((HOST, PORT))
    except OSError as e:
        print("[RhinoMCP Listener] ERROR: Cannot bind to {}:{} -- {}".format(HOST, PORT, e))
        print("  Is another instance running? Try changing RHINO_MCP_PORT.")
        return

    _server_socket.listen(5)
    _running = True

    handler_count = len(HANDLERS)
    print("=" * 60)
    print("  RhinoMCP Listener v{}".format(VERSION))
    print("  Listening on {}:{}".format(HOST, PORT))
    print("  Registered handlers: {}".format(handler_count))
    print("  Ready for MCP connection (Claude, Cursor, etc.)")
    print("=" * 60)

    def _accept_loop():
        while _running:
            try:
                conn, addr = _server_socket.accept()
                client_thread = threading.Thread(target=_handle_client, args=(conn, addr))
                client_thread.daemon = True
                client_thread.start()
            except socket.timeout:
                continue
            except Exception as e:
                if _running:
                    print("[RhinoMCP Listener] Accept error: {}".format(e))

    accept_thread = threading.Thread(target=_accept_loop)
    accept_thread.daemon = True
    accept_thread.start()


def stop_server():
    """Stop the TCP listener server."""
    global _running, _server_socket
    _running = False
    if _server_socket:
        try:
            _server_socket.close()
        except Exception:
            pass
        _server_socket = None
    print("[RhinoMCP Listener] Stopped.")


# -- Auto-start when script is run -------------------------------------------

if __name__ == "__main__":
    start_server()
    print("\nTo stop the server, run: stop_server()")
