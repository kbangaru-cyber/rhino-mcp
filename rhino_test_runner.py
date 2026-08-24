#!/usr/bin/env python3
"""
rhino_test_runner.py
~~~~~~~~~~~~~~~~~~~~
Terminal test runner for OmniCAD → Rhino MCP converted JSONs.

Connects to a live Rhino listener (or runs in dry-run mode) and executes
converted tool-call sequences, resolving $ref placeholders with real GUIDs.

USAGE
-----
# Test one specific file (Rhino must be open and listener running)
python rhino_test_runner.py --file 00000001_00001.json

# Test a random file from a folder
python rhino_test_runner.py --folder ./rhino_tool_json --random

# Test the first 10 files
python rhino_test_runner.py --folder ./rhino_tool_json --first 10

# Dry-run: validate structure only, no Rhino needed
python rhino_test_runner.py --file 00000001_00001.json --dry-run

# Verbose output (show every call + result)
python rhino_test_runner.py --file 00000001_00001.json -v

# Custom host/port
python rhino_test_runner.py --file file.json --port 9876 --host 127.0.0.1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

# ── ANSI colours ──────────────────────────────────────────────────────────────
_USE_COLOR = sys.stdout.isatty()

def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text

def green(t):  return _c("32",   str(t))
def red(t):    return _c("31",   str(t))
def yellow(t): return _c("33",   str(t))
def cyan(t):   return _c("36",   str(t))
def bold(t):   return _c("1",    str(t))
def dim(t):    return _c("2",    str(t))

# Windows-safe symbols
_SYM_CHECK = "[OK]"
_SYM_CROSS = "[!!]"
_SYM_ARROW = ">>"
_SYM_BULLET = "*"
try:
    "✓✗►•".encode(sys.stdout.encoding or "utf-8")
    _SYM_CHECK  = "✓"
    _SYM_CROSS  = "✗"
    _SYM_ARROW  = "►"
    _SYM_BULLET = "•"
except (UnicodeEncodeError, LookupError):
    pass

# ── TCP helpers ───────────────────────────────────────────────────────────────

DEFAULT_HOST    = "127.0.0.1"
DEFAULT_PORT    = 9876
CONNECT_TIMEOUT = 5.0
CMD_TIMEOUT     = 30.0


async def _tcp_execute(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    action: str,
    params: dict,
) -> dict:
    """Send one command and return the parsed result dict (raises on error)."""
    import uuid
    cmd_id  = uuid.uuid4().hex[:12]
    payload = json.dumps({"id": cmd_id, "action": action, "params": params}) + "\n"
    writer.write(payload.encode())
    await writer.drain()

    raw = await asyncio.wait_for(reader.readline(), timeout=CMD_TIMEOUT)
    if not raw:
        raise ConnectionError("Rhino closed the connection.")

    resp = json.loads(raw.decode().strip())
    if not resp.get("ok", False):
        raise RuntimeError(resp.get("error", "Unknown Rhino error"))

    return resp.get("result") or {}


# ── Ref resolution ────────────────────────────────────────────────────────────

def _resolve(value: Any, guid_map: dict[str, str]) -> Any:
    """Recursively replace '$ref:xxx' strings with real GUIDs."""
    if isinstance(value, str) and value.startswith("$ref:"):
        ref_key = value[5:]
        resolved = guid_map.get(ref_key)
        if resolved is None:
            raise KeyError(f"Ref '{ref_key}' not yet resolved (missing from guid_map).")
        return resolved
    if isinstance(value, dict):
        return {k: _resolve(v, guid_map) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, guid_map) for v in value]
    return value


def _extract_guid(result: dict) -> str | None:
    """
    Pull the primary GUID out of a Rhino result dict.

    Handles:
      {"guid":  "abc"}           → "abc"
      {"guids": ["abc", "def"]}  → "abc"   (first wins; good enough for chaining)
    """
    if "guid" in result:
        return result["guid"]
    if "guids" in result and result["guids"]:
        return result["guids"][0]
    return None


# ── OmniCAD → Rhino param name remapping ─────────────────────────────────────

# Mapping: OmniCAD JSON param names → Rhino listener param names
_PARAM_RENAMES: dict[str, str] = {
    "curve_id":   "curve_guid",
    "object_id":  "guid",
    "object_ids": "guids",
}


def _remap_params(action: str, params: dict) -> dict:
    """
    Remap OmniCAD-style param names to what the Rhino listener expects.
    Also handles implicit distance extraction from extrusion direction vectors.
    """
    out = {}
    for k, v in params.items():
        mapped_key = _PARAM_RENAMES.get(k, k)
        out[mapped_key] = v

    # Extrusion: if direction is given but distance is not, compute distance
    # from direction vector magnitude and normalise the direction.
    if action == "create_extrusion" and "direction" in out and "distance" not in out:
        d = out["direction"]
        if isinstance(d, list) and len(d) == 3:
            mag = math.sqrt(d[0]**2 + d[1]**2 + d[2]**2)
            if mag > 1e-12:
                out["direction"] = [d[0]/mag, d[1]/mag, d[2]/mag]
                out["distance"] = mag

    return out

# ── Validation (dry-run) ──────────────────────────────────────────────────────

# All actions the listener accepts
_KNOWN_ACTIONS = {
    "scene_info", "get_object", "get_objects", "select_objects",
    "create_point", "create_points", "create_line", "create_polyline",
    "create_curve", "create_circle", "create_arc", "create_ellipse",
    "create_rectangle", "create_sphere", "create_box", "create_cylinder",
    "create_cone", "create_torus", "create_surface_from_points",
    "create_extrusion", "create_pipe", "create_mesh", "create_text",
    "create_text_object", "create_loft", "create_sweep1", "create_sweep2",
    "create_revolve", "create_planar_surface", "create_patch",
    "move", "rotate", "scale", "scale_non_uniform", "mirror", "copy",
    "array_linear", "array_polar",
    "boolean_union", "boolean_difference", "boolean_intersection",
    "delete", "set_color", "set_material", "set_name", "set_layer",
    "group", "ungroup", "join", "explode", "trim", "split",
    "offset_curve", "offset_surface", "fillet_edge", "chamfer_edge",
    "fillet_curves", "cap_planar_holes", "extend_curve", "rebuild_curve",
    "project_to_surface", "duplicate_edge", "duplicate_border",
    "create_block", "insert_block", "list_blocks", "explode_block",
    "set_user_text", "get_user_text",
    "list_layers", "create_layer", "delete_layer", "set_layer_color",
    "set_layer_visibility", "set_current_layer",
    "list_materials", "create_material", "assign_material",
    "get_bounding_box", "get_area", "get_volume", "get_length",
    "closest_point", "distance", "intersect", "get_curvature",
    "is_point_on_surface", "is_point_in_solid",
    "check_objects", "get_naked_edges", "check_mesh", "repair_mesh",
    "zoom_extents", "set_view", "capture_view", "list_views",
    "set_display_mode", "export", "import_file",
    "gh_run_script", "gh_set_slider", "gh_get_outputs",
    "run_python", "run_rhinocommand", "undo", "redo",
}

# Required param keys per action (used for dry-run validation)
_REQUIRED_PARAMS: dict[str, list[str]] = {
    "create_line":               ["start", "end"],
    "create_circle":             ["radius"],
    "create_extrusion":          ["curve_guid", "distance"],
    "cap_planar_holes":          ["guid"],
    "boolean_union":             ["guid_a", "guid_b"],
    "boolean_difference":        ["guid_a", "guid_b"],
    "boolean_intersection":      ["guid_a", "guid_b"],
    "join":                      ["guids"],
    "fillet_edge":               ["guid", "edge_indices", "radius"],
    "chamfer_edge":              ["guid", "edge_indices", "distance"],
    "create_revolve":            ["curve_guid"],
    "create_sphere":             ["radius"],
    "create_box":                ["width", "depth", "height"],
    "create_cylinder":           ["radius", "height"],
    "delete":                    ["guids"],
    "move":                      ["guids", "translation"],
}


def _validate_calls(calls: list[dict]) -> list[str]:
    """
    Validate a converted tool-call list without touching Rhino.
    Returns a list of error strings (empty = all good).
    """
    errors = []
    defined_refs: set[str] = set()

    for i, call in enumerate(calls):
        n = i + 1

        # ── Schema check ─────────────────────────────────────
        if not isinstance(call, dict):
            errors.append(f"[{n}] Call is not a dict: {type(call)}")
            continue
        if "tool" not in call:
            errors.append(f"[{n}] Missing 'tool' key")
            continue
        if "params" not in call:
            errors.append(f"[{n}] Missing 'params' key")
            continue

        tool   = call["tool"]
        params = call["params"]
        ref    = call.get("ref", "")

        # ── Action name ───────────────────────────────────────
        action = tool.replace("rhino_", "")
        if action not in _KNOWN_ACTIONS:
            errors.append(f"[{n}] Unknown action '{tool}'")

        # ── Required params (after remapping) ─────────────────
        remapped = _remap_params(action, params)
        for req_key in _REQUIRED_PARAMS.get(action, []):
            if req_key not in remapped:
                errors.append(f"[{n}] {tool}: missing required param '{req_key}'")

        # ── Ref pointer integrity ─────────────────────────────
        def _scan_refs(v):
            if isinstance(v, str) and v.startswith("$ref:"):
                rk = v[5:]
                if rk not in defined_refs:
                    errors.append(
                        f"[{n}] {tool}: param refs '$ref:{rk}' but ref not yet defined"
                    )
            elif isinstance(v, dict):
                for vv in v.values(): _scan_refs(vv)
            elif isinstance(v, list):
                for vv in v: _scan_refs(vv)

        _scan_refs(params)

        if ref:
            defined_refs.add(ref)

    return errors


# ── Live execution ────────────────────────────────────────────────────────────

async def _run_file_live(
    path: Path,
    host: str,
    port: int,
    verbose: bool,
    clear_scene: bool,
) -> tuple[bool, int, int, list[str]]:
    """
    Connect to Rhino, execute all tool calls in the file, and return
    (passed, succeeded, total, error_messages).
    """
    calls = json.loads(path.read_text())
    total = len(calls)

    errors: list[str] = []
    guid_map: dict[str, str] = {}

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=CONNECT_TIMEOUT,
        )
    except Exception as e:
        return False, 0, total, [
            f"Cannot connect to Rhino at {host}:{port}: {e}",
            "Make sure Rhino is open and listener.py is running inside it.",
        ]

    try:
        # Clear scene before test
        if clear_scene:
            try:
                obj_result = await _tcp_execute(reader, writer, "get_objects", {"limit": 500})
                existing = [o["guid"] for o in obj_result.get("objects", [])]
                if existing:
                    await _tcp_execute(reader, writer, "delete", {"guids": existing})
            except Exception:
                pass  # Empty scene is fine

        succeeded = 0
        for i, call in enumerate(calls):
            n = i + 1
            tool   = call["tool"]
            action = tool.replace("rhino_", "")
            ref    = call.get("ref", "")

            # Resolve $ref placeholders
            try:
                params = _resolve(call["params"], guid_map)
            except KeyError as e:
                msg = f"[{n}/{total}] {tool}: unresolved ref {e}"
                errors.append(msg)
                if verbose: print(f"  {red(_SYM_CROSS)} {dim(msg)}")
                break  # Downstream calls will also fail

            # Remap OmniCAD param names → Rhino listener names
            params = _remap_params(action, params)

            # Execute
            try:
                result = await _tcp_execute(reader, writer, action, params)
                succeeded += 1

                # Store GUID for downstream refs
                if ref:
                    g = _extract_guid(result)
                    if g:
                        guid_map[ref] = g

                if verbose:
                    guid_str = dim(f"  guid={guid_map.get(ref, '-')}")
                    print(f"  {green(_SYM_CHECK)} [{n:3}/{total}] {cyan(tool):45} {guid_str}")

            except Exception as e:
                msg = f"[{n}/{total}] {tool}: {e}"
                errors.append(msg)
                if verbose:
                    print(f"  {red(_SYM_CROSS)} [{n:3}/{total}] {cyan(tool)} -> {red(str(e))}")
                # Continue trying remaining calls (best-effort)

    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass

    passed = len(errors) == 0
    return passed, succeeded, total, errors


# ── Dry-run execution ─────────────────────────────────────────────────────────

def _run_file_dry(path: Path, verbose: bool) -> tuple[bool, int, int, list[str]]:
    """Validate a file without connecting to Rhino."""
    calls = json.loads(path.read_text())
    total = len(calls)

    errors = _validate_calls(calls)

    if verbose:
        for i, call in enumerate(calls):
            tool = call.get("tool", "???")
            ref  = call.get("ref", "")
            print(f"  {dim(f'[{i+1:3}/{total}]')} {cyan(tool)} ref={dim(ref or '-')}")

    passed = len(errors) == 0
    return passed, total - len(errors), total, errors


# ── Pretty result printer ─────────────────────────────────────────────────────

def _print_result(
    path: Path,
    passed: bool,
    succeeded: int,
    total: int,
    errors: list[str],
    elapsed: float,
    dry_run: bool,
):
    width = 56
    print("-" * width)
    if passed:
        print(f"  {bold(green(_SYM_CHECK + ' PASS'))}   {path.name}")
    else:
        print(f"  {bold(red(_SYM_CROSS + ' FAIL'))}   {path.name}")

    mode = dim("(dry-run)") if dry_run else ""
    print(f"  Succeeded : {succeeded}/{total}  {mode}")
    print(f"  Time      : {elapsed:.2f}s")

    if errors:
        print(f"  {yellow('Errors')}:")
        for e in errors[:5]:
            print(f"    {red(_SYM_BULLET)} {e}")
        if len(errors) > 5:
            print(f"    {dim(f'... and {len(errors)-5} more')}")
    print("-" * width)


# ── Multi-file summary ────────────────────────────────────────────────────────

def _print_summary(results: list[tuple[Path, bool, int, int]]):
    total  = len(results)
    passed = sum(1 for _, p, _, _ in results if p)
    failed = total - passed
    avg_pct = (
        sum(s / t if t else 0 for _, _, s, t in results) / total * 100
        if total else 0
    )
    width = 56
    print()
    print("=" * width)
    print(bold("  BATCH SUMMARY"))
    print(f"  Files tested  : {total}")
    print(f"  Passed        : {green(str(passed))}")
    print(f"  Failed        : {red(str(failed)) if failed else dim('0')}")
    print(f"  Avg call rate : {avg_pct:.1f}%")
    if failed:
        print(f"\n  {yellow('Failed files')}:")
        for path, ok, s, t in results:
            if not ok:
                pct = f"{s}/{t} calls"
                print(f"    {red(_SYM_CROSS)} {path.name}  ({pct})")
    print("=" * width)


# ── Main ──────────────────────────────────────────────────────────────────────

def _collect_files(args) -> list[Path]:
    """Return the list of JSON files to test."""
    if args.file:
        p = Path(args.file)
        if not p.exists():
            sys.exit(f"File not found: {p}")
        return [p]

    if not args.folder:
        sys.exit("Provide --file or --folder")

    folder = Path(args.folder)
    if not folder.is_dir():
        sys.exit(f"Folder not found: {folder}")

    all_files = sorted(folder.glob("*.json"))
    if not all_files:
        sys.exit(f"No .json files found in {folder}")

    if args.random:
        return [random.choice(all_files)]
    if args.first:
        return all_files[: args.first]

    return all_files


async def _async_main(args):
    files = _collect_files(args)

    print(bold(f"\nRhino MCP Test Runner"))
    if args.dry_run:
        print(dim("  Mode     : dry-run (no Rhino connection)"))
    else:
        print(dim(f"  Rhino    : {args.host}:{args.port}"))
        if not args.no_clear:
            print(dim("  Scene    : cleared before each test"))
    print(dim(f"  Files    : {len(files)}"))
    print()

    batch_results = []

    for path in files:
        if len(files) > 1:
            print(f"{dim(_SYM_ARROW)} {path.name}")

        t0 = time.perf_counter()

        if args.dry_run:
            passed, succeeded, total, errors = _run_file_dry(path, args.verbose)
        else:
            passed, succeeded, total, errors = await _run_file_live(
                path, args.host, args.port, args.verbose, not args.no_clear
            )

        elapsed = time.perf_counter() - t0
        _print_result(path, passed, succeeded, total, errors, elapsed, args.dry_run)

        batch_results.append((path, passed, succeeded, total))

    if len(files) > 1:
        _print_summary(batch_results)

    n_failed = sum(1 for _, ok, _, _ in batch_results if not ok)
    sys.exit(0 if n_failed == 0 else 1)


def main():
    p = argparse.ArgumentParser(
        description="Test OmniCAD→Rhino converted JSONs against a live Rhino listener.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # ── Source ────────────────────────────────────────────────
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--file",   metavar="PATH",
                     help="Path to a single converted JSON file")
    src.add_argument("--folder", metavar="PATH",
                     help="Folder containing converted JSON files")

    # ── Folder selection ──────────────────────────────────────
    sel = p.add_mutually_exclusive_group()
    sel.add_argument("--random", action="store_true",
                     help="Pick one random file from --folder")
    sel.add_argument("--first",  type=int, metavar="N",
                     help="Test the first N files from --folder")

    # ── Connection ────────────────────────────────────────────
    p.add_argument("--host",     default=DEFAULT_HOST,
                   help=f"Rhino listener host (default: {DEFAULT_HOST})")
    p.add_argument("--port",     default=DEFAULT_PORT, type=int,
                   help=f"Rhino listener port (default: {DEFAULT_PORT})")
    p.add_argument("--no-clear", action="store_true",
                   help="Don't clear the Rhino scene before testing")

    # ── Mode ──────────────────────────────────────────────────
    p.add_argument("--dry-run",  action="store_true",
                   help="Validate structure only, no Rhino connection needed")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="Show each tool call as it executes")

    args = p.parse_args()

    # --random / --first require --folder
    if (args.random or args.first) and not args.folder:
        p.error("--random and --first require --folder")

    asyncio.run(_async_main(args))


if __name__ == "__main__":
    main()
