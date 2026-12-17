# Configuration and secrets

Where each setting lives, which secrets the server needs, how to generate them, and which of them the code
actually uses today. For a short overview see the Configuration section of the [`README`](../../README.md).

## The three places settings come from

| Source | Holds | Edited by | In git? |
|---|---|---|---|
| `config/config.yaml` | all non-secret settings | you, by hand | yes |
| `config/overrides.yaml` | what you saved in the admin panel (**Settings**) | the admin panel | no (ignored) |
| `.env` (or real environment variables) | **secrets only** | you, by hand | no (ignored) |

- `overrides.yaml` is deep-merged **over** `config.yaml` at startup. Delete a key from it to fall back to `config.yaml`.
- The `Config` model loads **only YAML**. Secrets are read separately by `SecretSettings` (`src/pai/config/app.py`)
  from `.env` and the process environment.
- An **unknown key anywhere in the YAML is an error** at startup, with a "did you mean ...?" hint. Check the files
  without starting the server: `pai-validate-config`. CI runs the same check.
- The admin panel never shows or saves a secret. Secrets live in `.env` only.
- Some settings can be applied to a running server (`POST /system/reload`): models, routes and prices, `voice`,
  `llm_cost.initial_credits_usd` and `admin.history_retention_days`. Everything else needs a restart, and the
  panel tells you which.

## Secrets (`.env`)

Start from `example.env`: `cp example.env .env`, then replace **every** placeholder.

| Variable | Required | Used for |
|---|---|---|
| `SECURITY__JWT_SECRET` | **yes** | signs login tokens (HS256) |
| `SECURITY__ENCRYPTION_KEY` | **yes** | reserved: required to exist, nothing encrypts with it yet |
| `LLM_PROVIDERS__<ID>__API_KEY` | for any LLM feature | one per `llm_providers` entry, read ONLY by that provider (or the variable its `api_key_env` names): `LLM_PROVIDERS__AIROUTER__API_KEY` for `airouter`, `LLM_PROVIDERS__LOCAL__API_KEY` for `local` (optional; none = no `Authorization` header) |
| `LLM_PROVIDER__API_KEY` | deprecated | the old shared key: read only by `airouter` while its own variable is unset, and by a provider from an old `llm_provider` block, each with a startup warning naming the variable to set |
| `DATABASE__PASSWORD` | no (default empty) | database password, if the database has one |
| `REDIS__PASSWORD` | no | Redis password |
| `NATS__USERNAME`, `NATS__PASSWORD`, `NATS__TOKEN` | no | only if you use NATS |
| `NEO4J__URL`, `NEO4J__USERNAME`, `NEO4J__PASSWORD` | no | only if you use the knowledge graph |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | no | S3 storage, if used |

The server **refuses to start** if `SECURITY__JWT_SECRET` or `SECURITY__ENCRYPTION_KEY` is missing.

### Generating the two required values

```bash
openssl rand -hex 32        # SECURITY__JWT_SECRET      64 hex characters
openssl rand -base64 32     # SECURITY__ENCRYPTION_KEY  44 characters
```
Without `openssl`:
```bash
python3 -c "import secrets,base64; print(secrets.token_hex(32)); print(base64.b64encode(secrets.token_bytes(32)).decode())"
```
`deploy/gcp/init-env.sh` generates both for a Google Cloud deployment.

### `SECURITY__JWT_SECRET`
- Login tokens are signed with it. There is **no default**: `create_app` calls `configure_jwt_secret`, which refuses a
  missing value, a known placeholder (`change-me-in-production`, `replace-me`, ...) and anything under **32
  characters**. The error says how to generate one.
- Scripts and unit tests that run without a server read the same variable the first time a token is made or checked.
- `PAI_JWT_SECRET` is **no longer read**.
- Changing it signs everyone out once. That is the right response to a leak.
- Every placeholder in `example.env` must be replaced. A value that merely looks like a placeholder is not always
  caught.

### `SECURITY__ENCRYPTION_KEY`
Required so a deployment already has one when encryption at rest is added. **Nothing uses it yet.** Once data is
encrypted with it, never rotate it: the old data becomes unreadable.

### Token lifetime
Tokens last **7 days**, set by `PAI_JWT_EXPIRES_MINUTES` (default `10080`). The config key
`security.authentication.access_token_expire_minutes` (30 in `config.yaml`) is **not used**: there is no refresh flow
yet, so applying it would sign users out every 30 minutes. `refresh_token_expiration_days` is not used either.

## Other environment variables the server reads

| Variable | Default | Meaning |
|---|---|---|
| `PAI_ADMIN_EMAILS` | empty | comma-separated emails promoted to admin on login |
| `PAI_ADMIN_TEST_CAPABILITIES` | off | `1`/`true` turns on the admin tester's test capabilities (development only) |
| `PAI_CHAT_TIMEOUT_SECONDS` | `600` | how long a chat request may run |
| `PAI_JWT_EXPIRES_MINUTES` | `10080` | token lifetime, see above |
| `PAI_EMBED_AGENT` | unset | `true` runs a device agent inside the backend process; also starts if `PAI_BACKEND_URL`, `PAI_EMAIL` and `PAI_PASSWORD` are all set |
| `OPENAI_API_KEY` | unset | fallback key for OpenAI voice engines |
| `AIROUTER_API_KEY` | unset | fallback key for the AIRouter voice engine |
| `FIREBASE_CREDENTIALS` | unset | path to the Firebase service-account key for push notifications (the server's credential: never commit it or upload it to GitHub; it is not the app's `google-services.json`, see [update-setup](update-setup.md#firebase-files-two-different-files-two-different-places)) |

## Device agent and updates

| Area | Where to look |
|---|---|
| Device agent (`PAI_BACKEND_URL`, `PAI_SERVER_EMAIL`, `PAI_SERVER_PASSWORD`, `PAI_HOME`, `PAI_REMOTE_*` and more) | the table in [`device/README.md`](../../device/README.md) and `device/pai-device.yaml` |
| Automatic updates (`update:` in `config.yaml`, `PAI_UPDATE_*`, `PAI_APP_ROOT`) | [`update-setup.md`](update-setup.md) |
| Docker deployment | `deploy/gcp/.env.example` and [`deploy-gcp.md`](deploy-gcp.md) |

## Rules of thumb
- Never commit `.env`. It is git-ignored; keep it that way.
- Use different secrets for each environment (your laptop, a server, CI).
- CI uses throwaway values written in the workflow file. They are not secrets and must not be reused anywhere real.
- If a secret leaks, rotate it. For `SECURITY__JWT_SECRET` that means a new value and a restart.
- To get help with a setup, share variable **names** and error messages, never the values.
