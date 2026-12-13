# Resume matching agent (MCP version)

A LangGraph agent that screens 100 resumes for a role, shortlists the top 10, gives each a hire, borderline or no-hire recommendation, and keeps talking to the recruiter. It re-ranks when the requirements change, and it reaches every file and every saved decision through **Model Context Protocol (MCP) servers**, not its own file code.

This is the Milestone 2 version of `resume-matching-agent` (Milestone 1 had the file tools built into the agent). The scoring and conversation behaviour are unchanged; the 10 original conversation flows still pass.

## What changed from Milestone 1

| Milestone 1 | Milestone 2 |
|---|---|
| `fs_tools.py` called directly by the agent | `filesystem_mcp_server.py` exposes the same tools over MCP. The agent calls them through `mcp_client.py` |
| Agent read each resume one file at a time | Resumes are found with `resources/list` and read in one `batch_process` call |
| Decisions only in the reply text | Each decision is saved to the **decisions server** (`database_mcp_server.py`), a second MCP server |
| No file watching | `watch_directory` reports new, changed and removed resumes |

## Files

| File | Purpose |
|---|---|
| `mcp_protocol.py` | MCP server core: JSON-RPC 2.0 handling, the MCP methods, argument checks, stdio loop |
| `mcp_client.py` | MCP client: starts a server as a subprocess and sends it requests over stdio |
| `filesystem_mcp_server.py` | Filesystem MCP server: 6 tools and the resource list. The main server for this brief |
| `database_mcp_server.py` | Decisions MCP server: stores each candidate's decision in SQLite (the multi-MCP bonus) |
| `services.py` | Starts the two servers once per process and shares the clients with the agent |
| `matching_agent.py` | The LangGraph state machine. Uses MCP for every file and every saved decision |
| `resume_store.py` | Loads resumes over MCP, pulls out skills and years, builds the BM25 index |
| `agent_tools.py` | Scoring, recommendations, comparisons, interview questions |
| `skills.py` | Skill vocabulary and aliases |
| `chat.py` | Command-line chat interface |
| `scripts/make_sample_data.py` | Generates the 100 fictional resumes (deterministic) |
| `sample_data/resumes/` | `candidate_001` to `candidate_100`, half `.txt`, half `.docx` |
| `docs/state_machine.md` | Agent workflow diagram, and the agent ↔ MCP interaction diagrams |
| `tests/test_flows.py` | The 10 conversation flows, through the real graph and MCP servers |
| `tests/test_mcp.py` | Protocol tests, resource discovery, the new tools, the decisions server, end-to-end over stdio |

## Setup

Python 3.12 is recommended.

```powershell
cd "C:\Users\Hrishabh\Desktop\MCP-Projects\resume-matching-mcp"
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

There is no MCP SDK dependency. The protocol is implemented directly in `mcp_protocol.py` and `mcp_client.py`.

## Run the chat

```powershell
python chat.py
```

```
role> Find me candidates with React and 3+ years experience
agent> ...table of the top 10 with score and decision...
       Saved 10 decisions to the decisions server.
you> show saved decisions
you> Compare the top 3 matches side by side
you> Also need Docker, drop React
you> done
```

Decisions are stored in `data/decisions.db` (created on first run, not committed).

## Run the servers by hand

Each server speaks JSON-RPC 2.0 on stdin and stdout, so you can drive one from a script or another MCP client:

```powershell
python filesystem_mcp_server.py
```

Then send one JSON message per line, for example:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"demo","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_files","arguments":{"directory":"resumes","extension":".pdf"}}}
```

## MCP filesystem server

### Methods

| Method | Purpose |
|---|---|
| `initialize`, `notifications/initialized`, `ping` | Handshake and liveness |
| `tools/list`, `tools/call` | The six tools below, with JSON Schema input schemas |
| `resources/list` | Every supported file under the root as `resume-fs://<relative path>` |
| `resources/templates/list` | Template `resume-fs://{path}` for files not listed in advance |
| `resources/read` | Text of one resource |

Batch requests (a JSON array of messages) are supported, and notifications get no reply.

### Tools

| Tool | Arguments | Result |
|---|---|---|
| `read_file` | `filepath` | Text and metadata of a PDF, DOCX, TXT or MD file |
| `list_files` | `directory`, `extension?` | Files with size and modified time |
| `write_file` | `filepath`, `content` | Writes a `.txt` or `.md` file |
| `search_in_file` | `filepath`, `keyword` | Matching lines with context |
| `watch_directory` | `directory`, `watch_id?` | First call starts a watch and gives a baseline. A later call with the `watch_id` returns `new_files`, `changed_files` and `removed_files` |
| `batch_process` | `paths`, `operation` (`read`, `search`, `metadata`), `keyword?` | Results for many files in one call. Per-file errors do not fail the batch. Reports `cache_hits` |

### Errors

- **Protocol errors** are JSON-RPC errors: `-32700` parse error, `-32600` invalid request, `-32601` method not found, `-32602` invalid params (missing or wrong-typed argument, unknown tool, value outside an `enum`), `-32002` resource not found.
- **Tool failures** (a path outside the root, a missing file, an unsupported type) return a normal result with `"isError": true` and `{"ok": false, "error": "..."}`, as the MCP spec asks.

### Configuration

Highest priority first:

| Source | Settings |
|---|---|
| Environment | `FS_ROOT`, `FS_MAX_BATCH`, `FS_MAX_FILE_BYTES` |
| JSON file named by `MCP_FS_CONFIG` | `root`, `max_batch`, `max_file_bytes`, `cache_size` |
| Defaults | root = `sample_data` next to the server file; max batch 500; max file 5 MB; cache 256 entries |

The decisions server reads `DECISIONS_DB` (default `data/decisions.db`).

### Safety

Every path is resolved against the root. Anything that resolves outside it is refused, including `..` and symlinks that point out. Only `.txt` and `.md` files can be written.

## Tests

```powershell
python -m pytest -q
```

`tests/test_mcp.py` covers:

- **Protocol:** initialize, tools list, notifications, method not found, invalid params, unknown tool, parse error, batches.
- **Resources:** discovery of all 100 resumes, reading one, unknown and escaping URIs, the template.
- **Tools:** outside-root refusal, extension filter, per-file errors in a batch, the batch size limit, cache hits, search, write then read, write refusal, `watch_directory` seeing a new, changed and removed file.
- **Decisions server:** record, update in place, enum validation, listing, resources.
- **End to end:** the client talks to the real server over stdio; the agent loads resumes through MCP, saves decisions, and reads them back.

`tests/test_flows.py` runs the 10 conversation flows through the real graph. All 46 tests pass.

## Design decisions and limits

- **Own protocol implementation.** The server and client are written against the MCP 2024-11-05 spec without an SDK, so each message is visible in the code. Only stdio transport is provided. HTTP and SSE transports are not.
- **Polling for `watch_directory`.** It compares snapshots, so it works the same on every OS and needs no native file events. The cost is that changes are seen when polled, not instantly.
- **Resources return extracted text,** not binary blobs, for PDF and DOCX. A recruiter's tool would usually want the text, and it keeps `resources/read` simple.
- **No LLM in the loop.** As in Milestone 1, requirement extraction, intent routing, scoring and the report are rule-based, so results are deterministic and the tests are fast.
- **Retrieval is BM25, not embeddings,** and the skill vocabulary is fixed (`skills.py`). The sample resumes are synthetic, so most candidates score 100 on a simple request.
- **The decisions server stores one row per candidate per session.** Re-running a requirement change updates a candidate's decision rather than adding a row.
