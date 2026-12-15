"""The native Desktop plugin (``desktop``, newest version): all 13 capabilities are called through the C ABI, and each
real result, success and failure, must fit the capability's declared ``outputSchema``.

The library runs in a process whose PATH holds only small stub programs (``xclip``, ``mpv``, ``wpctl``...) created per
test, so nothing is played, shown, copied from the real clipboard or changed on the real desktop. Apps started by
``app.open`` are a harmless ``sleep`` and are always closed again.
"""

from __future__ import annotations

import os
import signal
import stat
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, invoke, library
from registry_kit import latest_manifest

SCHEMAS = {c["id"]: c["outputSchema"] for c in latest_manifest("desktop")["capabilities"]}
ALL_CAPABILITIES = [
    "clipboard.read",
    "clipboard.write",
    "audio.play",
    "audio.speak",
    "media.control",
    "notifications.read",
    "notifications.dismiss",
    "notifications.send",
    "audio.volume",
    "app.launch",
    "app.open",
    "app.close",
    "app.list",
]
_STUBS = {
    "xclip": """case " $* " in *" -o "*) /bin/cat "$STUB_DIR/clip" ;; *) /bin/cat > "$STUB_DIR/clip" ;; esac""",
    "wpctl": 'case "$1" in get-volume) echo "Volume: 0.50";; esac',
    "playerctl": 'case "$1" in status) echo Playing;; esac',
    "dunstctl": """case "$1" in history) echo '{"data":[[]]}';; esac""",
    "notify-send": "",
    "mpv": "",
    "spd-say": "",
    "xdg-open": "",
}


class Sandbox:
    def __init__(self, tmp: Path, so: Path, stubs: list[str]) -> None:
        self.so, self.tmp = so, tmp
        (tmp / "bin").mkdir()
        (tmp / "run").mkdir(mode=0o700)
        for name in stubs:
            self.script(name, _STUBS[name])
        self.env = {
            "PATH": str(tmp / "bin"),
            "STUB_DIR": str(tmp),
            "HOME": str(tmp),
            "XDG_SESSION_TYPE": "x11",
            "XDG_RUNTIME_DIR": str(tmp / "run"),
            "XDG_DATA_HOME": str(tmp / "nodata"),
            "XDG_DATA_DIRS": str(tmp / "nodata"),
        }

    def script(self, name: str, body: str) -> None:
        f = self.tmp / "bin" / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)

    def call(self, cap: str, **params: object) -> dict:
        """The result as the host hands it on (real types), plus the plugin's error code under ``_error``."""
        typed = {k: (str(v) if isinstance(v, Path) else v) for k, v in params.items()}
        out = invoke(self.so, cap, typed, self.env)
        return {**host_result(out), "_error": out["error"]}

    def kill_everything(self) -> None:
        store = self.tmp / "run" / "pai_desktop_opens"
        for line in store.read_text().splitlines() if store.exists() else []:
            try:
                os.killpg(int(line.split("\t")[1]), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, ValueError, IndexError):
                pass


@pytest.fixture
def make(tmp_path):
    so = library("desktop", "libpai_desktop.so", "PAI_DESKTOP_SO")
    made: list[Sandbox] = []

    def _make(*stubs: str) -> Sandbox:
        home = tmp_path / f"s{len(made)}"
        home.mkdir()
        box = Sandbox(home, so, list(stubs))
        made.append(box)
        return box

    yield _make
    for box in made:
        box.kill_everything()


def fits(cap: str, result: dict) -> dict:
    """The real result must fit the declared schema as it is (real integers, booleans, arrays)."""
    shown = {k: v for k, v in result.items() if k != "_error"}
    assert not conforms(SCHEMAS[cap], shown), (cap, shown, conforms(SCHEMAS[cap], shown))
    return result


def test_the_manifest_declares_a_schema_for_exactly_the_capabilities_tested_here() -> None:
    assert sorted(SCHEMAS) == sorted(ALL_CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert set(schema.get("required", [])) <= set(schema["properties"])


def test_clipboard_read_and_write_fit_their_schemas(make) -> None:
    p = make("xclip")
    r = fits("clipboard.write", p.call("clipboard.write", text="héllo"))
    assert r["ok"] is True and r["length"] == r["bytes_written"] == len("héllo".encode())
    read = fits("clipboard.read", p.call("clipboard.read"))
    assert read["text"] == "héllo" and read["has_text"] is True and read["length"] == len("héllo".encode())
    assert read["content"] == "héllo"  # the 1.2.4 name, returned (undeclared) for one more version


def test_clipboard_write_still_accepts_the_old_name_content_and_text_wins(make) -> None:
    p = make("xclip")
    assert fits("clipboard.write", p.call("clipboard.write", content="old"))["ok"] is True
    assert fits("clipboard.read", p.call("clipboard.read"))["text"] == "old"
    fits("clipboard.write", p.call("clipboard.write", text="new", content="ignored"))
    assert fits("clipboard.read", p.call("clipboard.read"))["text"] == "new"
    missing = fits("clipboard.write", p.call("clipboard.write"))
    assert missing["ok"] is False and missing["_error"].startswith("missing_required_param")
    bad = p.call("clipboard.write", text=5)
    assert bad["ok"] is False and bad["_error"] == "bad_parameter"


def test_an_empty_clipboard_is_ok_with_has_text_false(make) -> None:
    p = make()
    p.script("xclip", 'case "$*" in *-o*) exit 0;; esac')
    r = fits("clipboard.read", p.call("clipboard.read"))
    assert r["ok"] is True and r["text"] == "" and r["has_text"] is False and r["length"] == 0


def test_audio_play_audio_speak_and_volume_fit_their_schemas(make, tmp_path) -> None:
    p = make("mpv", "spd-say", "wpctl")
    song = tmp_path / "song.wav"
    song.write_bytes(b"RIFF")
    r = fits("audio.play", p.call("audio.play", path=song))
    assert r["tool"] == "mpv" and r["mode"] == "async" and r["source"] == str(song)
    assert fits("audio.play", p.call("audio.play", url="https://example.com/a.mp3"))["ok"] is True
    r = fits("audio.speak", p.call("audio.speak", text="hello there"))
    assert r["tool"] == "spd-say" and r["length"] == 11
    assert fits("audio.volume", p.call("audio.volume"))["volume"] == "Volume: 0.50"
    r = fits("audio.volume", p.call("audio.volume", action="set", level=30))
    assert r["action"] == "set" and r["level"] == 30 and r["tool"] == "wpctl"
    assert fits("audio.volume", p.call("audio.volume", action="mute"))["ok"] is True


def test_media_control_and_notifications_fit_their_schemas(make) -> None:
    p = make("playerctl", "dunstctl", "notify-send")
    assert fits("media.control", p.call("media.control", action="status"))["stdout"] == "Playing"
    assert fits("media.control", p.call("media.control", action="pause"))["exit_code"] == 0
    read = fits("notifications.read", p.call("notifications.read"))
    assert read["format"] == "json" and isinstance(read["notifications"], dict)
    assert fits("notifications.dismiss", p.call("notifications.dismiss"))["tool"] == "dunstctl"
    r = fits("notifications.send", p.call("notifications.send", title="Hi", message="there", urgency="low"))
    assert r["tool"] == "notify-send" and r["urgency"] == "low"


def test_app_launch_open_list_and_close_fit_their_schemas(make) -> None:
    p = make("xdg-open")
    p.script("fakeapp", "exec /bin/sleep 120")
    r = fits("app.launch", p.call("app.launch", url="https://example.com"))
    assert r["tool"] == "xdg-open" and r["closable"] is False
    assert fits("app.list", p.call("app.list"))["count"] == 0
    opened = fits("app.open", p.call("app.open", app="fakeapp"))
    assert opened["closable"] is True and opened["handle"].startswith("open-") and opened["pid"] > 1
    listing = fits("app.list", p.call("app.list"))
    assert listing["count"] == 1 and listing["apps"][0]["handle"] == opened["handle"]
    # the shared app.list item fields: id (the handle) and name (the app)
    assert listing["apps"][0]["id"] == opened["handle"] and listing["apps"][0]["name"] == "fakeapp"
    assert fits("app.list", p.call("app.list", query="FAKE"))["count"] == 1
    assert fits("app.list", p.call("app.list", query="other"))["apps"] == []
    p.script("otherapp", "exec /bin/sleep 120")
    fits("app.open", p.call("app.open", app="otherapp"))
    assert fits("app.list", p.call("app.list"))["count"] == 2
    assert fits("app.list", p.call("app.list", limit=1))["count"] == 1
    for bad in ({"limit": 0}, {"limit": 501}, {"limit": "2"}, {"query": 5}):
        r = p.call("app.list", **bad)
        assert r["ok"] is False and r["_error"] == "bad_parameter" and r["message"], bad
    fits("app.close", p.call("app.close", app="otherapp"))
    closed = fits("app.close", p.call("app.close", handle=opened["handle"]))
    assert closed["closed"] == [opened["handle"]] and closed["count"] == 1 and closed["app"] == "fakeapp"
    gone = fits("app.close", p.call("app.close", handle=opened["handle"]))
    assert gone["ok"] is False and gone["_error"] == "not_found"  # the record went with the app
    assert fits("app.list", p.call("app.list"))["count"] == 0
    # an app that ended by itself since it was opened counts as closed
    second = p.call("app.open", app="fakeapp")
    os.killpg(second["pid"], signal.SIGKILL)
    time.sleep(0.3)
    assert fits("app.close", p.call("app.close", handle=second["handle"]))["status"] == "already_closed"


def test_an_app_that_hands_the_request_on_is_reported_as_not_closable(make) -> None:
    p = make()
    p.script("quickapp", "exit 0")
    r = fits("app.open", p.call("app.open", app="quickapp"))
    assert r["closable"] is False and r["status"] == "handed_off_or_exited" and "handle" not in r


def test_every_capability_fails_cleanly_on_hostile_or_missing_input(make, tmp_path) -> None:
    p = make()  # no tool installed at all
    hostile = {
        "clipboard.read": {},
        "clipboard.write": {"text": "x"},
        "audio.play": {"url": "--script=evil"},
        "audio.speak": {"text": "x" * 40000},
        "media.control": {"action": "rm -rf /"},
        "notifications.read": {},
        "notifications.dismiss": {},
        "notifications.send": {},
        "audio.volume": {"action": "set", "level": 500},
        "app.launch": {"url": "-oops"},
        "app.open": {"app": "-oops"},
        "app.close": {"handle": "open-00000000"},
        "app.list": None,
    }
    assert sorted(hostile) == sorted(ALL_CAPABILITIES)
    for cap, params in hostile.items():
        if params is None:
            continue  # app.list has no failure path: it always lists
        r = p.call(cap, **params)
        assert r["ok"] is False and r["_error"] and r["_error"] == r["_error"].lower(), (cap, r)
        assert r.get("message"), f"{cap} failed without a message (ISS-0304): {r}"
        assert not conforms(SCHEMAS[cap], {k: v for k, v in r.items() if k != "_error"}), cap
    assert fits("app.list", p.call("app.list"))["apps"] == []


def test_the_manifest_meets_the_shared_contract_names_and_the_description_floor() -> None:
    caps = {c["id"]: c for c in latest_manifest("desktop")["capabilities"]}
    assert list(caps["clipboard.write"]["parameters"]["properties"]) == ["text"]
    assert {"text", "has_text", "length"} <= set(caps["clipboard.read"]["outputSchema"]["properties"])
    assert "content" not in caps["clipboard.read"]["outputSchema"]["properties"]
    assert caps["audio.volume"]["unsupported"] == ["stream"]
    for cid, cap in caps.items():
        assert len(cap["description"]) >= 60, cid
        assert all(spec.get("description") for spec in cap["parameters"].get("properties", {}).values()), cid
