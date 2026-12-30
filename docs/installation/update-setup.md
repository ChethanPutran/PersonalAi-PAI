# Setting up automatic updates

This is the checklist to get the update system running: what to do once, what to do per device, and how to publish
and test your first release. How it works inside (trust model, manifest format, rollback) is in
[`device/src/pai_update/README.md`](../../device/src/pai_update/README.md).

> **Status:** the code and its tests are in place (`device/tests/update`, `tests/update`). A real release has
> **not** been published yet, so the download-and-install path has not run against GitHub end to end. The Flutter
> (Dart/Kotlin) update code has not been compiled. Treat the first dev release as the real test.

## How it fits together

```
you push a tag  ──►  release-components.yml   builds the artifacts, uploads them to a GitHub release
                ──►  update-manifest.yml      signs stable.json / beta.json / dev.json  (needs YOUR approval)
every client    ──►  checks the signed manifest, verifies it, downloads, verifies the file, installs, restarts
                     and rolls back by itself if the new version does not stay up
```

Only the **signature** is trusted. Without a trusted key nothing is ever installed.

## Checklist

| # | One-time step | Where | Done? |
|---|---|---|---|
| 1 | Generate the signing key | your machine | |
| 2 | Create the `update-signing` environment and secret | GitHub | |
| 3 | Put the **public** key in the clients | repo (committed) | key `47e69bc7e6bf6b3f` is committed |
| 4 | Check the repository settings | GitHub | |
| 5 | Create the Android release keystore, and optionally add `google-services.json` for push (only for `app/` releases) | your machine + GitHub | |
| 6 | Turn updates on per device | each device | |
| 7 | Publish a test release on the `dev` channel | git tag | |

---

## 1. Generate the signing key

Do this **on your own machine**, never in a chat or a cloud session.

```bash
git clone https://github.com/ChethanPutran/PersonalAi-PAI.git && cd PersonalAi-PAI
pip install ./device
pai-update-tool keygen
```

| Output | What it is | What to do |
|---|---|---|
| stdout `PAI_UPDATE_SIGNING_KEY=...` | the **private seed** | into a password manager, nowhere else. Shown once. |
| stderr: key id and public key | safe to share and commit | step 3 |

Clear your terminal scrollback afterwards.

## 2. Store the seed in GitHub

1. Repo → **Settings → Environments → New environment**, named exactly `update-signing`.
2. **Required reviewers:** add yourself. Every signing run then waits for your **Approve** click.
3. **Deployment branches:** *Selected branches* → your default branch (`main`). The signing
   workflow runs from the default branch.
4. **Environment secrets → Add secret**: name `PAI_UPDATE_SIGNING_KEY`, value is the seed (no spaces, no quotes).

The signing job is the only job that can read this secret. Never put it in a normal repository secret or a file.

## 3. Trust the public key in the clients

The public key is safe to commit. It goes in two places (both already contain key `47e69bc7e6bf6b3f`):

`device/src/pai_update/trusted_keys.json` (backend, device agent, desktop app, sidecar):
```json
{"keys": {"<key id>": "<public key>"}, "revoked": []}
```

`frontend/lib/updates/trusted_keys.dart` (Android and the Flutter desktop app):
```dart
const Map<String, String> kTrustedUpdateKeys = {
  '<key id>': '<public key>',
};
```

The key id must be the first 16 hex characters of the SHA-256 of the raw public key. A mismatch is rejected.
A client only trusts keys that were in the build it is running, so ship a key **before** you sign with it.

## 4. Repository settings

- **Default branch:** `main`. Release tags must point at the tip of the default branch
  (`release-components.yml` checks this, so an old commit cannot be released under a new version).
- **Actions permissions:** Settings → Actions → General → allow GitHub Actions to run. The workflows declare their
  own token permissions (`contents: write` where they publish), so the repo-wide default does not need changing,
  unless an organization policy forbids workflows from writing releases.
- **Container images (backend releases only):** the backend image goes to `ghcr.io`. After the first push, set the
  package to *public* if your servers pull without logging in.
- **Branch protection:** if you require status checks, remember `tests` is path-filtered. A skipped check stays
  "pending" and can block a docs-only PR.

## 5. Android release keystore (only needed for `app/` releases)

Phones refuse an update that is signed with a different key, so this key must be the same for every release.

```bash
keytool -genkeypair -v -keystore pai-release.jks -alias pai -keyalg RSA -keysize 4096 -validity 10000
base64 -w0 pai-release.jks
```

Add these repository secrets: `ANDROID_KEYSTORE_B64` (the base64 output), `ANDROID_KEYSTORE_PASSWORD`,
`ANDROID_KEY_ALIAS` (`pai` above), `ANDROID_KEY_PASSWORD`.

**Back up the `.jks` file and its passwords.** If you lose them, everyone has to uninstall and reinstall.
Skip this step for `agent/` and `backend/` test releases: they do not build an APK.

### Firebase files: two different files, two different places

Push notifications use two Firebase files. They look alike and are not interchangeable.

| File | What it is | Where it goes | Secret? |
|---|---|---|---|
| `google-services.json` | The Android app's client config (has `client[].client_info.android_client_info.package_name`) | `frontend/android/app/` (gitignored); in CI the repository secret `GOOGLE_SERVICES_JSON_B64` | Not a credential, but keep it out of git |
| Service account key (for example `pai_sak.json`; has `"type": "service_account"` and a `private_key`) | The **server's** credential for sending pushes | the backend only: `FIREBASE_CREDENTIALS=<host path>` in `.env`, mounted by `compose.yaml` as `/run/secrets/pai_sak.json` | **Yes. Never upload it to GitHub secrets, never commit it** |

To get `google-services.json`: Firebase console, Project settings, Your apps, the Android app (package name
`com.example.pai_mobile`, the `applicationId` in `frontend/android/app/build.gradle.kts`; add the app if it is missing),
Download `google-services.json`. Check it, then store it as one line (a pasted multi-line command breaks):

```bash
python3 -I -c "import json,sys; d=json.load(open(sys.argv[1])); print([c['client_info']['android_client_info']['package_name'] for c in d['client']])" frontend/android/app/google-services.json
base64 -w0 frontend/android/app/google-services.json | gh secret set GOOGLE_SERVICES_JSON_B64 -R <owner>/<repo>
```

The check must print `['com.example.pai_mobile']`. The secret is optional: without it `release-components` builds the APK with push
notifications off and prints a warning, and the app still starts (`main.dart` catches the missing Firebase config).
The workflow writes the file for the build and deletes it afterwards. Local builds need the file at the path above.

---

## 6. Turn updates on per component

### Server (backend)

`config/config.yaml`:
```yaml
update:
  enabled: true
  channel: stable          # stable | beta | dev
  check_interval_hours: 6
  # components:
  #   backend: {auto_install: false}        # report only, never install this component
  #   "plugin:desktop": {channel: beta}
```
- The server **reports** a new backend version, and installs it itself only when started under
  `pai-update-launcher` (so the restart really starts the new version). Otherwise it stays in report mode.
- Plugins in the registry update automatically (`update.auto_update_plugins`); a plugin nobody installed is never added.
- Status: `GET /api/v1/updates/status`, `POST /api/v1/updates/check`, `/install`, `/rollback`, and the Updates
  screen in the app. The server also relays the verified manifest to your devices (`GET /api/v1/updates/manifest`).

### Server in Docker (Google Cloud VM)

The backend container never updates itself. The optional **`pai-updater` sidecar** pulls image *digests* that the
signed manifest names:
```bash
cd deploy/gcp
# in .env: PAI_DEPLOY_DIR=<absolute path of this folder>, PAI_UPDATE_IMAGE=ghcr.io/<owner>/<repo>-backend,
#          PAI_UPDATE_CHANNEL=stable
docker compose --profile updater up -d
```
It needs the Docker socket, which is root-equivalent on that VM. If you do not want that trade-off, leave the
profile off and update with `git pull && docker compose up -d --build`.

### Device agent (Linux)

```bash
pip install ./device
pai-device update status        # what is installed, what is available, last check
pai-device update check         # check now
pai-device update install       # install what was found
pai-device update rollback
```
Settings (environment): `PAI_UPDATE_ENABLED` (true), `PAI_UPDATE_CHANNEL` (stable), `PAI_UPDATE_INTERVAL_HOURS` (6),
`PAI_UPDATE_AUTO_PLUGINS` (true), `PAI_UPDATE_REPOSITORY`. Run the agent under `pai-update-launcher` so it
restarts into a new version (exit code 75 means "restart me").

### Linux desktop app

`pai-desktop-update install` on a machine without the app does the first install (newest release of the channel,
signed and verified like an update) and writes the menu entry; `setup` adopts a bundle you unpacked yourself instead.
Then the menu entry runs the updater. A GUI app is never restarted under you: updates are staged while it runs and
applied the next time you start it.
```bash
PAI_UPDATE_CHANNEL=dev pai-desktop-update install   # first install (or update) from the dev channel
pai-desktop-update setup ...    # alternative: adopt an unpacked bundle as version X and write the menu entry
pai-desktop-update desktop-entry  # (re)write the menu entry with its icon
pai-desktop-update launch       # what the menu entry runs
pai-desktop-update status | check | install | rollback
```
Files live in `$PAI_APP_ROOT` (default `~/.local/share/pai-app`). Run `pai-desktop-update setup --help` for the arguments.

### Android app

Updates appear on the profile/Updates screen. The app downloads the APK, verifies it, and hands it to Android's
package installer. Android asks you to confirm, and enforces that the APK is signed by the same key as the installed
app. The first time, Android also asks you to allow "install unknown apps" for PAI.

---

## 7. Publish and verify a test release (dev channel)

Use the `dev` channel first: only clients set to `dev` see it, so stable users are never exposed.

**Before you tag**
1. The checks are green on the default branch.
2. The version in the repo equals the tag. The workflow compares them:
   | Tag | File that must match |
   |---|---|
   | `agent/v1.0.1-dev.1` | `version` in `device/pyproject.toml` (`1.0.1.dev1` is the same version in PEP 440) |
   | `backend/v1.0.1-dev.1` | `version` in `pyproject.toml` |
   | `app/v1.0.1-dev.1` | `version` in `frontend/pubspec.yaml` and `kAppVersion` in `frontend/lib/core/app_version.dart`, both `1.0.1-dev.1`; `app` in `[tool.pai.versions]` is the plain `1.0.1` (`pai-sync-versions` accepts a pre-release of that version in those two files and never rewrites it) |
3. The tag points at the **tip of the default branch**.

**Publish**
```bash
git checkout main && git pull
git tag agent/v1.0.1-dev.1
git push origin agent/v1.0.1-dev.1
```
1. `release-components` builds the wheelhouse and creates the GitHub release.
2. `update-manifest` is started by the last step of `release-components` (a release made with `GITHUB_TOKEN` cannot trigger it through its `release` event, so the workflow sends a `workflow_dispatch`, which it can). It **waits for your approval** (Actions tab, or GitHub Mobile → the run → *Review deployments* → Approve). If it did not start (for example the release was edited by hand), start it yourself: `gh workflow run update-manifest -R <owner>/<repo>`.
3. It signs `dev.json`, checks its own signature, and uploads it to the rolling release `update-manifests`.

**Verify it exactly as a client would**
```bash
gh release download update-manifests --pattern 'dev.json' --repo ChethanPutran/PersonalAi-PAI
pai-update-tool verify dev.json --channel dev       # must print OK
pai-update-tool show dev.json                        # what it offers
```

**See a client pick it up** (on a test device only)
```bash
PAI_UPDATE_CHANNEL=dev pai-device update check
PAI_UPDATE_CHANNEL=dev pai-device update status
```

## Day-to-day releases

| Tag | Builds | Channel comes from the version |
|---|---|---|
| `app/v1.4.0` | Android APK + Linux bundle | `1.4.0` stable, `1.4.0-beta.1` beta, `1.4.0-dev.3` dev |
| `backend/v1.4.0` | image on ghcr (pinned by digest) + wheelhouse | same rule |
| `agent/v1.4.0` | device agent wheelhouse | same rule |
| `plugin/<id>/v1.2.0` | per-platform packages + registry bundle (`release-plugin.yml`) | same rule |

- Every component has its **own version and tag**.
- A manifest is also re-signed **weekly** so it never expires.
- Staged rollout: run `update-manifest` manually (*Run workflow*) with `{"app": {"1.4.0": 25}}` to offer it to 25%.
- A version that failed on a device is rolled back and never retried on that device.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Updater says `no_trusted_keys` | the build has no trusted key | step 3, then ship a new build |
| `release-components` fails at "tag must be the tip" | the tag is not the default branch tip | merge first, then tag the latest commit |
| fails at "version must equal the tag" | `pyproject.toml` version differs from the tag | bump the version, commit, merge, then tag |
| `update-manifest` fails: `PAI_UPDATE_SIGNING_KEY is not set` | secret missing or in the wrong place | step 2: it must be an **environment** secret in `update-signing` |
| `update-manifest` waits forever | it needs your approval | Actions → the run → Review deployments |
| `verify` says wrong key or bad signature | clients do not trust the key that signed | the key id must be in `trusted_keys.json` / `.dart` |
| `verify` says expired or sequence too low | stale or replayed manifest | re-run `update-manifest`; sequence only goes up |
| client: "no stable manifest has been published yet" | no release exists on that channel | publish one, or point the client at `dev` |
| Android refuses the APK | signed with a different keystore | use the same keystore for every release |
| backend says "report only" | not started under `pai-update-launcher`, or `backend_mode: report` | run it under the launcher, or update by hand |

## Rotating or losing the key

- **Rotate:** run `keygen` again, add the new public key to both trust lists **next to the old one**, ship that, and
  only then sign with the new seed. Once clients have updated, move the old key id to `revoked`.
- **Lost the seed:** you cannot sign any more. Generate a new key and ship it in a normal build; devices that have
  the old key keep working but will not accept updates signed by the new key until they receive a build that trusts it.

## Security rules

- Never paste the seed or keystore passwords into a chat, an issue or a commit. To have someone check your setup,
  share the **key id and public key** only.
- Keep **required reviewers** on `update-signing`: it is the human gate on everything clients will install.
- GitHub, the backend relay and the network are untrusted. Only the signature counts.
