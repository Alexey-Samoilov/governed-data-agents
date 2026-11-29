"""pg-governance-mcp — an MCP server that gives AI agents governed access to PostgreSQL.

Each tool call runs under the calling agent's own database role, so the database's GRANTs are
the agent's permissions — not the prompt, and not the orchestrator's good intentions.
"""

__version__ = "0.1.0"
