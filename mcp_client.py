"""MCP client: starts an MCP server as a subprocess and talks to it over stdio (JSON-RPC 2.0, one message per line)."""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import threading
from typing import Any

from mcp_protocol import PROTOCOL_VERSION


class MCPError(Exception):
    """A JSON-RPC error returned by the server, or a broken connection."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data


class MCPClient:
    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None):
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=cwd,
            env={**os.environ, **(env or {})}, text=True, encoding="utf-8", bufsize=1,
        )
        init = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "resume-matching-agent", "version": "0.2.0"},
        })
        self.server_info: dict = init.get("serverInfo", {})
        self.capabilities: dict = init.get("capabilities", {})
        self.notify("notifications/initialized")

    # ----- JSON-RPC plumbing

    def request(self, method: str, params: dict | None = None) -> Any:
        """Send a request and wait for its reply. Raises MCPError if the server returns an error."""
        with self._lock:
            request_id = next(self._ids)
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    raise MCPError(-32000, f"Server closed the connection during {method}")
                line = line.strip()
                if not line:
                    continue
                reply = json.loads(line)
                if reply.get("id") != request_id:
                    continue  # not the reply we are waiting for
                if "error" in reply:
                    err = reply["error"]
                    raise MCPError(err.get("code", -32603), err.get("message", ""), err.get("data"))
                return reply.get("result")

    def notify(self, method: str, params: dict | None = None) -> None:
        """Send a notification. No reply is expected."""
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        with self._lock:
            self._send(message)

    def _send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    # ----- MCP methods

    def list_tools(self) -> list[dict]:
        return self.request("tools/list")["tools"]

    def call_tool(self, name: str, **arguments: Any) -> dict:
        """Call a tool and return its JSON payload. A tool that fails comes back with ok=False and an error."""
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        text = "".join(part.get("text", "") for part in result.get("content", []) if part.get("type") == "text")
        try:
            payload = json.loads(text) if text else {}
        except json.JSONDecodeError:
            payload = {"ok": False, "error": text}
        if result.get("isError"):
            payload["ok"] = False
        return payload

    def list_resources(self) -> list[dict]:
        return self.request("resources/list")["resources"]

    def read_resource(self, uri: str) -> dict:
        return self.request("resources/read", {"uri": uri})["contents"][0]

    # ----- lifecycle

    def close(self) -> None:
        if self.proc.poll() is not None:
            return
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()

    def __enter__(self) -> "MCPClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
