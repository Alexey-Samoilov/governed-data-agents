"""Who is calling: a shared bearer token + agent header, or the agent's own signed JWT.

Two modes (``PGMCP_AUTH``):

* ``token`` — ``Authorization: Bearer <PGMCP_TOKEN>`` authenticates the orchestrator, and the agent
  is named by the ``X-Agent-Id`` header. Simple, but the orchestrator is trusted to name the agent
  honestly (it sets the header from its own config — never from model output).
* ``jwt`` — every agent presents its OWN short-lived RS256 token. The signature is verified against
  a JWKS (URL or file), plus ``iss``, ``aud``, ``exp``, ``nbf`` and ``sub``; the agent is the
  ``agent_id`` claim and ``X-Agent-Id`` is IGNORED, so a forged header grants nothing.

Failures carry a reason class only — never the token or a claim value.
"""

from __future__ import annotations

import hmac
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

import jwt

LOG = logging.getLogger("pgmcp.auth")

AGENT_HEADER = "X-Agent-Id"
AGENT_CLAIM = "agent_id"
#: Only asymmetric signatures; "none" and HS* are never accepted.
JWT_ALGORITHMS = ("RS256",)
#: Tolerated clock skew for ``nbf`` (``exp`` is strict).
NBF_LEEWAY_S = 30


class AuthFailure(Exception):
    """The caller could not be authenticated (the message is a reason class, never a secret)."""


def verify_agent_jwt(
    auth_header: str,
    *,
    key_resolver: Callable[[str], Any],
    issuer: str,
    audience: str,
    now: float,
) -> dict:
    """Verify ``Authorization: Bearer <JWT>`` and return its claims (pure; the clock is injected)."""
    scheme, _, token = (auth_header or "").strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise AuthFailure("no bearer token")
    try:
        key = key_resolver(token)
        claims = jwt.decode(
            token,
            key,
            algorithms=list(JWT_ALGORITHMS),
            issuer=issuer,
            audience=audience,
            options={
                "verify_signature": True,
                "verify_exp": False,  # checked below against the injected clock
                "verify_nbf": False,
                "verify_iat": False,
                "require": ["exp", "iss", "aud", "sub"],
            },
        )
    except Exception as exc:  # noqa: BLE001 - every PyJWT / JWKS error is one closed door
        raise AuthFailure(type(exc).__name__) from None
    try:
        exp = float(claims["exp"])
        nbf = float(claims.get("nbf", 0) or 0)
    except (TypeError, ValueError):
        raise AuthFailure("bad time claims") from None
    if exp <= now:
        raise AuthFailure("expired")
    if nbf > now + NBF_LEEWAY_S:
        raise AuthFailure("not yet valid")
    if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
        raise AuthFailure("no subject")
    return claims


def resolve_agent(
    headers: Mapping[str, str],
    *,
    mode: str,
    token: str,
    verify: Callable[[str], dict],
) -> str | None:
    """The calling agent's id, ``""`` when the caller is authenticated but unnamed, ``None`` when not
    authenticated at all."""
    auth = headers.get("Authorization", "") or ""
    if mode == "jwt":
        try:
            claims = verify(auth)
        except AuthFailure as exc:
            LOG.info("auth=jwt outcome=unauthorized reason=%s", exc)
            return None
        agent = claims.get(AGENT_CLAIM)
        return agent.strip() if isinstance(agent, str) else ""
    if not token or not hmac.compare_digest(auth.encode(), f"Bearer {token}".encode()):
        return None
    return (headers.get(AGENT_HEADER) or "").strip()


class JwksKeyResolver:
    """Signing-key lookup by the token's ``kid`` from a JWKS URL (cached) or a local JWKS file."""

    def __init__(self, *, url: str = "", path: str = "") -> None:
        if bool(url) == bool(path):
            raise ValueError("exactly one of a JWKS url or a JWKS file is required")
        self._client = jwt.PyJWKClient(url, cache_keys=True, lifespan=300) if url else None
        self._set = None
        if path:
            with open(path, encoding="utf-8") as fh:
                self._set = jwt.PyJWKSet.from_dict(json.load(fh))

    def __call__(self, token: str) -> Any:
        if self._client is not None:
            return self._client.get_signing_key_from_jwt(token).key
        kid = jwt.get_unverified_header(token).get("kid")
        for key in self._set.keys:
            if key.key_id == kid:
                return key.key
        raise AuthFailure("unknown kid")
