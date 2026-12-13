"""Error hierarchy of the update system. Every error has a stable machine-readable ``code``."""

from __future__ import annotations


class UpdateError(Exception):
    code = "update_error"


class ManifestError(UpdateError):
    """The manifest is malformed, for another channel, or unusable."""

    code = "bad_manifest"


class SignatureError(ManifestError):
    """No trusted key signed the manifest (or the signature is wrong)."""

    code = "bad_signature"


class NoTrustedKeys(SignatureError):
    """Nothing to verify against: updates are refused (fail closed) until a trusted key is configured."""

    code = "no_trusted_keys"


class ReplayError(ManifestError):
    """The manifest is older than one already seen (rollback / replay attack, or a stale mirror)."""

    code = "manifest_replay"


class ExpiredError(ManifestError):
    """The manifest passed its expiry date (freeze attack, or the publisher stopped refreshing it)."""

    code = "manifest_expired"


class DownloadError(UpdateError):
    code = "download_failed"


class IntegrityError(UpdateError):
    """Size or sha256 of a downloaded file does not match the signed manifest."""

    code = "integrity_failed"


class UnsafeArchiveError(IntegrityError):
    """An archive tried to write outside its target, or is a bomb."""

    code = "unsafe_archive"


class InstallError(UpdateError):
    code = "install_failed"


class HealthCheckFailed(UpdateError):
    code = "health_check_failed"


class PolicyBlocked(UpdateError):
    """The user's policy (pinned version, window, disabled component) forbids this action."""

    code = "policy_blocked"
