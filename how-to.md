Projects: llama-router-server, mcp_tools/runner, mcp_tools/tools_server
Restart order: runner, then MCP server, then model
Rebuild after editing server.py: docker compose up -d --build in tools_server
Rebuild the sandbox image after changing its packages: docker build -t sandbox-python:libs ./mcp_tools/sandbox-pillow

If you run into problems later, paste the output of docker logs --tail 20 for the affected container and I'll help you track it down.
