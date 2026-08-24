"""
Tests for rhino_mcp -- can be run without Rhino.

These test the protocol, serialization, connection, and Pydantic model behavior.
For full integration testing, run with Rhino open and the listener active.
"""

import asyncio
import json
import socket
import threading
import time

import pytest

# -- Protocol tests ----------------------------------------------------------

from rhino_mcp.protocol import Command, Response, Actions


class TestProtocol:
    def test_command_serialize(self):
        cmd = Command(action="create_sphere", params={"center": [0, 0, 0], "radius": 5}, id="test123")
        raw = cmd.serialize()
        parsed = json.loads(raw.decode("utf-8").strip())
        assert parsed["id"] == "test123"
        assert parsed["action"] == "create_sphere"
        assert parsed["params"]["radius"] == 5

    def test_command_auto_id(self):
        cmd1 = Command(action="test")
        cmd2 = Command(action="test")
        assert cmd1.id != cmd2.id
        assert len(cmd1.id) == 12

    def test_command_default_params(self):
        cmd = Command(action="scene_info")
        raw = cmd.serialize()
        parsed = json.loads(raw.decode("utf-8").strip())
        assert parsed["params"] == {}

    def test_response_from_bytes_ok(self):
        raw = json.dumps({"id": "abc", "ok": True, "result": {"guid": "12345"}}).encode("utf-8")
        resp = Response.from_bytes(raw)
        assert resp.ok is True
        assert resp.result["guid"] == "12345"
        assert resp.error is None

    def test_response_from_bytes_error(self):
        raw = json.dumps({"id": "abc", "ok": False, "error": "Object not found"}).encode("utf-8")
        resp = Response.from_bytes(raw)
        assert resp.ok is False
        assert "not found" in resp.error

    def test_response_missing_ok_defaults_false(self):
        raw = json.dumps({"id": "abc"}).encode("utf-8")
        resp = Response.from_bytes(raw)
        assert resp.ok is False

    def test_actions_constants(self):
        """Verify key action constants exist."""
        assert Actions.CREATE_SPHERE == "create_sphere"
        assert Actions.BOOLEAN_UNION == "boolean_union"
        assert Actions.GH_RUN_SCRIPT == "gh_run_script"
        assert Actions.SCENE_INFO == "scene_info"
        assert Actions.CREATE_LOFT == "create_loft"
        assert Actions.CREATE_SWEEP1 == "create_sweep1"
        assert Actions.CREATE_SWEEP2 == "create_sweep2"
        assert Actions.CREATE_REVOLVE == "create_revolve"
        assert Actions.ARRAY_LINEAR == "array_linear"
        assert Actions.ARRAY_POLAR == "array_polar"
        assert Actions.TRIM == "trim"
        assert Actions.SPLIT == "split"
        assert Actions.CHECK_OBJECTS == "check_objects"
        assert Actions.GET_NAKED_EDGES == "get_naked_edges"
        assert Actions.CREATE_BLOCK == "create_block"
        assert Actions.SET_USER_TEXT == "set_user_text"
        assert Actions.SET_DISPLAY_MODE == "set_display_mode"
        assert Actions.FILLET_EDGE == "fillet_edge"
        assert Actions.CHAMFER_EDGE == "chamfer_edge"
        assert Actions.UNGROUP == "ungroup"
        assert Actions.SET_MATERIAL == "set_material"

    def test_actions_no_duplicates(self):
        """All action values should be unique."""
        values = [
            v for k, v in Actions.__dict__.items()
            if not k.startswith("_") and isinstance(v, str)
        ]
        assert len(values) == len(set(values)), "Duplicate action values found"


# -- Mock server for connection tests ----------------------------------------

def _start_mock_rhino(host="127.0.0.1", port=19876):
    """Start a mock Rhino listener that echoes commands back."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(1)
    server.settimeout(5.0)

    def _serve():
        try:
            conn, _ = server.accept()
            buffer = ""
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                buffer += data.decode("utf-8")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    cmd = json.loads(line.strip())
                    if cmd["action"] == "scene_info":
                        resp = {"id": cmd["id"], "ok": True, "result": {
                            "filename": "MockDoc",
                            "object_count": 0,
                            "unit_system": "Millimeters",
                        }}
                    elif cmd["action"] == "create_sphere":
                        resp = {"id": cmd["id"], "ok": True, "result": {"guid": "mock-guid-12345"}}
                    elif cmd["action"] == "create_loft":
                        resp = {"id": cmd["id"], "ok": True, "result": {"guids": ["mock-loft-1"]}}
                    elif cmd["action"] == "check_objects":
                        resp = {"id": cmd["id"], "ok": True, "result": {
                            "checked": 0, "bad_objects": 0, "objects": []
                        }}
                    elif cmd["action"] == "fail":
                        resp = {"id": cmd["id"], "ok": False, "error": "Intentional test failure"}
                    else:
                        resp = {"id": cmd["id"], "ok": True, "result": {
                            "action": cmd["action"], "echo": True
                        }}
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
            conn.close()
        except Exception:
            pass
        finally:
            server.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    time.sleep(0.2)
    return server


# -- Connection tests --------------------------------------------------------

from rhino_mcp.connection import RhinoConnection, RhinoConnectionError

MOCK_PORT = 19876


class TestConnection:
    @pytest.fixture(autouse=True)
    def setup_mock(self):
        _start_mock_rhino(port=MOCK_PORT)
        yield

    @pytest.mark.asyncio
    async def test_connect_and_ping(self):
        async with RhinoConnection(port=MOCK_PORT) as conn:
            assert conn.connected
            result = await conn.ping()
            assert result is True

    @pytest.mark.asyncio
    async def test_execute_create_sphere(self):
        async with RhinoConnection(port=MOCK_PORT) as conn:
            result = await conn.execute("create_sphere", {"center": [0, 0, 0], "radius": 5})
            assert result["guid"] == "mock-guid-12345"

    @pytest.mark.asyncio
    async def test_execute_error_response(self):
        async with RhinoConnection(port=MOCK_PORT) as conn:
            with pytest.raises(RuntimeError, match="Intentional test failure"):
                await conn.execute("fail")

    @pytest.mark.asyncio
    async def test_connect_failure(self):
        conn = RhinoConnection(port=19999)
        with pytest.raises(RhinoConnectionError):
            await conn.connect()

    @pytest.mark.asyncio
    async def test_execute_echo(self):
        async with RhinoConnection(port=MOCK_PORT) as conn:
            result = await conn.execute("some_action", {"key": "value"})
            assert result["echo"] is True
            assert result["action"] == "some_action"

    @pytest.mark.asyncio
    async def test_execute_new_actions(self):
        """Test that new v2 actions work with the mock server."""
        async with RhinoConnection(port=MOCK_PORT) as conn:
            result = await conn.execute("create_loft", {"curve_guids": ["a", "b"]})
            assert result["guids"] == ["mock-loft-1"]

            result = await conn.execute("check_objects", {})
            assert result["checked"] == 0


# -- Pydantic model tests ----------------------------------------------------

class TestInputModels:
    def test_point3d(self):
        from rhino_mcp.server import Point3d
        p = Point3d(x=1.0, y=2.0, z=3.0)
        assert p.to_list() == [1.0, 2.0, 3.0]

    def test_point3d_defaults(self):
        from rhino_mcp.server import Point3d
        p = Point3d()
        assert p.to_list() == [0.0, 0.0, 0.0]

    def test_color_validation(self):
        from rhino_mcp.server import Color
        c = Color(r=255, g=128, b=0)
        assert c.a == 255
        assert c.to_list() == [255, 128, 0, 255]

    def test_color_out_of_range(self):
        from rhino_mcp.server import Color
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            Color(r=300, g=0, b=0)

    def test_create_sphere_input(self):
        from rhino_mcp.server import CreateSphereInput, Point3d
        inp = CreateSphereInput(
            center=Point3d(x=1, y=2, z=3),
            radius=5.0,
            layer="MyLayer",
        )
        data = inp.model_dump(exclude_none=True)
        assert data["radius"] == 5.0
        assert data["layer"] == "MyLayer"

    def test_create_box_requires_dimensions(self):
        from rhino_mcp.server import CreateBoxInput
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            CreateBoxInput(width=10)  # missing depth and height

    def test_boolean_input(self):
        from rhino_mcp.server import BooleanInput
        inp = BooleanInput(guid_a="abc-123", guid_b="def-456")
        assert inp.delete_input is True

    def test_move_input(self):
        from rhino_mcp.server import MoveInput, Vector3d
        inp = MoveInput(
            guids=["a", "b"],
            translation=Vector3d(x=10, y=0, z=0),
        )
        assert len(inp.guids) == 2

    def test_create_loft_input(self):
        from rhino_mcp.server import CreateLoftInput
        inp = CreateLoftInput(
            curve_guids=["guid1", "guid2", "guid3"],
            loft_type="Normal",
        )
        assert len(inp.curve_guids) == 3
        assert inp.closed is False

    def test_create_loft_requires_min_curves(self):
        from rhino_mcp.server import CreateLoftInput
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            CreateLoftInput(curve_guids=["only_one"])

    def test_create_sweep1_input(self):
        from rhino_mcp.server import CreateSweep1Input
        inp = CreateSweep1Input(
            rail_guid="rail",
            section_guids=["section1"],
        )
        assert inp.rail_guid == "rail"

    def test_create_revolve_input(self):
        from rhino_mcp.server import CreateRevolveInput, Point3d
        inp = CreateRevolveInput(
            curve_guid="profile",
            axis_start=Point3d(x=0, y=0, z=0),
            axis_end=Point3d(x=0, y=0, z=10),
            end_angle=180.0,
        )
        assert inp.end_angle == 180.0

    def test_array_linear_input(self):
        from rhino_mcp.server import ArrayLinearInput, Vector3d
        inp = ArrayLinearInput(
            guids=["obj1"],
            direction=Vector3d(x=10, y=0, z=0),
            count=5,
            spacing=2.5,
        )
        assert inp.count == 5
        assert inp.spacing == 2.5

    def test_array_polar_input(self):
        from rhino_mcp.server import ArrayPolarInput
        inp = ArrayPolarInput(
            guids=["obj1"],
            count=8,
            total_angle=360.0,
        )
        assert inp.count == 8

    def test_trim_input(self):
        from rhino_mcp.server import TrimInput
        inp = TrimInput(
            curve_guid="curve1",
            cutter_guid="cutter1",
            side=0,
        )
        assert inp.side == 0

    def test_fillet_edge_input(self):
        from rhino_mcp.server import FilletEdgeInput
        inp = FilletEdgeInput(
            guid="solid1",
            edge_indices=[0, 1, 2],
            radius=0.5,
        )
        assert len(inp.edge_indices) == 3

    def test_chamfer_edge_input(self):
        from rhino_mcp.server import ChamferEdgeInput
        inp = ChamferEdgeInput(
            guid="solid1",
            edge_indices=[0],
            distance=1.0,
        )
        assert inp.distance == 1.0

    def test_create_block_input(self):
        from rhino_mcp.server import CreateBlockInput
        inp = CreateBlockInput(
            name="MyBlock",
            guids=["obj1", "obj2"],
        )
        assert inp.delete_originals is True

    def test_set_user_text_input(self):
        from rhino_mcp.server import SetUserTextInput
        inp = SetUserTextInput(
            guids=["obj1"],
            key="material",
            value="concrete",
        )
        assert inp.key == "material"

    def test_check_objects_input(self):
        from rhino_mcp.server import CheckObjectsInput
        inp = CheckObjectsInput()
        assert inp.guids is None

        inp2 = CheckObjectsInput(guids=["a", "b"])
        assert len(inp2.guids) == 2

    def test_set_display_mode_input(self):
        from rhino_mcp.server import SetDisplayModeInput
        inp = SetDisplayModeInput(mode="Rendered")
        assert inp.mode == "Rendered"

    def test_capture_view_input(self):
        from rhino_mcp.server import CaptureViewInput
        inp = CaptureViewInput(include_base64=True)
        assert inp.include_base64 is True
        assert inp.width == 1920
        assert inp.height == 1080

    def test_scale_non_uniform_input(self):
        from rhino_mcp.server import ScaleNonUniformInput
        inp = ScaleNonUniformInput(
            guids=["obj1"],
            factor_x=2.0,
            factor_y=1.0,
            factor_z=0.5,
        )
        assert inp.factor_x == 2.0

    def test_offset_surface_input(self):
        from rhino_mcp.server import OffsetSurfaceInput
        inp = OffsetSurfaceInput(guid="srf1", distance=1.5, solid=True)
        assert inp.solid is True

    def test_extra_fields_forbidden(self):
        from rhino_mcp.server import CreateSphereInput
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            CreateSphereInput(radius=5.0, unknown_field="bad")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
