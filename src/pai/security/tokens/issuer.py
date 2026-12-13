"""Short-lived HMAC-signed tokens that bind one authorized action (not the login JWT)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest


class TokenIssuer:
    """Issues and verifies HMAC-SHA256 signed action tokens."""

    def __init__(self, secret: bytes | None = None, ttl_seconds: int = 300) -> None:
        self.secret = secret or os.urandom(32)
        self.ttl_seconds = ttl_seconds

    def issue(self, request: AuthorizationRequest, permission: str, scope_result: Any, risk: Any) -> str:
        now = datetime.now(UTC)
        data = {
            "token_id": str(uuid4()),
            "subject": request.subject.key,
            "on_behalf_of": [a.key for a in request.on_behalf_of],
            "plugin_id": request.plugin_id,
            "permission": request.permission,
            "action": request.action.value,
            "resource": request.resource.uri,
            "task_id": request.task_id,
            "capability": request.capability,
            "device_id": request.target_device_id,
            "request_id": request.request_id,
            "issued_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=self.ttl_seconds)).isoformat(),
            "scope": dict(scope_result.effective_scope),
            "risk": str(getattr(risk, "level", "low")),
        }
        payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        sig = hmac.new(self.secret, payload, hashlib.sha256).digest()
        return (
            base64.urlsafe_b64encode(payload).decode().rstrip("=")
            + "."
            + base64.urlsafe_b64encode(sig).decode().rstrip("=")
        )

    def decode_verify(self, token: str) -> dict[str, Any]:
        payload_b64, sig_b64 = token.split(".", 1)
        payload = base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4))
        sig = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
        expected = hmac.new(self.secret, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("Invalid token signature")
        data: dict[str, Any] = json.loads(payload)
        return data
