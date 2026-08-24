"""Quick helper: zoom extents, set perspective, and list objects."""
import asyncio
import json


async def main():
    r, w = await asyncio.open_connection("127.0.0.1", 9876)

    # Set perspective view
    w.write((json.dumps({"id": "1", "action": "set_view", "params": {"view_name": "Perspective"}}) + "\n").encode())
    await w.drain()
    resp = json.loads((await r.readline()).decode().strip())
    print("set_view:", "ok" if resp.get("ok") else resp.get("error"))

    # Zoom extents
    w.write((json.dumps({"id": "2", "action": "zoom_extents", "params": {}}) + "\n").encode())
    await w.drain()
    resp = json.loads((await r.readline()).decode().strip())
    print("zoom_extents:", "ok" if resp.get("ok") else resp.get("error"))

    # Scene info
    w.write((json.dumps({"id": "3", "action": "scene_info", "params": {}}) + "\n").encode())
    await w.drain()
    resp = json.loads((await r.readline()).decode().strip())
    info = resp.get("result", {})
    print(f"\nScene: {info.get('filename', 'Untitled')}")
    print(f"Units: {info.get('unit_system', '?')}")
    print(f"Total objects: {info.get('object_count', '?')}")

    # List objects
    w.write((json.dumps({"id": "4", "action": "get_objects", "params": {"limit": 50}}) + "\n").encode())
    await w.drain()
    resp = json.loads((await r.readline()).decode().strip())
    objs = resp.get("result", {}).get("objects", [])
    print(f"\nObjects ({len(objs)}):")
    for o in objs:
        guid_short = o.get("guid", "")[:12]
        otype = o.get("type", "?")
        layer = o.get("layer", "?")
        name = o.get("name", "")
        print(f"  {otype:12s}  {guid_short}...  layer={layer}  {name}")

    w.close()


if __name__ == "__main__":
    asyncio.run(main())
