"""MCP tests: protocol compliance, resource discovery, the new tools, the decisions server, and the agent over MCP.

Run from the project folder:  python -m pytest -q
Most tests call the server in-process (server.handle). The last section starts the real servers as subprocesses.
"""

import io
import json
from pathlib import Path

import pytest

import database_mcp_server as decisions_server
import resume_store
import services
from filesystem_mcp_server import Config, FileService, build_server
from mcp_client import MCPClient, MCPError
from mcp_protocol import (INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR,
                          PROTOCOL_VERSION, RESOURCE_NOT_FOUND, serve_stdio)
from matching_agent import MatchingSession

SAMPLE_ROOT = Path(__file__).resolve().parent.parent / "sample_data"
TOOLS = {"read_file", "list_files", "write_file", "search_in_file", "watch_directory", "batch_process"}


@pytest.fixture
def fs_server():
    return build_server(FileService(Config(root=SAMPLE_ROOT.resolve())))


def call(server, method, params=None, request_id=1):
    return server.handle({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})


def tool(server, name, **arguments):
    """Call a tool and return (payload, isError) the way an MCP client sees it."""
    reply = call(server, "tools/call", {"name": name, "arguments": arguments})
    payload = json.loads(reply["result"]["content"][0]["text"])
    return payload, reply["result"]["isError"]


# ---------- protocol: JSON-RPC 2.0 and MCP handshake ----------

def test_initialize_reports_protocol_version_and_capabilities(fs_server):
    reply = call(fs_server, "initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}})
    assert reply["jsonrpc"] == "2.0" and reply["id"] == 1
    result = reply["result"]
    assert result["protocolVersion"] == PROTOCOL_VERSION
    assert result["serverInfo"]["name"] == "resume-filesystem"
    assert "tools" in result["capabilities"] and "resources" in result["capabilities"]


def test_tools_list_exposes_milestone_tools_and_the_two_new_ones(fs_server):
    names = {t["name"] for t in call(fs_server, "tools/list")["result"]["tools"]}
    assert names == TOOLS
    assert "watch_directory" in names and "batch_process" in names


def test_notification_gets_no_reply(fs_server):
    assert fs_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_unknown_method_is_method_not_found_with_request_id_echoed(fs_server):
    reply = call(fs_server, "nope/nope", request_id=42)
    assert reply["id"] == 42
    assert reply["error"]["code"] == METHOD_NOT_FOUND


def test_missing_required_argument_is_invalid_params(fs_server):
    reply = call(fs_server, "tools/call", {"name": "read_file", "arguments": {}})
    assert reply["error"]["code"] == INVALID_PARAMS
    assert "filepath" in reply["error"]["message"]


def test_wrong_argument_type_is_invalid_params(fs_server):
    reply = call(fs_server, "tools/call", {"name": "batch_process",
                                           "arguments": {"paths": "not-a-list", "operation": "read"}})
    assert reply["error"]["code"] == INVALID_PARAMS


def test_unknown_tool_is_invalid_params(fs_server):
    reply = call(fs_server, "tools/call", {"name": "delete_everything", "arguments": {}})
    assert reply["error"]["code"] == INVALID_PARAMS


def test_message_without_jsonrpc_version_is_invalid_request(fs_server):
    reply = fs_server.handle({"id": 1, "method": "ping"})
    assert reply["error"]["code"] == INVALID_REQUEST


def test_stdio_parse_error_batch_and_notifications():
    server = build_server(FileService(Config(root=SAMPLE_ROOT.resolve())))
    stdin = io.StringIO(
        "this is not json\n"
        '[{"jsonrpc":"2.0","id":1,"method":"ping"},{"jsonrpc":"2.0","id":2,"method":"tools/list"}]\n'
        '[{"jsonrpc":"2.0","method":"notifications/initialized"}]\n'
    )
    out = io.StringIO()
    serve_stdio(server, infile=stdin, outfile=out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(replies) == 2  # the notification-only batch produces nothing
    assert replies[0]["error"]["code"] == PARSE_ERROR and replies[0]["id"] is None
    assert [r["id"] for r in replies[1]] == [1, 2]


# ---------- resources: discovery and reading ----------

def test_resources_list_discovers_every_resume():
    server = build_server(FileService(Config(root=SAMPLE_ROOT.resolve())))
    resources = call(server, "resources/list")["result"]["resources"]
    uris = [r["uri"] for r in resources if r["uri"].startswith("resume-fs://resumes/")]
    on_disk = [p for p in (SAMPLE_ROOT / "resumes").iterdir() if p.suffix.lower() in {".txt", ".docx", ".pdf", ".md"}]
    assert len(uris) == len(on_disk) == 100
    assert all(r["mimeType"] for r in resources)


def test_resources_read_returns_text_and_mime_type(fs_server):
    reply = call(fs_server, "resources/read", {"uri": "resume-fs://resumes/candidate_001.txt"})
    content = reply["result"]["contents"][0]
    assert content["mimeType"] == "text/plain"
    assert "John Doe" in content["text"]


def test_resources_read_unknown_or_escaping_uri_is_not_found(fs_server):
    assert call(fs_server, "resources/read", {"uri": "resume-fs://resumes/missing.txt"})["error"]["code"] == \
        RESOURCE_NOT_FOUND
    assert call(fs_server, "resources/read", {"uri": "resume-fs://../secret.txt"})["error"]["code"] == \
        RESOURCE_NOT_FOUND


def test_resource_template_is_advertised(fs_server):
    templates = call(fs_server, "resources/templates/list")["result"]["resourceTemplates"]
    assert templates[0]["uriTemplate"] == "resume-fs://{path}"


# ---------- tools: the Milestone 1 tools, now over MCP ----------

def test_read_file_outside_root_is_a_tool_error(fs_server):
    payload, is_error = tool(fs_server, "read_file", filepath="../README.md")
    assert is_error is True and payload["ok"] is False
    assert "outside" in payload["error"]


def test_list_files_filters_by_extension(fs_server):
    payload, is_error = tool(fs_server, "list_files", directory="resumes", extension=".docx")
    assert is_error is False
    assert payload["count"] == 50 and all(f["extension"] == ".docx" for f in payload["files"])


def test_batch_process_reports_per_file_errors_without_failing_the_batch(fs_server):
    paths = ["resumes/candidate_001.txt", "resumes/no_such_file.txt", "../outside.txt"]
    payload, is_error = tool(fs_server, "batch_process", paths=paths, operation="read")
    assert is_error is False
    assert payload["requested"] == 3 and payload["succeeded"] == 1 and payload["failed"] == 2
    assert payload["results"][0]["ok"] is True and payload["results"][2]["ok"] is False


def test_batch_process_caches_text_between_calls(fs_server):
    paths = ["resumes/candidate_002.docx", "resumes/candidate_003.txt"]
    tool(fs_server, "batch_process", paths=paths, operation="read")
    payload, _ = tool(fs_server, "batch_process", paths=paths, operation="read")
    assert payload["cache_hits"] == 2


def test_batch_process_search_and_limit():
    server = build_server(FileService(Config(root=SAMPLE_ROOT.resolve(), max_batch=2)))
    payload, _ = tool(server, "batch_process", paths=["resumes/candidate_001.txt"], operation="search",
                      keyword="django")
    assert payload["results"][0]["match_count"] >= 1
    payload, is_error = tool(server, "batch_process", paths=["a.txt", "b.txt", "c.txt"], operation="read")
    assert is_error is True and "Too many paths" in payload["error"]


def test_write_then_read_round_trip(tmp_path):
    server = build_server(FileService(Config(root=tmp_path.resolve())))
    tool(server, "write_file", filepath="notes/jd.md", content="Need Python and Docker")
    payload, _ = tool(server, "read_file", filepath="notes/jd.md")
    assert payload["content"] == "Need Python and Docker"


def test_write_refuses_unsupported_extension(tmp_path):
    server = build_server(FileService(Config(root=tmp_path.resolve())))
    payload, is_error = tool(server, "write_file", filepath="evil.py", content="x")
    assert is_error is True and "Only .txt and .md" in payload["error"]


def test_watch_directory_reports_new_changed_and_removed_files(tmp_path):
    root = tmp_path.resolve()
    (root / "candidate_a.txt").write_text("Alice | alice@example.com\nSkills: Python", encoding="utf-8")
    server = build_server(FileService(Config(root=root)))

    started, _ = tool(server, "watch_directory", directory=".")
    assert started["status"] == "started" and started["tracked_files"] == 1
    watch_id = started["watch_id"]

    (root / "candidate_b.md").write_text("Bob | bob@example.com\nSkills: Go", encoding="utf-8")
    polled, _ = tool(server, "watch_directory", directory=".", watch_id=watch_id)
    assert [f["name"] for f in polled["new_files"]] == ["candidate_b.md"]
    assert polled["changed_files"] == [] and polled["removed_files"] == []

    (root / "candidate_a.txt").write_text("Alice | alice@example.com\nSkills: Python, Docker", encoding="utf-8")
    (root / "candidate_b.md").unlink()
    polled, _ = tool(server, "watch_directory", directory=".", watch_id=watch_id)
    assert [f["name"] for f in polled["changed_files"]] == ["candidate_a.txt"]
    assert polled["removed_files"] == ["candidate_b.md"]
    assert polled["new_files"] == []


def test_watch_with_unknown_id_is_a_tool_error(fs_server):
    payload, is_error = tool(fs_server, "watch_directory", directory=".", watch_id="nope")
    assert is_error is True and "Unknown watch_id" in payload["error"]


# ---------- decisions server ----------

def test_decision_store_records_updates_and_lists(tmp_path):
    store = decisions_server.DecisionStore(tmp_path / "d.db")
    server = decisions_server.build_server(store)
    tool(server, "record_decision", session_id="s1", candidate_id="c1", candidate_name="Ann",
         decision="BORDERLINE", score=70)
    tool(server, "record_decision", session_id="s1", candidate_id="c2", candidate_name="Ben",
         decision="HIRE", score=95)
    # The same candidate again updates the row instead of adding one.
    payload, _ = tool(server, "record_decision", session_id="s1", candidate_id="c1", candidate_name="Ann",
                      decision="HIRE", score=88)
    assert payload["ok"] is True
    listed, _ = tool(server, "list_decisions", session_id="s1")
    assert [(r["candidate_name"], r["decision"]) for r in listed["decisions"]] == [("Ben", "HIRE"), ("Ann", "HIRE")]

    # The schema lists the allowed decisions, so a bad value is rejected as invalid params before the handler runs.
    bad = call(server, "tools/call", {"name": "record_decision", "arguments": {
        "session_id": "s1", "candidate_id": "c3", "candidate_name": "Cy", "decision": "MAYBE", "score": 1}})
    assert bad["error"]["code"] == INVALID_PARAMS

    resources = call(server, "resources/list")["result"]["resources"]
    assert [r["uri"] for r in resources] == ["decisions://s1"]
    text = call(server, "resources/read", {"uri": "decisions://s1"})["result"]["contents"][0]["text"]
    assert len(json.loads(text)["decisions"]) == 2


# ---------- real subprocesses over stdio, and the agent using them ----------

def test_client_talks_to_filesystem_server_over_stdio():
    with MCPClient(services.SERVERS["filesystem"], cwd=str(services.HERE)) as client:
        assert client.server_info["name"] == "resume-filesystem"
        assert {t["name"] for t in client.list_tools()} == TOOLS
        payload = client.call_tool("read_file", filepath="resumes/candidate_001.txt")
        assert payload["ok"] is True and "John Doe" in payload["content"]
        with pytest.raises(MCPError) as info:
            client.request("no/such/method")
        assert info.value.code == METHOD_NOT_FOUND


def test_agent_loads_resumes_through_the_filesystem_server():
    candidates = resume_store.load_candidates()
    assert len(candidates) == 100
    assert {c.id for c in candidates} >= {"candidate_001", "candidate_002"}


def test_agent_saves_decisions_to_the_decisions_server_and_reads_them_back():
    session = MatchingSession(thread_id="mcp-e2e")
    reply = session.send("Find me candidates with React and 3+ years experience")
    assert "Saved 10 decisions to the decisions server." in reply
    rows = services.decisions().call_tool("list_decisions", session_id="mcp-e2e")["decisions"]
    assert len(rows) == 10
    assert {r["candidate_id"] for r in rows} == set(session.state()["shortlist"])

    listing = session.send("show saved decisions")
    assert "Saved decisions:" in listing
    assert "HIRE" in listing or "BORDERLINE" in listing or "NO HIRE" in listing
