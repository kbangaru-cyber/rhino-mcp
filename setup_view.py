"""Quick helper: set Rhino viewport to Perspective + Shaded + Zoom Extents."""
import asyncio
import json


async def setup():
    r, w = await asyncio.open_connection("127.0.0.1", 9876)

    commands = [
        ("set_view", {"view_name": "Perspective"}),
        ("set_display_mode", {"mode": "Shaded"}),
        ("zoom_extents", {}),
        ("scene_info", {}),
    ]

    for action, params in commands:
        payload = json.dumps({"id": "v", "action": action, "params": params}) + "\n"
        w.write(payload.encode())
        await w.drain()
        raw = await r.readline()
        resp = json.loads(raw.decode().strip())

        if action == "scene_info":
            info = resp.get("result", {})
            print(f"Objects in scene : {info.get('object_count', '?')}")
            print(f"Document         : {info.get('filename', 'Untitled')}")
            print(f"Units            : {info.get('unit_system', '?')}")

    print("View set to: Perspective + Shaded + Zoom Extents")
    w.close()


asyncio.run(setup())
