"""Filesystem MCP server for the resume assistant. The agent starts it as a subprocess; it can also be run by hand.

Speaks JSON-RPC 2.0 over stdio (MCP protocol 2024-11-05). Everything the server reads or writes is under one root
folder. Paths outside it are refused, and so are symlinks that point outside it.

Tools (each returns {"ok": true, ...} or {"ok": false, "error": ...}; a failed tool sets isError on the result):
  read_file(filepath)                        text and metadata of a PDF, DOCX, TXT or MD file
  list_files(directory, extension?)          files in a folder, with size and modified time
  write_file(filepath, content)              write a .txt or .md file, creating folders as needed
  search_in_file(filepath, keyword)          case-insensitive keyword search with the lines around each match
  watch_directory(directory, watch_id?)      first call starts a watch and returns a baseline; a later call with
                                             the watch_id returns the files that are new, changed or removed
  batch_process(paths, operation, keyword?)  read, search or metadata for many files in one call; per-file errors
                                             do not fail the batch; extracted text is cached by file and mtime

Resources: every supported file under the root is a resource with URI  resume-fs://<relative path>
Resource template: resume-fs://{path}

Configuration, highest priority first:
  environment   FS_ROOT, FS_MAX_BATCH, FS_MAX_FILE_BYTES
  JSON file     named by MCP_FS_CONFIG; keys root, max_batch, max_file_bytes, cache_size
  defaults      root = sample_data next to this file
"""

from __future__ import annotations

import functools
import json
import os
import sys
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from pypdf import PdfReader

from mcp_protocol import MCPServer, serve_stdio

HERE = Path(__file__).resolve().parent
SUPPORTED = {".pdf", ".docx", ".txt", ".md"}
WRITABLE = {".txt", ".md"}
URI_PREFIX = "resume-fs://"
CONTEXT_LINES = 1
MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


class ToolError(Exception):
    """Raised inside a tool; the guard turns it into {"ok": False, "error": ...}."""


@dataclass
class Config:
    root: Path = HERE / "sample_data"
    max_batch: int = 500
    max_file_bytes: int = 5 * 1024 * 1024
    cache_size: int = 256


def load_config(environ: Any = None) -> Config:
    env = os.environ if environ is None else environ
    settings: dict[str, Any] = {}
    config_path = env.get("MCP_FS_CONFIG")
    if config_path:
        settings.update(json.loads(Path(config_path).read_text(encoding="utf-8")))
    if env.get("FS_ROOT"):
        settings["root"] = env["FS_ROOT"]
    if env.get("FS_MAX_BATCH"):
        settings["max_batch"] = env["FS_MAX_BATCH"]
    if env.get("FS_MAX_FILE_BYTES"):
        settings["max_file_bytes"] = env["FS_MAX_FILE_BYTES"]
    defaults = Config()
    return Config(
        root=Path(settings.get("root", defaults.root)).resolve(),
        max_batch=int(settings.get("max_batch", defaults.max_batch)),
        max_file_bytes=int(settings.get("max_file_bytes", defaults.max_file_bytes)),
        cache_size=int(settings.get("cache_size", defaults.cache_size)),
    )


def _read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if suffix == ".docx":
        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts).strip()
    return path.read_text(encoding="utf-8", errors="replace").strip()


def _guarded(fn):
    """Turn ToolError and OS errors into {"ok": False, "error": ...} so the caller gets a clear message."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError as exc:
            return {"ok": False, "error": str(exc)}
        except FileNotFoundError:
            return {"ok": False, "error": "File not found"}
        except PermissionError:
            return {"ok": False, "error": "Permission denied"}
        except Exception as exc:  # unreadable or corrupt file, for example
            return {"ok": False, "error": f"Could not read the file: {type(exc).__name__}: {exc}"}

    return wrapper


class FileService:
    """The file operations behind the tools. State: a text cache and the watch registry."""

    def __init__(self, config: Config):
        self.config = config
        self.cache_hits = 0
        self._cache: OrderedDict[tuple[str, int, int], str] = OrderedDict()
        self._watches: dict[str, dict[str, Any]] = {}

    # ----- paths and metadata

    def resolve(self, path: Any) -> Path:
        """Turn a caller's path into an absolute path inside the root. Raises ToolError if it is outside."""
        if not isinstance(path, str) or not path.strip():
            raise ToolError("A path is required")
        candidate = Path(path)
        full = (candidate if candidate.is_absolute() else self.config.root / candidate).resolve()
        if not full.is_relative_to(self.config.root):
            raise ToolError(f"Path is outside the allowed folder: {path}")
        return full

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.config.root).as_posix()

    def _metadata(self, path: Path) -> dict[str, Any]:
        stat = path.stat()
        return {
            "name": path.name,
            "path": self._rel(path),
            "extension": path.suffix.lower(),
            "size_bytes": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
        }

    def extract_text(self, path: Path) -> str:
        """Text of a supported file, cached by (path, mtime, size) so unchanged files are not parsed twice."""
        suffix = path.suffix.lower()
        if suffix not in SUPPORTED:
            raise ToolError(f"Unsupported file type: {suffix or 'no extension'}. Supported: {sorted(SUPPORTED)}")
        stat = path.stat()
        if stat.st_size > self.config.max_file_bytes:
            raise ToolError(f"File is larger than {self.config.max_file_bytes} bytes")
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key in self._cache:
            self._cache.move_to_end(key)
            self.cache_hits += 1
            return self._cache[key]
        text = _read_text(path)
        self._cache[key] = text
        if len(self._cache) > self.config.cache_size:
            self._cache.popitem(last=False)
        return text

    # ----- tools

    @_guarded
    def read_file(self, filepath: str) -> dict:
        path = self.resolve(filepath)
        if not path.is_file():
            raise ToolError(f"Not a file: {filepath}")
        text = self.extract_text(path)
        return {"ok": True, "content": text, "characters": len(text), **self._metadata(path)}

    @_guarded
    def list_files(self, directory: str, extension: str | None = None) -> dict:
        folder = self.resolve(directory)
        if not folder.is_dir():
            raise ToolError(f"Not a folder: {directory}")
        wanted = None
        if extension:
            wanted = extension.lower() if extension.startswith(".") else "." + extension.lower()
        files = [self._metadata(p) for p in sorted(folder.iterdir())
                 if p.is_file() and (wanted is None or p.suffix.lower() == wanted)]
        return {"ok": True, "directory": self._rel(folder), "count": len(files), "files": files}

    @_guarded
    def write_file(self, filepath: str, content: str) -> dict:
        path = self.resolve(filepath)
        if path.is_dir():
            raise ToolError(f"Path is a folder: {filepath}")
        if path.suffix.lower() not in WRITABLE:
            raise ToolError("Only .txt and .md files can be written")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {"ok": True, "bytes_written": len(content.encode("utf-8")), **self._metadata(path)}

    @_guarded
    def search_in_file(self, filepath: str, keyword: str) -> dict:
        if not isinstance(keyword, str) or not keyword.strip():
            raise ToolError("A keyword is required")
        needle = keyword.strip().lower()
        path = self.resolve(filepath)
        if not path.is_file():
            raise ToolError(f"Not a file: {filepath}")
        lines = self.extract_text(path).splitlines()
        matches = []
        for index, line in enumerate(lines):
            if needle in line.lower():
                start = max(0, index - CONTEXT_LINES)
                end = min(len(lines), index + CONTEXT_LINES + 1)
                matches.append({
                    "line_number": index + 1,
                    "line": line.strip(),
                    "context": [text.strip() for text in lines[start:end]],
                })
        return {"ok": True, "keyword": keyword, "match_count": len(matches), "matches": matches,
                "file": self._rel(path)}

    def _snapshot(self, folder: Path) -> dict[str, tuple[int, int]]:
        """Supported files in one folder: relative path -> (mtime_ns, size)."""
        out = {}
        for p in folder.iterdir():
            if p.is_file() and p.suffix.lower() in SUPPORTED:
                stat = p.stat()
                out[self._rel(p)] = (stat.st_mtime_ns, stat.st_size)
        return out

    @_guarded
    def watch_directory(self, directory: str, watch_id: str | None = None) -> dict:
        folder = self.resolve(directory)
        if not folder.is_dir():
            raise ToolError(f"Not a folder: {directory}")
        current = self._snapshot(folder)
        if watch_id is None:
            watch_id = uuid.uuid4().hex[:12]
            self._watches[watch_id] = {"directory": self._rel(folder), "seen": current}
            return {"ok": True, "watch_id": watch_id, "directory": self._rel(folder), "status": "started",
                    "tracked_files": len(current), "new_files": [], "changed_files": [], "removed_files": []}
        watch = self._watches.get(watch_id)
        if watch is None:
            raise ToolError(f"Unknown watch_id: {watch_id}")
        if watch["directory"] != self._rel(folder):
            raise ToolError(f"watch_id {watch_id} watches a different folder")
        seen = watch["seen"]
        new = [rel for rel in current if rel not in seen]
        changed = [rel for rel in current if rel in seen and seen[rel] != current[rel]]
        removed = [rel for rel in seen if rel not in current]
        watch["seen"] = current
        return {
            "ok": True, "watch_id": watch_id, "directory": self._rel(folder), "status": "polled",
            "tracked_files": len(current),
            "new_files": [self._metadata(self.config.root / rel) for rel in new],
            "changed_files": [self._metadata(self.config.root / rel) for rel in changed],
            "removed_files": removed,
        }

    @_guarded
    def file_metadata(self, filepath: str) -> dict:
        path = self.resolve(filepath)
        if not path.is_file():
            raise ToolError(f"Not a file: {filepath}")
        return {"ok": True, **self._metadata(path)}

    @_guarded
    def batch_process(self, paths: list, operation: str, keyword: str | None = None) -> dict:
        if operation not in ("read", "search", "metadata"):
            raise ToolError("operation must be read, search or metadata")
        if operation == "search" and (not isinstance(keyword, str) or not keyword.strip()):
            raise ToolError("keyword is required for a search")
        if len(paths) > self.config.max_batch:
            raise ToolError(f"Too many paths: {len(paths)} (limit {self.config.max_batch})")
        hits_before = self.cache_hits
        results = []
        for raw in paths:
            if operation == "read":
                results.append(self.read_file(raw))
            elif operation == "search":
                results.append(self.search_in_file(raw, keyword))
            else:
                results.append(self.file_metadata(raw))
        succeeded = sum(1 for r in results if r["ok"])
        return {"ok": True, "operation": operation, "requested": len(paths), "succeeded": succeeded,
                "failed": len(paths) - succeeded, "cache_hits": self.cache_hits - hits_before, "results": results}

    # ----- resources

    def list_resources(self) -> list[dict]:
        resources = []
        root = self.config.root
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SUPPORTED:
                continue
            if not path.resolve().is_relative_to(root):
                continue  # a symlink that points outside the root
            rel = self._rel(path)
            resources.append({
                "uri": URI_PREFIX + rel,
                "name": path.name,
                "description": f"{path.suffix[1:].upper()} file in {Path(rel).parent.as_posix()}",
                "mimeType": MIME[path.suffix.lower()],
            })
        return resources

    def read_resource(self, uri: str) -> dict:
        """Raises KeyError for anything that is not a supported file under the root."""
        if not uri.startswith(URI_PREFIX):
            raise KeyError(uri)
        try:
            path = self.resolve(uri[len(URI_PREFIX):])
        except ToolError:
            raise KeyError(uri) from None
        if not path.is_file() or path.suffix.lower() not in SUPPORTED:
            raise KeyError(uri)
        return {"uri": uri, "mimeType": MIME[path.suffix.lower()], "text": self.extract_text(path)}


def build_server(service: FileService) -> MCPServer:
    server = MCPServer("resume-filesystem", "0.2.0")
    path_list = {"type": "array", "items": {"type": "string"}, "description": "Paths relative to the root"}
    server.add_tool(
        "read_file", "Read the text of a PDF, DOCX, TXT or MD file, with metadata.",
        {"type": "object", "properties": {"filepath": {"type": "string"}}, "required": ["filepath"]},
        lambda a: service.read_file(**a))
    server.add_tool(
        "list_files", "List the files in a folder, optionally filtered by extension such as '.pdf'.",
        {"type": "object", "properties": {"directory": {"type": "string"}, "extension": {"type": "string"}},
         "required": ["directory"]},
        lambda a: service.list_files(**a))
    server.add_tool(
        "write_file", "Write text to a .txt or .md file, creating folders as needed. Overwrites an existing file.",
        {"type": "object", "properties": {"filepath": {"type": "string"}, "content": {"type": "string"}},
         "required": ["filepath", "content"]},
        lambda a: service.write_file(**a))
    server.add_tool(
        "search_in_file", "Case-insensitive keyword search in one file, with the lines around each match.",
        {"type": "object", "properties": {"filepath": {"type": "string"}, "keyword": {"type": "string"}},
         "required": ["filepath", "keyword"]},
        lambda a: service.search_in_file(**a))
    server.add_tool(
        "watch_directory",
        "Monitor a folder for new or changed resumes. Call without watch_id to start a watch (returns a "
        "watch_id and a baseline). Call again with the watch_id to get what changed since the last call.",
        {"type": "object", "properties": {"directory": {"type": "string"}, "watch_id": {"type": "string"}},
         "required": ["directory"]},
        lambda a: service.watch_directory(**a))
    server.add_tool(
        "batch_process",
        "Read, search or get metadata for many files in one call. Per-file errors do not fail the batch.",
        {"type": "object",
         "properties": {"paths": path_list,
                        "operation": {"type": "string", "enum": ["read", "search", "metadata"]},
                        "keyword": {"type": "string"}},
         "required": ["paths", "operation"]},
        lambda a: service.batch_process(**a))
    server.resource_lister = service.list_resources
    server.resource_reader = service.read_resource
    server.resource_templates = [{
        "uriTemplate": URI_PREFIX + "{path}",
        "name": "resume-file",
        "description": "Any PDF, DOCX, TXT or MD file under the server root, by relative path.",
        "mimeType": "text/plain",
    }]
    return server


def main() -> None:
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    config = load_config()
    print(f"resume-filesystem serving {config.root}", file=sys.stderr)
    serve_stdio(build_server(FileService(config)))


if __name__ == "__main__":
    main()
