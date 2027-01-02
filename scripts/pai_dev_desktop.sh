#!/usr/bin/env bash
# PAI Dev: the Linux desktop app built from THIS checkout, next to the released app (pai-desktop-update).
#
#   scripts/pai_dev_desktop.sh install   one-time: add "PAI Dev" to the app menu
#   scripts/pai_dev_desktop.sh           (or `launch`) rebuild if the frontend changed since the last build, then start it
#   scripts/pai_dev_desktop.sh build     rebuild now (even if nothing changed), do not start
#   scripts/pai_dev_desktop.sh uninstall remove the menu entry and the built copies (keeps the dev app's data)
#
# Only the frontend: it talks to the same backend as before (PAI_DEV_API_BASE_URL, default below; the address saved in
# the app's own settings wins, as in every build). It runs under its own GTK id (PAI_APPLICATION_ID), so it has its own
# window, login and device id (~/.local/share/<id>) and never focuses or replaces the released app (ISS-0506).
# Builds are copied to $PAI_DEV_APP_ROOT/slots/<stamp> and switched with one symlink, so a later build never rewrites the
# files of a copy that is running.
set -euo pipefail

REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
FRONTEND="$REPO/frontend"
ROOT="${PAI_DEV_APP_ROOT:-$HOME/.local/share/pai-dev-app}"
APP_ID="${PAI_DEV_APPLICATION_ID:-com.example.pai_mobile.dev}"
API_BASE_URL="${PAI_DEV_API_BASE_URL:-http://10.24.36.121:9000}"
MODE="${PAI_DEV_BUILD_MODE:-release}"   # release | profile | debug
FLUTTER="${FLUTTER_BIN:-$(command -v flutter || echo "$HOME/Desktop/flutter_sdk/flutter/bin/flutter")}"
ENTRY="$HOME/.local/share/applications/pai-dev.desktop"
BINARY="pai_mobile"   # BINARY_NAME in frontend/linux/CMakeLists.txt

notify() {
  echo "pai-dev: $*" >&2
  # Started from the menu there is no terminal: say it on the desktop too.
  [[ -t 2 ]] || { command -v notify-send >/dev/null && notify-send -a "PAI Dev" "PAI Dev" "$*" || true; }
}

# What the build depends on: the content of every source file plus the build settings. Contents, not times: a build
# rewrites linux/flutter/ (skipped here) and `git checkout` touches files without changing them.
source_stamp() {
  (
    cd "$FRONTEND"
    find lib linux assets pubspec.yaml pubspec.lock -path linux/flutter/ephemeral -prune -o -type f -print0 2>/dev/null \
      | LC_ALL=C sort -z | xargs -0 sha256sum
    echo "$API_BASE_URL $MODE"
  ) | sha256sum | cut -c1-16
}

build() {
  local stamp="$1" slot="$ROOT/slots/$1" tmp
  notify "building the desktop app from $(git -C "$REPO" rev-parse --abbrev-ref HEAD) ($MODE), this takes a minute..."
  (
    cd "$FRONTEND"
    "$FLUTTER" pub get
    "$FLUTTER" build linux "--$MODE" "--dart-define=API_BASE_URL=$API_BASE_URL"
  ) >"$ROOT/last-build.log" 2>&1 || {
    notify "build failed, see $ROOT/last-build.log"
    tail -n 30 "$ROOT/last-build.log" >&2
    return 1
  }
  tmp="$(mktemp -d "$ROOT/slots/.new-XXXXXX")"
  cp -a "$FRONTEND/build/linux/x64/$MODE/bundle/." "$tmp/"
  rm -rf "$slot"
  mv "$tmp" "$slot"
  ln -sfn "slots/$stamp" "$ROOT/current.new" && mv -T "$ROOT/current.new" "$ROOT/current"
  echo "$stamp" >"$ROOT/stamp"
  # Keep the copy now current and the one before it (it may still be running); drop older ones.
  ls -1t "$ROOT/slots" | tail -n +3 | while read -r old; do rm -rf "${ROOT:?}/slots/$old"; done
  notify "built $stamp"
}

ensure_built() {
  local stamp
  stamp="$(source_stamp)"
  if [[ "${1:-}" == "force" || ! -x "$ROOT/current/$BINARY" || "$(cat "$ROOT/stamp" 2>/dev/null)" != "$stamp" ]]; then
    build "$stamp" || [[ "${1:-}" != "force" && -x "$ROOT/current/$BINARY" ]]
  fi
}

launch() {
  # One build at a time: a second click waits for the first build, then only starts (or focuses) the app.
  exec 9>"$ROOT/build.lock"
  flock 9
  if ! ensure_built; then
    notify "could not build; no earlier build to start"
    exit 1
  fi
  [[ -x "$ROOT/current/$BINARY" ]] || { notify "build failed, starting nothing"; exit 1; }
  local dir
  dir="$(readlink -f "$ROOT/current")"
  flock -u 9
  cd "$dir"
  export PAI_APPLICATION_ID="$APP_ID"
  unset PAI_UPDATE_LAUNCHER 2>/dev/null || true
  exec "$dir/$BINARY" "$@"
}

install_entry() {
  mkdir -p "$(dirname "$ENTRY")"
  local icon="$FRONTEND/linux/runner/pai.svg"
  [[ -f "$icon" ]] || icon="$(find "$FRONTEND/assets" "$FRONTEND/linux" -name 'pai*.svg' 2>/dev/null | head -n1)"
  cat >"$ENTRY" <<EOF
[Desktop Entry]
Type=Application
Name=PAI Dev
Comment=PAI desktop app built from the local checkout ($REPO)
Exec=$REPO/scripts/pai_dev_desktop.sh launch
Icon=${icon:-utilities-terminal}
Terminal=false
Categories=Utility;Development;
StartupWMClass=$APP_ID
EOF
  command -v update-desktop-database >/dev/null && update-desktop-database "$(dirname "$ENTRY")" 2>/dev/null || true
  echo "added 'PAI Dev' to the app menu ($ENTRY)"
}

mkdir -p "$ROOT/slots"
case "${1:-launch}" in
  launch) shift || true; launch "$@" ;;
  build) exec 9>"$ROOT/build.lock"; flock 9; ensure_built force ;;
  install) install_entry; exec 9>"$ROOT/build.lock"; flock 9; ensure_built ;;
  uninstall) rm -f "$ENTRY"; rm -rf "${ROOT:?}"; echo "removed PAI Dev (its data in ~/.local/share/$APP_ID is kept)" ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
