"""Account states and how new accounts may be created (PAI-SEC-016).

Kept in ``pai.common.enums`` so the storage and configuration layers can use them without importing the API layer.
"""

from enum import StrEnum


class AccountStatus(StrEnum):
    """Whether an account may sign in. The value is what ``users.status`` stores."""

    ACTIVE = "active"
    PENDING = "pending"  # registered without an invite on a server that wants new accounts approved by an admin


class RegistrationMode(StrEnum):
    """Who may create an account at ``POST /auth/register`` (derived from the settings; an invite code always works)."""

    OPEN = "open"  # anyone; the account works at once
    APPROVAL = "approval"  # anyone; the account waits for an admin unless an invite code came with it
    INVITE_ONLY = "invite_only"  # only with an invite code (the very first account, the bootstrap admin, excepted)
