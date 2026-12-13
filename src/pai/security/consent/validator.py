"""Checks that a consent record really belongs to the request it is used for."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pai.security.authorization.request import AuthorizationRequest

    from .models import ConsentRecord


class ConsentValidator:
    """Validates consent records against authorization requests."""

    @staticmethod
    def validate(record: ConsentRecord | None, request: AuthorizationRequest) -> bool:
        return bool(
            record
            and record.active()
            and record.subject == request.principal_key
            and record.plugin_id == request.plugin_id
            and record.permission == request.permission
        )
