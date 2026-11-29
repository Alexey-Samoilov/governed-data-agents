# One image for both the MCP server (default command) and the agent runtime (python -m govagents).
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# cryptography is held at 46.x: the 47+ aarch64 wheels need CPU features that some virtualised
# arm64 hosts lack (the process dies with SIGILL). Raise the bound once your hosts are fine with it.
RUN pip install --no-cache-dir ".[server,agents,anthropic]" "cryptography>=46.0.3,<47" \
    && useradd --uid 65532 --no-create-home app
COPY team.yaml ./
COPY skills ./skills

USER 65532
EXPOSE 8765
CMD ["python", "-m", "pgmcp"]
