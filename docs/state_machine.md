# State machines

Two diagrams: the agent's LangGraph workflow, and the agent ↔ MCP interaction that happens inside it.

## 1. Agent workflow (LangGraph)

```mermaid
stateDiagram-v2
    [*] --> parse_jd
    parse_jd --> extract_requirements
    extract_requirements --> search_resumes
    search_resumes --> rank_candidates
    rank_candidates --> generate_report
    generate_report --> human_feedback
    human_feedback --> refine_requirements: refine
    human_feedback --> answer_question: compare / why / questions / details / decisions / help
    human_feedback --> [*]: done
    refine_requirements --> search_resumes: requirements changed
    refine_requirements --> human_feedback: no change
    answer_question --> human_feedback
```

Nodes that touch files or saved data are marked in the next diagram.

## 2. Agent ↔ MCP interaction

Two MCP servers run as subprocesses of the agent, started once per process by `services.py`:
the filesystem server (`filesystem_mcp_server.py`) and the decisions server (`database_mcp_server.py`).

### 2a. Connection lifecycle (each server, client side)

```mermaid
stateDiagram-v2
    [*] --> Starting: services.client() spawns the server
    Starting --> Initialized: initialize request -> result (protocolVersion 2024-11-05)
    Initialized --> Ready: notifications/initialized
    Ready --> Ready: tools/list, resources/list, resources/read, tools/call
    Ready --> Closed: stdin closed at exit (atexit)
    Ready --> Failed: server closes stdout
    Failed --> [*]
    Closed --> [*]
```

### 2b. One session, message by message

```mermaid
sequenceDiagram
    participant A as Agent (matching_agent.py)
    participant FS as Filesystem server
    participant DB as Decisions server

    A->>FS: initialize
    FS-->>A: protocolVersion, capabilities, serverInfo
    A->>FS: notifications/initialized
    A->>DB: initialize, notifications/initialized

    Note over A,FS: Round 1 input: resume discovery
    A->>FS: resources/list
    FS-->>A: resume-fs://resumes/candidate_001.txt ... (100)
    A->>FS: tools/call batch_process (paths, operation=read)
    FS-->>A: {succeeded: 100, results: [{content, ...}, ...]}

    Note over A,FS: Optional: a job description given as a file path
    A->>FS: tools/call read_file (filepath)
    FS-->>A: {ok, content}

    Note over A,DB: Final round: save each shortlisted decision
    loop each shortlisted candidate
        A->>DB: tools/call record_decision (session_id, candidate, decision, score)
        DB-->>A: {ok, updated_at}
    end

    Note over A,DB: The user asks "show saved decisions"
    A->>DB: tools/call list_decisions (session_id)
    DB-->>A: {decisions: [...]}

    Note over A,FS: Error paths
    A->>FS: tools/call read_file (../outside.txt)
    FS-->>A: result with isError: true, {ok: false, error: "outside the allowed folder"}
    A->>FS: resources/read (resume-fs://missing.txt)
    FS-->>A: error -32002 resource not found
```

### 2c. Which node calls which server

| Agent node | MCP call |
|---|---|
| `parse_jd` | filesystem `tools/call read_file`, only when the input is a file path |
| `search_resumes` (via `load_candidates`) | filesystem `resources/list`, then `tools/call batch_process` (read) |
| `generate_report` | decisions `tools/call record_decision` once per shortlisted candidate |
| `answer_question` ("show saved decisions") | decisions `tools/call list_decisions` |

## Watch and batch behaviour

- `watch_directory(directory)` returns a `watch_id` and the current baseline. Each later call with that id returns `new_files`, `changed_files` and `removed_files` since the previous call. It polls; it does not use OS file events.
- `batch_process(paths, operation)` runs one operation over many files in one round trip. A file that fails does not fail the batch. Extracted text is cached by path, modification time and size, so a second pass over unchanged files reports `cache_hits`.
