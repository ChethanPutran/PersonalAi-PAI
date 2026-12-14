# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for a security problem.

Report it privately through GitHub: open the repository's **Security** tab, choose
**Report a vulnerability** (private vulnerability reporting). Include what you found, how to
reproduce it, the version or commit, and the impact you expect.

You can expect an acknowledgement within a few days. We will keep you updated while we fix it and
credit you in the release notes if you wish.

## Supported versions

Only the latest release and the current `main` branch receive security fixes.

## Scope

In scope: the backend (`src/pai`), the device agent (`device/`), the Flutter app (`frontend/`),
the plugin registry and the Docker/deploy files. Particularly interesting: authentication and
device credentials, the confirmation/authorization gates, remote access switches, prompt
injection that bypasses `PromptGuard` or `MemoryGuard`, and plugin sandboxing.

Out of scope: findings that need a user to disable a security setting on purpose, and
vulnerabilities in third-party services we only call.

## Never share secrets

Do not put API keys, passwords, tokens or `.env` contents in a report, issue or pull request.
The security model is described in [`src/pai/security/README.md`](src/pai/security/README.md).
