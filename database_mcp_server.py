"""Decisions MCP server: stores the hire / borderline / no-hire decision for each shortlisted candidate.

A second MCP server, alongside filesystem_mcp_server.py. The agent uses both. Speaks JSON-RPC 2.0 over stdio.

Tools:
  record_decision(session_id, candidate_id, candidate_name, decision, score)   insert, or update the same candidate
  list_decisions(session_id)                                                  rows for one session, best score first
Resources: decisions://<session_id> for each session that has decisions, as JSON.

Configuration: DECISIONS_DB, the SQLite file (default data/decisions.db next to this file).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from mcp_protocol import MCPServer, serve_stdio

HERE = Path(__file__).resolve().parent
DECISIONS = ("HIRE", "BORDERLINE", "NO HIRE")
URI_PREFIX = "decisions://"

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    session_id     TEXT NOT NULL,
    candidate_id   TEXT NOT NULL,
    candidate_name TEXT NOT NULL,
    decision       TEXT NOT NULL,
    score          REAL NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (session_id, candidate_id)
)
"""


class DecisionStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute(SCHEMA)
            db.commit()

    def record(self, session_id: str, candidate_id: str, candidate_name: str, decision: str, score: float) -> dict:
        if not session_id or not candidate_id:
            return {"ok": False, "error": "session_id and candidate_id are required"}
        if decision not in DECISIONS:
            return {"ok": False, "error": f"decision must be one of {list(DECISIONS)}"}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "INSERT INTO decisions (session_id, candidate_id, candidate_name, decision, score, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (session_id, candidate_id) DO UPDATE SET "
                "candidate_name = excluded.candidate_name, decision = excluded.decision, "
                "score = excluded.score, updated_at = excluded.updated_at",
                (session_id, candidate_id, candidate_name, decision, float(score), now),
            )
            db.commit()
        return {"ok": True, "session_id": session_id, "candidate_id": candidate_id,
                "decision": decision, "score": float(score), "updated_at": now}

    def rows_for(self, session_id: str) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT candidate_id, candidate_name, decision, score, updated_at FROM decisions "
                "WHERE session_id = ? ORDER BY score DESC, candidate_name", (session_id,)).fetchall()
        return [dict(row) for row in rows]

    def sessions(self) -> list[str]:
        with closing(sqlite3.connect(self.path)) as db:
            return [r[0] for r in db.execute("SELECT DISTINCT session_id FROM decisions ORDER BY session_id")]


def build_server(store: DecisionStore) -> MCPServer:
    server = MCPServer("resume-decisions", "0.2.0")
    server.add_tool(
        "record_decision", "Save or update the decision for one candidate in a session.",
        {"type": "object",
         "properties": {
             "session_id": {"type": "string"},
             "candidate_id": {"type": "string"},
             "candidate_name": {"type": "string"},
             "decision": {"type": "string", "enum": list(DECISIONS)},
             "score": {"type": "number"},
         },
         "required": ["session_id", "candidate_id", "candidate_name", "decision", "score"]},
        lambda a: store.record(**a))
    server.add_tool(
        "list_decisions", "List the saved decisions for one session, best score first.",
        {"type": "object", "properties": {"session_id": {"type": "string"}}, "required": ["session_id"]},
        lambda a: {"ok": True, "session_id": a["session_id"], "decisions": store.rows_for(a["session_id"])})

    def list_resources() -> list[dict]:
        return [{"uri": URI_PREFIX + sid, "name": f"decisions for {sid}", "mimeType": "application/json"}
                for sid in store.sessions()]

    def read_resource(uri: str) -> dict:
        if not uri.startswith(URI_PREFIX):
            raise KeyError(uri)
        session_id = uri[len(URI_PREFIX):]
        if session_id not in store.sessions():
            raise KeyError(uri)
        return {"uri": uri, "mimeType": "application/json",
                "text": json.dumps({"session_id": session_id, "decisions": store.rows_for(session_id)})}

    server.resource_lister = list_resources
    server.resource_reader = read_resource
    server.resource_templates = [{"uriTemplate": URI_PREFIX + "{session_id}", "name": "session-decisions",
                                  "mimeType": "application/json"}]
    return server


def main() -> None:
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    path = Path(os.environ.get("DECISIONS_DB", HERE / "data" / "decisions.db")).resolve()
    print(f"resume-decisions using {path}", file=sys.stderr)
    serve_stdio(build_server(DecisionStore(path)))


if __name__ == "__main__":
    main()
