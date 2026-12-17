# Local development

How to run every part of PAI from source on your own machine, with no release involved: the server, the device agent,
the Linux desktop app and the Android app. The README's Quick start is the short version; this is the longer one.

## What you need

| For | You need |
|---|---|
| server and device agent | Python 3.12 and [uv](https://docs.astral.sh/uv/) |
| desktop and Android apps | Flutter (see [`frontend/README.md`](../../frontend/README.md) for the platform toolchains) |
| Android on a phone | a USB cable and developer options with USB debugging on, or an emulator |

SQLite is the default database, so nothing else is required to start. NATS and Neo4j are optional.

## 1. The server

```bash
git clone https://github.com/ChethanPutran/PersonalAi-PAI.git && cd PersonalAi-PAI
uv sync                              # installs the locked dependencies into .venv
cp example.env .env
```

Edit `.env` and replace every placeholder. The two you must set:

```bash
openssl rand -hex 32        # → SECURITY__JWT_SECRET      (at least 32 characters, not a placeholder)
openssl rand -base64 32     # → SECURITY__ENCRYPTION_KEY
```
Add each LLM provider's own key (`LLM_PROVIDERS__AIROUTER__API_KEY` for the shipped `airouter` provider; `LLM_PROVIDERS__<ID>__API_KEY` for any other) for any LLM feature, and `PAI_ADMIN_EMAILS=you@example.com` so your account can open the
admin panel. All variables are explained in [`configuration-and-secrets.md`](../installation/configuration-and-secrets.md).

```bash
uv run pai                           # API on http://localhost:8000
# or, with auto-reload while you edit code:
uv run uvicorn pai.server.app:create_app --factory --reload
```

| What | URL |
|---|---|
| API docs | http://localhost:8000/docs |
| Health | http://localhost:8000/api/v1/system/health |
| Admin panel | http://localhost:8000/api/v1/system/admin |

**First account.** Register with an email that is in `PAI_ADMIN_EMAILS` (`POST /api/v1/auth/register`, or through the
app). That user becomes an admin on login.

**If it will not start**, the message is specific:

| Message | Fix |
|---|---|
| `SECURITY__JWT_SECRET is not set` / `too short` / `a placeholder value` | generate a real one as above |
| a pydantic error naming `SECURITY__ENCRYPTION_KEY` | set it in `.env` |
| `unknown key ...` with "did you mean" | a typo in `config/config.yaml` or `config/overrides.yaml`; check with `uv run pai-validate-config` |
| `ImportError ... greenlet` | `uv sync` again; the project depends on `sqlalchemy[asyncio]` |

Settings you change in the admin panel are saved to `config/overrides.yaml` (git-ignored). Delete a key there to fall
back to `config.yaml`.

## 2. The device agent (a second device, or the same machine)

The agent registers with the server as a device and runs plugins when asked. It is a separate package.

```bash
pip install ./device                 # or: uv pip install ./device
mkdir -p ~/.pai && cp device/pai-device.yaml ~/.pai/pai-device.yaml
#   edit: backend.url (http://localhost:8000), account.email, device.name
export PAI_SERVER_PASSWORD='the password of that account'
pai-device config show               # the settings it will use (the password is never shown)
pai-server                           # runs the agent
```
`pai-server` **is the agent**. `pai-device` is a terminal client for the same backend (catalogs, installs,
invocations, `pai-device update ...`). The full settings table is in [`device/README.md`](../../device/README.md).

Remote access is off by default: another of your devices cannot install or run plugins here until you turn on
`remote_access.install` and `remote_access.invoke` for this device (in the app, or in the config file).

To run an agent inside the server process for development, set `PAI_EMBED_AGENT=true` with `PAI_BACKEND_URL`,
`PAI_EMAIL` and `PAI_PASSWORD`.

## 3. The Linux desktop app

```bash
cd frontend
flutter pub get
flutter analyze
flutter run -d linux
```
The client reads the server address from `frontend/lib/.env` (`API_BASE_URL` and `WS_URL`). Point them at
`http://localhost:8000` and `ws://localhost:8000`. `flutter build linux` builds a release bundle.

## 4. The Android app

```bash
cd frontend
flutter pub get
flutter devices                       # find your phone or emulator
flutter run -d <device id>            # debug build with hot reload
flutter build apk --debug             # a debug APK to install by hand
```
- **Emulator:** the emulator cannot see your machine as `localhost`. In `frontend/lib/.env` use `10.0.2.2` instead of
  your machine's IP.
- **Real phone:** use your machine's LAN address (for example `192.168.1.20`) and make sure the phone is on the same
  network and that port 8000 is reachable. Current Android blocks plain `http://` to a real server, so for anything
  beyond local testing use `https://` (see [`deploy-gcp.md`](../installation/deploy-gcp.md)).
- A **debug** build does not need the release keystore. Only `flutter build apk --release` does, and a release build is
  what the update installer needs. Release signing is in [`update-setup.md`](../installation/update-setup.md).

## 5. Tests

See [`testing.md`](../developer_guides/testing.md). The short version:

```bash
uv run pytest tests -q -p no:cacheprovider \
  --ignore=tests/leaks --ignore=tests/consent \
  --ignore=tests/memory/test_memory.py --ignore=tests/tasks/test_task_fail_undelivered.py
uv run pytest tests/consent -q && uv run pytest tests/leaks -q
uv run pytest device/tests -q
cd frontend && flutter test
```

## 6. Trying the update system without a release

The real download path accepts only `https` from allow-listed hosts, so a local web server cannot stand in for GitHub.
That part needs a published dev release ([`update-setup.md`](../installation/update-setup.md), section 7). Everything else works
locally.

**Automated tests** cover verification, installers, restart and rollback with fake sources:
```bash
uv run pytest device/tests/update tests/update -q
```

**A signing round trip with a throwaway key.** This builds a signed manifest and checks it the way a client does, using
a key that exists only on your machine:

```bash
mkdir -p /tmp/updtest/rel/agent_v1.0.1-dev.1 /tmp/updtest/out && cd /tmp/updtest
pai-update-tool keygen > kg.out 2> kg.err             # a THROWAWAY key, not your real one
export PAI_UPDATE_SIGNING_KEY=$(grep '^PAI_UPDATE_SIGNING_KEY=' kg.out | sed 's/^[^=]*=//')
KID=$(grep -o '[0-9a-f]\{16\}' kg.err | head -1)      # key id
PUB=$(grep -o '[A-Za-z0-9+/]\{43\}=' kg.err | head -1) # public key

echo payload > agent.tar.gz                           # stands in for a built artifact
pai-update-tool describe --id agent --version 1.0.1-dev.1 \
  --out rel/agent_v1.0.1-dev.1/component.json \
  --artifact "linux:any:tar.gz:agent.tar.gz:https://github.com/o/r/releases/download/agent/v1.0.1-dev.1/agent.tar.gz" \
  --summary "local test"
pai-update-tool build --descriptors rel --out out --repository o/r --trusted-key "$KID=$PUB"

pai-update-tool verify out/dev.json --channel dev --trusted-key "$KID=$PUB"      # OK: dev sequence ...
pai-update-tool verify out/dev.json --channel stable --trusted-key "$KID=$PUB"   # error: wrong channel
pai-update-tool verify out/dev.json --channel dev                                # error: no trusted key signed it
pai-update-tool show out/dev.json                                                # what it offers (unverified view)
unset PAI_UPDATE_SIGNING_KEY
```
The last `verify` fails on purpose: without `--trusted-key` the tool uses the committed `trusted_keys.json`, which
does not contain your throwaway key. That is the fail-closed behaviour every client has.
Delete `/tmp/updtest` when you are done. **Never** use `keygen` output from a shared machine for the real signing key.

## 7. Dependencies and the lockfile

- `pyproject.toml` is what CI installs from (with pip). `uv.lock` is for `uv sync`. After a dependency change run
  `uv lock` and commit both.
- Dependabot opens weekly update PRs for the Python and Flutter dependencies and for GitHub Actions. After merging
  Python bumps, regenerate `uv.lock`.
- `sqlalchemy[asyncio]` (not plain `sqlalchemy`) is required: SQLAlchemy 2.1 no longer installs `greenlet` by itself.
- The device agent is a local package. `pip install -e ".[dev]"` cannot find `pai-device` on PyPI, so install
  `./device` first. `uv sync` handles it as a workspace member.

## 8. Before you open a PR

```bash
python3 scripts/check_commit_msg.py --range "origin/voice-enabled-features..HEAD"   # commit messages
pai-sync-versions && pai-check-plugin-versions                                       # versions in sync
pai-validate-config                                                                  # config files valid
```
Enable the local commit hook once: `git config core.hooksPath .githooks && git config commit.template .gitmessage`.
What each CI check does and how to read a failure: [`ci-workflows.md`](../developer_guides/ci-workflows.md).
