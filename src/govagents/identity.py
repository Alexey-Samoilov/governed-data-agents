"""How an agent proves who it is to the MCP server.

* ``token`` (default): the orchestrator authenticates with the shared bearer token and names the
  agent in ``X-Agent-Id``. The name comes from the team config — never from model output.
* ``jwt``: each agent gets its own short-lived RS256 token (``sub`` = ``agent:<id>``, claim
  ``agent_id``). The server verifies it against the JWKS and ignores ``X-Agent-Id``.
  :func:`generate_dev_keys` makes a local key pair for the demo; in production the tokens come
  from your IdP (client-credentials per agent) and the server reads the IdP's JWKS URL.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

import jwt


class Identity(Protocol):
    mode: str

    def headers_for(self, agent_id: str) -> dict[str, str]: ...


class TokenIdentity:
    mode = "token"

    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("PGMCP_TOKEN is required in token mode")
        self._token = token

    def headers_for(self, agent_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "X-Agent-Id": agent_id}


class JwtIdentity:
    mode = "jwt"

    def __init__(self, *, private_key_pem: bytes, kid: str, issuer: str, audience: str, ttl_s: int = 300) -> None:
        self._key = private_key_pem
        self._kid = kid
        self._issuer = issuer
        self._audience = audience
        self._ttl = ttl_s
        self._cache: dict[str, tuple[str, float]] = {}

    def token_for(self, agent_id: str, *, now: float | None = None) -> str:
        now = time.time() if now is None else now
        cached = self._cache.get(agent_id)
        if cached and cached[1] - now > 30:
            return cached[0]
        exp = now + self._ttl
        token = jwt.encode(
            {"iss": self._issuer, "aud": self._audience, "sub": f"agent:{agent_id}", "agent_id": agent_id,
             "iat": int(now), "nbf": int(now), "exp": int(exp), "jti": uuid.uuid4().hex},
            self._key, algorithm="RS256", headers={"kid": self._kid},
        )
        self._cache[agent_id] = (token, exp)
        return token

    def headers_for(self, agent_id: str) -> dict[str, str]:
        # X-Agent-Id is sent too, but a jwt-mode server ignores it — the token is the identity.
        return {"Authorization": f"Bearer {self.token_for(agent_id)}", "X-Agent-Id": agent_id}


def identity_from_env(env: Mapping[str, str] | None = None) -> Identity:
    env = os.environ if env is None else env
    mode = (env.get("AGENT_AUTH") or "token").strip().lower()
    if mode == "jwt":
        key_path = env.get("AGENT_SIGNING_KEY") or "keys/agent-signing.pem"
        pem = Path(key_path).read_bytes()
        return JwtIdentity(
            private_key_pem=pem,
            kid=_kid_for(pem),
            issuer=env.get("AGENT_JWT_ISSUER") or "govagents-dev",
            audience=env.get("AGENT_JWT_AUDIENCE") or "pg-governance-mcp",
        )
    return TokenIdentity(env.get("PGMCP_TOKEN") or "")


def _kid_for(private_pem: bytes) -> str:
    from cryptography.hazmat.primitives import hashes, serialization

    key = serialization.load_pem_private_key(private_pem, password=None)
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    digest = hashes.Hash(hashes.SHA256())
    digest.update(der)
    return digest.finalize().hex()[:16]


def generate_dev_keys(directory: str | Path) -> tuple[Path, Path]:
    """Write ``agent-signing.pem`` (private, 0600) and ``jwks.json`` (public) for local JWT mode."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    pem_path = out / "agent-signing.pem"
    pem_path.write_bytes(pem)
    pem_path.chmod(0o600)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": _kid_for(pem), "use": "sig", "alg": "RS256"})
    jwks_path = out / "jwks.json"
    jwks_path.write_text(json.dumps({"keys": [jwk]}, indent=2), encoding="utf-8")
    return pem_path, jwks_path
