# pai_update: automatic, signed updates for PAI

One library, used by the backend (`pai.updates`), the device agent (`pai_device.updater`), the Docker sidecar
(`pai-updater`) and, as a port with shared test vectors, the Android app (`frontend/lib/updates`).

```
git tag app/v1.4.0  ─►  release-components.yml  builds APK / Linux bundle / image / wheelhouse,
                        uploads them + component.json (sha256, size, URLs) to that GitHub release
GitHub release event ─►  update-manifest.yml    collects every component.json, builds stable/beta/dev manifests,
                        SIGNS them (Ed25519), self-verifies, uploads to the rolling release `update-manifests`
every client            ─►  poll (jitter) → verify signature → choose → download → verify sha256+size → install
                        → restart → confirm healthy, or roll back automatically and never retry that version
```

## Trust model (read this first)
* GitHub, the backend relay and the network are **not trusted**. Only the Ed25519 signature on the manifest is.
  Signatures cover `DOMAIN + payload`; clients check: key id known and not revoked, threshold met, channel matches
  the file (no channel confusion), not expired, `sequence` never goes backwards (anti-replay), schema understood.
* Artifacts are accepted only if their **signed** sha256 and size match; https only; hosts allow-listed (re-checked
  on every redirect); archives are extracted with path-traversal, link, bomb and setuid defences.
* **With no trusted key configured, nothing is installed.** (Fail closed.)
* Docker: only image **digests** from the signed manifest are pulled.
* Android: the OS additionally enforces that the APK is signed by the same key as the installed app.

## One-time setup (you do this; the key is never generated for you)
1. `pip install ./device && pai-update-tool keygen` on your own machine. It prints the private seed once.
2. GitHub → Settings → Environments → create `update-signing` (optionally require a reviewer) → secret
   `PAI_UPDATE_SIGNING_KEY` = the seed. Never commit it.
3. Put the **public** key in `device/src/pai_update/trusted_keys.json` (`{"keys": {"<keyid>": "<public b64>"}, ...}`)
   and in `frontend/lib/updates/trusted_keys.dart`. Commit those.
4. Android: create a release keystore once (`keytool -genkeypair ...`) and add secrets `ANDROID_KEYSTORE_B64`,
   `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`. Losing it means users must reinstall.
5. Rotate: add the new public key, ship it, then sign with both and later revoke the old id in `revoked`.

## Releasing
| Tag | Result | Channel from version |
|---|---|---|
| `app/v1.4.0` | Android APK + Linux bundle | `1.4.0` stable, `1.4.0-beta.1` beta, `1.4.0-dev.3` dev |
| `backend/v1.4.0` | image on ghcr (by digest) + wheelhouse | |
| `agent/v1.4.0` | device agent wheelhouse | |
| `plugin/<id>/v1.2.0` | per-platform packages + registry bundle (`release-plugin.yml`) | |
| `service/<name>/v1.0.0` | descriptor only for now | |

Each component versions independently. `requires` (e.g. `backend=>=1.4`) blocks an update until its dependencies
are satisfied. Staged rollout without a rebuild: run `update-manifest` manually with `{"app": {"1.4.0": 25}}`.
Pull a bad release: delete its GitHub release (the next manifest build drops it); clients that already installed it
roll back by themselves if unhealthy.

## Per platform
* **Server (CLI/venv):** run under `pai-update-launcher --root <dir> --component backend -- <cmd using {current}>`.
  Updates install into a private venv slot from the offline wheelhouse; the app exits 75, the launcher starts the new
  slot, counts boots, and rolls back after `max_boot_attempts` or if it is not confirmed within the deadline.
  Without the launcher the backend only reports that an update exists.
* **Server (Docker):** `docker compose --profile updater up -d` starts `pai-updater` (needs the Docker socket,
  which is root-equivalent: opt in knowingly). `pai-updater adopt <version> <digest>` once, then it recreates the
  `pai` service on the new digest and returns to the old one if health fails.
* **Plugins:** the backend installs new plugin versions into its registry (never overwriting a released version);
  devices pick them up through the normal plugin flow, silently only when the capability set is unchanged.
* **Linux device agent:** same launcher model; `pai-device update status|check|install|rollback`.
* **Linux desktop app:** `pai-desktop-update setup --from <unpacked bundle> --version X --desktop-entry` once, then start
  the app through `pai-desktop-update launch` (the menu entry does). Updates are downloaded and verified while the app
  runs and applied the next time it starts (a GUI is never restarted under you); a new version that does not stay up
  is rolled back automatically. Also `status|check|install|rollback`. State lives in `~/.local/share/pai-app`.
* **Android:** background checks via the app (OS limits: no checks while the app is fully closed, the system may ask
  the user to confirm the install, no downgrades). See `frontend/lib/updates/README.md`.

## Settings
Backend: `update:` in `config/config.yaml` (channel, interval, `components:` policy per component: `channel`,
`auto_download`, `auto_install`, `pin`, `max_version`, `managed_by`). Device: `PAI_UPDATE_ENABLED|CHANNEL|INTERVAL_HOURS|AUTO_PLUGINS`.
Admin API: `GET /updates/status`, `POST /updates/check|install|rollback`; devices read `GET /updates/manifest`.

## Tests
`PYTHONPATH=device/src python -m pytest device/tests/update` (engine, publisher, launcher with real subprocesses),
`tests/update` (backend incl. plugin ingestion and endpoints), `frontend/test/updates` (needs Flutter; shares
`vectors.json` generated by `device/tests/update/gen_vectors.py`).
