"""Caller authentication: shared token + header, and per-agent JWTs (keys generated at runtime)."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from govagents.identity import JwtIdentity, TokenIdentity
from pgmcp.auth import AuthFailure, resolve_agent, verify_agent_jwt

NOW = 1_800_000_000.0


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    return pem, key.public_key()


def verify(public_key, header, *, now=NOW, issuer="dev", audience="pg-governance-mcp"):
    return verify_agent_jwt(header, key_resolver=lambda t: public_key, issuer=issuer, audience=audience, now=now)


def test_valid_agent_token(keypair):
    pem, pub = keypair
    ident = JwtIdentity(private_key_pem=pem, kid="k1", issuer="dev", audience="pg-governance-mcp")
    claims = verify(pub, f"Bearer {ident.token_for('dq', now=NOW)}")
    assert claims["agent_id"] == "dq" and claims["sub"] == "agent:dq"


@pytest.mark.parametrize("kwargs, reason", [
    ({"now": NOW + 3600}, "expired"),
    ({"issuer": "someone-else"}, "InvalidIssuerError"),
    ({"audience": "another-api"}, "InvalidAudienceError"),
])
def test_rejected_tokens(keypair, kwargs, reason):
    pem, pub = keypair
    token = JwtIdentity(private_key_pem=pem, kid="k1", issuer="dev", audience="pg-governance-mcp").token_for("dq", now=NOW)
    with pytest.raises(AuthFailure, match=reason):
        verify(pub, f"Bearer {token}", **kwargs)


def test_symmetric_and_unsigned_tokens_are_never_accepted(keypair):
    _, pub = keypair
    claims = {"iss": "dev", "aud": "pg-governance-mcp", "sub": "agent:lead", "agent_id": "lead", "exp": NOW + 60}
    hs = jwt.encode(claims, "x" * 32, algorithm="HS256")
    with pytest.raises(AuthFailure):
        verify(pub, f"Bearer {hs}")
    unsigned = jwt.encode(claims, None, algorithm="none")
    with pytest.raises(AuthFailure):
        verify(pub, f"Bearer {unsigned}")
    with pytest.raises(AuthFailure, match="no bearer"):
        verify(pub, "Basic abc")


def test_token_mode_names_the_agent_by_header():
    token = "s" * 32
    headers = TokenIdentity(token).headers_for("steward")
    assert resolve_agent(headers, mode="token", token=token, verify=None) == "steward"
    assert resolve_agent({**headers, "Authorization": "Bearer nope"}, mode="token", token=token, verify=None) is None
    # an unconfigured server admits nobody
    assert resolve_agent(headers, mode="token", token="", verify=None) is None


def test_jwt_mode_ignores_a_forged_agent_header(keypair):
    pem, pub = keypair
    ident = JwtIdentity(private_key_pem=pem, kid="k1", issuer="dev", audience="pg-governance-mcp")
    headers = {**ident.headers_for("steward"), "X-Agent-Id": "lead"}
    agent = resolve_agent(headers, mode="jwt", token="", verify=lambda h: verify(pub, h, now=time.time()))
    assert agent == "steward"
    assert resolve_agent({"X-Agent-Id": "lead"}, mode="jwt", token="", verify=lambda h: verify(pub, h)) is None
