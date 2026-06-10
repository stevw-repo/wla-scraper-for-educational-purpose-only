"""Local, network-free JWT expiry checks for the x-umu-token.

The token is an HS256 JWT with a ~1-hour ``exp``. We decode the payload (no
signature verification) so the tool can say "token is about to die, re-mint it"
before spending an API request. Credential-name-agnostic: pass any token string.
"""

from __future__ import annotations

import base64
import json
import time


def looks_like_jwt(value: str) -> bool:
    """Cheap structural check: three non-empty dot-separated segments."""
    if not value:
        return False
    parts = value.split(".")
    return len(parts) == 3 and all(parts)


def decode_payload(token: str) -> dict | None:
    """Base64url-decode the JWT payload segment without verifying the signature."""
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return None


def token_status(token: str, skew_seconds: int = 60) -> dict:
    """Return ``{valid, reason, expires_at}`` for a token, treating near-expiry
    (within ``skew_seconds``) as invalid."""
    payload = decode_payload(token) if token else None
    if not payload:
        return {"valid": False, "reason": "invalid_token", "expires_at": None}
    exp = payload.get("exp", 0)
    expires_at = (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp)) if exp else None
    )
    if not exp or time.time() > exp - skew_seconds:
        return {"valid": False, "reason": "token_expired", "expires_at": expires_at}
    return {"valid": True, "reason": None, "expires_at": expires_at}
