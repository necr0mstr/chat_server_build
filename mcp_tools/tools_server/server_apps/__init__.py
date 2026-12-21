"""Package entry point: imports all modules and runs the FastMCP server.

Import order matters: loop_guard patches mcp.tool at import time, so it must be
imported BEFORE any module that registers @mcp.tool() tools.
"""
from .core import mcp
from . import loop_guard  # noqa: F401  (must be first: installs the loop-guard monkey-patch)
from . import filesystem  # noqa: E402,F401  (tool registration side effect)
from . import code_tools  # noqa: E402,F401  (tool registration side effect)
from . import text_utils  # noqa: E402,F401  (tool registration side effect)
from . import network  # noqa: E402,F401  (tool registration side effect)
from . import archive_tools  # noqa: E402,F401  (tool registration side effect)

# Register loop guard tools (loop_check / report_loop via the raw decorator).
# This must happen after loop_guard is imported but the tools themselves are exempt,
# so calling register_loop_tools() here (after all imports) is safe and clearer.
loop_guard.register_loop_tools()


if __name__ == "__main__":
    mcp.run(transport="stdio")