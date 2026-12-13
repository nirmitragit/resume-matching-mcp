"""MCP connections the agent shares. Each process starts each server once, on first use, and closes them at exit."""

from __future__ import annotations

import atexit
import sys
from pathlib import Path

from mcp_client import MCPClient

HERE = Path(__file__).resolve().parent

SERVERS = {
    "filesystem": [sys.executable, str(HERE / "filesystem_mcp_server.py")],
    "decisions": [sys.executable, str(HERE / "database_mcp_server.py")],
}

_clients: dict[str, MCPClient] = {}


def client(name: str) -> MCPClient:
    if name not in _clients:
        _clients[name] = MCPClient(SERVERS[name], cwd=str(HERE))
    return _clients[name]


def filesystem() -> MCPClient:
    return client("filesystem")


def decisions() -> MCPClient:
    return client("decisions")


def close_all() -> None:
    for c in _clients.values():
        c.close()
    _clients.clear()


atexit.register(close_all)
