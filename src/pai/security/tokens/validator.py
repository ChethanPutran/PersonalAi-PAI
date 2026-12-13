"""Validates an action token: signature, expiry and that it is bound to the expected call."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .issuer import TokenIssuer


class TokenValidator:
    """Checks tokens made by a TokenIssuer."""

    def __init__(self, issuer: TokenIssuer) -> None:
        self.issuer = issuer

    def validate(
        self,
        token: str,
        subject: str | None = None,
        plugin_id: str | None = None,
        permission: str | None = None,
        action: str | None = None,
        resource: str | None = None,
        capability: str | None = None,
        device_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        data = self.issuer.decode_verify(token)
        if datetime.now(UTC) >= datetime.fromisoformat(data["expires_at"]):
            raise ValueError("Token expired")
        for key, expected in (
            ("subject", subject),
            ("plugin_id", plugin_id),
            ("permission", permission),
            ("action", action),
            ("resource", resource),
            ("capability", capability),
            ("device_id", device_id),
            ("task_id", task_id),
        ):
            if expected is not None and data.get(key) != expected:
                raise ValueError(f"Token {key} mismatch")
        return data
