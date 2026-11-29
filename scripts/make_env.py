"""Create .env from .env.example with random local secrets (stdlib only). Keeps an existing .env."""

import pathlib
import secrets
import sys

root = pathlib.Path(__file__).resolve().parent.parent
env, example = root / ".env", root / ".env.example"
if env.exists():
    sys.exit(".env already exists — kept as is")
values = {
    "DB_ADMIN_PASSWORD": secrets.token_urlsafe(18),
    "MCP_DB_PASSWORD": secrets.token_urlsafe(18),
    "PGMCP_TOKEN": secrets.token_urlsafe(32),
}
lines = []
for line in example.read_text(encoding="utf-8").splitlines():
    key = line.split("=", 1)[0]
    lines.append(f"{key}={values[key]}" if key in values and line.strip().endswith("=") else line)
env.write_text("\n".join(lines) + "\n", encoding="utf-8")
env.chmod(0o600)
print("wrote .env with random local secrets — add your LLM provider there to run the LLM-driven team")
