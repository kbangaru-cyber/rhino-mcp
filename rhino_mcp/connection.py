"""
rhino_mcp.connection
~~~~~~~~~~~~~~~~~~~~

Async TCP client that sends Commands to the Rhino listener and receives
Responses.  Handles connection lifecycle, reconnection, and timeouts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from .protocol import Command, Response

# Log to stderr because MCP uses stdio for its own transport.
logger = logging.getLogger("rhino_mcp.connection")
_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s — %(message)s"))
logger.addHandler(_handler)
logger.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9876
DEFAULT_TIMEOUT = 30.0       # seconds per command
CONNECT_TIMEOUT = 5.0        # seconds to establish connection
MAX_RECONNECT_ATTEMPTS = 3
RECONNECT_DELAY = 1.0        # seconds between reconnection attempts
BUFFER_SIZE = 1024 * 1024    # 1 MB read buffer


class RhinoConnectionError(Exception):
    """Raised when the MCP server cannot talk to Rhino."""


class RhinoConnection:
    """Manages the TCP socket to the Rhino listener script.

    Usage::

        conn = RhinoConnection()
        await conn.connect()
        result = await conn.execute("create_sphere", {"center": [0,0,0], "radius": 5})
        await conn.close()
    """

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()  # serialize writes

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        """Open the TCP connection to Rhino."""
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=CONNECT_TIMEOUT,
            )
            logger.info("Connected to Rhino at %s:%s", self.host, self.port)
        except (OSError, asyncio.TimeoutError) as exc:
            raise RhinoConnectionError(
                f"Cannot connect to Rhino at {self.host}:{self.port}. "
                "Make sure the Rhino listener script (rhino/listener.py) is running inside Rhino. "
                f"Error: {exc}"
            ) from exc

    async def close(self) -> None:
        """Gracefully close the connection."""
        if self._writer:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = None
            self._reader = None
            logger.info("Disconnected from Rhino")

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _ensure_connected(self) -> None:
        """Reconnect if necessary."""
        if self.connected:
            return
        for attempt in range(1, MAX_RECONNECT_ATTEMPTS + 1):
            try:
                await self.connect()
                return
            except RhinoConnectionError:
                if attempt == MAX_RECONNECT_ATTEMPTS:
                    raise
                logger.warning(
                    "Reconnect attempt %d/%d failed, retrying in %.1fs …",
                    attempt,
                    MAX_RECONNECT_ATTEMPTS,
                    RECONNECT_DELAY,
                )
                await asyncio.sleep(RECONNECT_DELAY)

    # ------------------------------------------------------------------
    # Execute
    # ------------------------------------------------------------------

    async def execute(self, action: str, params: dict[str, Any] | None = None) -> Any:
        """Send a command to Rhino and return the parsed result.

        Raises ``RhinoConnectionError`` on communication failures and
        ``RuntimeError`` if Rhino returns an error response.
        """
        cmd = Command(action=action, params=params or {})

        async with self._lock:
            await self._ensure_connected()
            assert self._reader is not None and self._writer is not None

            try:
                self._writer.write(cmd.serialize())
                await self._writer.drain()

                raw = await asyncio.wait_for(
                    self._reader.readline(),
                    timeout=self.timeout,
                )
                if not raw:
                    raise RhinoConnectionError("Rhino closed the connection unexpectedly.")

                resp = Response.from_bytes(raw)

            except asyncio.TimeoutError:
                await self.close()
                raise RhinoConnectionError(
                    f"Timed out waiting for Rhino to respond to '{action}' "
                    f"after {self.timeout}s. The operation may be too complex or Rhino may be busy."
                )
            except (ConnectionResetError, BrokenPipeError, OSError) as exc:
                await self.close()
                raise RhinoConnectionError(
                    f"Lost connection to Rhino during '{action}': {exc}"
                ) from exc

        if not resp.ok:
            raise RuntimeError(f"Rhino error ({action}): {resp.error}")

        return resp.result

    async def ping(self) -> bool:
        """Check if Rhino is reachable."""
        try:
            result = await self.execute("scene_info")
            return result is not None
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Convenience: use as async context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "RhinoConnection":
        await self.connect()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()
