"""A permission granted to a subject for a plugin on a device, with its expiry."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from pai.common.enums.permission import PermissionAction, PermissionResource, PolicySubject


@dataclass
class PermissionGrant:
    subject: PolicySubject
    plugin_id: str
    device_id: str
    resource: PermissionResource
    actions: set[PermissionAction]
    granted: bool = True
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    scopes: list[str] = field(default_factory=list)
    constraints: dict[str, object] = field(default_factory=dict)

    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def is_valid(self) -> bool:
        return self.granted and (self.expires_at is None or datetime.now(UTC) < self.expires_at)
