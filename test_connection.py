"""Quick connection test -- run with: uv run python test_connection.py"""

import asyncio
import json
from rhino_mcp.connection import RhinoConnection, RhinoConnectionError
from rhino_mcp.protocol import Command, Response


async def test():
    conn = RhinoConnection()
    try:
        await conn.connect()
        print("Connected to Rhino!")
        print()

        # --- Raw TCP test to see exactly what the listener sends back ---
        print("--- Raw wire test ---")
        cmd = Command(action="scene_info")
        async with conn._lock:
            conn._writer.write(cmd.serialize())
            await conn._writer.drain()
            raw = await asyncio.wait_for(conn._reader.readline(), timeout=10)
            print(f"  Raw response ({len(raw)} bytes): {raw[:300]}")
            resp = Response.from_bytes(raw)
            print(f"  ok={resp.ok}  result_type={type(resp.result).__name__}")
            if resp.result:
                print(f"  Document: {resp.result.get('filename', '?')}")
                print(f"  Objects:  {resp.result.get('object_count', '?')}")
                print(f"  Units:    {resp.result.get('unit_system', '?')}")
            else:
                print(f"  result is None/empty -- the listener returned no data.")
                print(f"  Full response: {json.loads(raw.decode())}")
                print()
                print("  FIX: In Rhino, stop the old listener and re-run listener.py:")
                print("    1. In Rhino Python console, type: stop_server()")
                print("    2. Tools > PythonScript > Run > select rhino/listener.py")
        print()

        # --- High-level API test ---
        if resp.result:
            print("--- Creating test sphere ---")
            result = await conn.execute("create_sphere", {
                "center": [0, 0, 0],
                "radius": 5,
                "name": "MCP_Test_Sphere",
            })
            print(f"  Created sphere: {result['guid']}")

            await conn.execute("zoom_extents")
            print("  Zoomed to extents")
            print()
            print("All tests passed! RhinoMCP is working.")

    except RhinoConnectionError as e:
        print(f"Could not connect to Rhino: {e}")
        print()
        print("Make sure:")
        print("  1. Rhino is open")
        print("  2. You ran rhino/listener.py inside Rhino")
        print("     (Tools > PythonScript > Run > select listener.py)")
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(test())
