"""Test setup: keep the decisions database out of the project folder. Must run before any MCP server starts."""

import os
import tempfile

os.environ["DECISIONS_DB"] = os.path.join(tempfile.mkdtemp(prefix="decisions-test-"), "decisions.db")
