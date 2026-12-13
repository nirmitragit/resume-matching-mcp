"""Minimal MCP (Model Context Protocol) server core: JSON-RPC 2.0 over newline-delimited stdio.

Implements protocol version 2024-11-05: initialize, ping, tools/list, tools/call, resources/list,
resources/templates/list and resources/read. Protocol problems come back as JSON-RPC errors with the codes below.
A tool that runs but fails returns a normal result with "isError": true, as the MCP spec asks.

Batch requests (a JSON array of messages) are supported. Notifications (messages without an id) get no reply.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, Callable

PROTOCOL_VERSION = "2024-11-05"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
RESOURCE_NOT_FOUND = -32002  # the MCP-specific code for an unknown resource URI

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


class RPCError(Exception):
    """A protocol-level failure. The server turns it into a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], dict]  # returns {"ok": bool, ...}


def _error(request_id: Any, code: int, message: str, data: Any = None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _check_arguments(schema: dict, arguments: dict) -> None:
    """Check required arguments and JSON types against the tool's input schema. Raises RPCError(-32602)."""
    for key in schema.get("required", []):
        if key not in arguments:
            raise RPCError(INVALID_PARAMS, f"Missing required argument: {key}")
    for key, value in arguments.items():
        spec = schema.get("properties", {}).get(key)
        if spec is None or value is None:
            continue
        kind = spec.get("type")
        if kind in _JSON_TYPES:
            is_bool = isinstance(value, bool)
            wrong_bool = is_bool and kind != "boolean"
            if wrong_bool or not isinstance(value, _JSON_TYPES[kind]):
                raise RPCError(INVALID_PARAMS, f"Argument {key} must be of type {kind}")
        if "enum" in spec and value not in spec["enum"]:
            raise RPCError(INVALID_PARAMS, f"Argument {key} must be one of {spec['enum']}")


class MCPServer:
    def __init__(self, name: str, version: str):
        self.name = name
        self.version = version
        self.tools: dict[str, Tool] = {}
        self.resource_lister: Callable[[], list[dict]] = lambda: []
        self.resource_templates: list[dict] = []
        self.resource_reader: Callable[[str], dict] | None = None  # raises KeyError for an unknown URI

    def add_tool(self, name: str, description: str, input_schema: dict, handler: Callable[[dict], dict]) -> None:
        self.tools[name] = Tool(name, description, input_schema, handler)

    def handle(self, message: Any) -> dict | None:
        """Handle one JSON-RPC message. Returns the response, or None for a notification."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error(None, INVALID_REQUEST, "Not a valid JSON-RPC 2.0 request")
        is_notification = "id" not in message
        request_id = message.get("id")
        try:
            result = self._dispatch(message["method"], message.get("params"))
        except RPCError as exc:
            return None if is_notification else _error(request_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # a bug in a handler must not kill the server
            if is_notification:
                return None
            return _error(request_id, INTERNAL_ERROR, f"Internal error: {type(exc).__name__}: {exc}")
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: Any) -> Any:
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise RPCError(INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False},
                                 "resources": {"subscribe": False, "listChanged": False}},
                "serverInfo": {"name": self.name, "version": self.version},
            }
        if method in ("notifications/initialized", "notifications/cancelled"):
            return None
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [{"name": t.name, "description": t.description, "inputSchema": t.input_schema}
                              for t in self.tools.values()]}
        if method == "tools/call":
            return self._call_tool(params)
        if method == "resources/list":
            return {"resources": self.resource_lister()}
        if method == "resources/templates/list":
            return {"resourceTemplates": self.resource_templates}
        if method == "resources/read":
            return self._read_resource(params)
        raise RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _call_tool(self, params: dict) -> dict:
        name = params.get("name")
        tool = self.tools.get(name)
        if tool is None:
            raise RPCError(INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise RPCError(INVALID_PARAMS, "arguments must be an object")
        _check_arguments(tool.input_schema, arguments)
        try:
            result = tool.handler(arguments)
        except Exception as exc:  # reported to the caller as a tool error, not a protocol error
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"content": [{"type": "text", "text": json.dumps(result, default=str)}],
                "isError": not result.get("ok", False)}

    def _read_resource(self, params: dict) -> dict:
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri:
            raise RPCError(INVALID_PARAMS, "uri is required")
        if self.resource_reader is None:
            raise RPCError(RESOURCE_NOT_FOUND, f"Resource not found: {uri}", {"uri": uri})
        try:
            content = self.resource_reader(uri)
        except KeyError:
            raise RPCError(RESOURCE_NOT_FOUND, f"Resource not found: {uri}", {"uri": uri}) from None
        return {"contents": [content]}


def serve_stdio(server: MCPServer, infile=None, outfile=None) -> None:
    """Read messages from stdin, one JSON value per line, and write replies to stdout until stdin closes."""
    infile = infile or sys.stdin
    outfile = outfile or sys.stdout
    for line in infile:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: Any = _error(None, PARSE_ERROR, f"Parse error: {exc.msg}")
        else:
            if isinstance(message, list):
                if not message:
                    response = _error(None, INVALID_REQUEST, "Empty batch")
                else:
                    replies = [r for r in (server.handle(m) for m in message) if r is not None]
                    response = replies or None
            else:
                response = server.handle(message)
        if response is not None:
            outfile.write(json.dumps(response) + "\n")
            outfile.flush()
