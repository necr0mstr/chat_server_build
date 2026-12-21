"""Core module: FastMCP instance, constants, and shared configuration."""
from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("versatile-tools")
WORKSPACE_ROOT = Path(os.environ.get("MCP_FILES_ROOT", "workspace")).resolve()
WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)
MAX_FILE_BYTES = 1_000_000
MAX_LIST_ENTRIES = 500
MAX_PAGE_BYTES = 2_000_000
DEFAULT_SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "node_modules", ".pytest_cache",
    ".extracted", ".edit_backups", "loop_reports",
}