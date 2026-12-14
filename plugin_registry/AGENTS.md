# plugin_registry/ — plugin manifests and artifacts

Adds to the root `AGENTS.md`. Manifest rules: `CLAUDE.md`, "Versioning" and "Plugin dependencies".

- **A released plugin version (one on `origin/main`) is immutable.** Any change is a new version folder with `version` and
  `changelog.summary` set in the manifest; copy the folder to the next patch, restore the old one from `origin/main`,
  point tests at the newest. CI fails a PR that edits a released folder. Check: `pai-check-plugin-versions --base origin/main`.
  (`scripts/bump_plugin.py` is broken for this layout, ISS-0033.)
- **A new plugin, or a new version of one, ships with tests in the same change**: `plugin_registry/tests/plugins/<plugin id>/test_*.py`
  that load the plugin and call EVERY capability the manifest declares (valid input, and hostile input for anything that touches
  files, processes or the network), and name each capability id in the test. CI (`pai-check-plugin-versions`, rule
  `new-version-needs-tests`) fails a change that adds a version without them; `registry/test_registry_every_capability_is_tested.py`
  keeps the rest honest (`untested_capabilities.json` may only shrink). Registry tests import nothing from `pai`.
- Names are snake_case (capability ids and parameters); a manifest structure change needs a higher `manifest_schema_max`.
- Validate every manifest change: `.venv/bin/pai-validate-manifests plugin_registry/plugins`. `manifest.schema.json` and
  `manifest_models.py` change together.
- Each capability declares permission, risk, `outputSchema` and a description the planner can act on; a permission must
  resolve to a registered declaration (`tests/security/test_manifest_permissions_resolve.py`).
- Plugin artifacts are standalone: every third-party import is in the manifest `dependencies`, no import of `pai`, no
  network or filesystem access outside what the manifest declares and the device's folder rules allow.
- Server-device plugins use the standard library only where the existing ones do, validate every parameter, never run a
  shell string (argument lists, no `shell=True`), bound output size and blank secrets.
- The plugins' Python sources (`plugins/<id>/<version>/<platform>/*.py`) are not covered by the lint ratchet yet (it checks
  `src`, `device`, `tests`, `scripts`); write them to the Python standards anyway, and run `ruff check` on them by hand.
