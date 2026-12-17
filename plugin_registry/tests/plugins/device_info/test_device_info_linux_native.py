"""The native Linux Device Info plugin (``device_info``, newest linux version): ``device.info`` is called through the
C ABI against a FAKE system tree (``PAI_DEVICE_INFO_ROOT``: its own /proc, /sys and /etc), so a laptop on Wi-Fi, a
charging battery, a mouse's battery and a machine with no network are all tested on any runner. Every result must fit
the declared ``outputSchema``.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, invoke, library
from registry_kit import latest_manifest

MANIFEST = latest_manifest("device_info", "linux")
SCHEMAS = {c["id"]: c["outputSchema"] for c in MANIFEST["capabilities"]}
CAP = "device.info"


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def laptop(root: Path) -> Path:
    """A laptop: Wi-Fi default route, a charging battery, the AC adapter plugged in, a wireless mouse's battery."""
    write(root, "sys/class/dmi/id/sys_vendor", "ACME\n")
    write(root, "sys/class/dmi/id/product_name", "Book 14\n")
    write(root, "etc/os-release", 'NAME="Fakix"\nPRETTY_NAME="Fakix 1.0 LTS"\n')
    write(root, "etc/timezone", "Europe/Berlin\n")
    write(root, "proc/uptime", "7200.00 1000.00\n")
    write(root, "proc/cpuinfo", "processor\t: 0\nmodel name\t: Fake CPU 3000\n")
    write(root, "proc/meminfo", "MemTotal:       16000 kB\nMemAvailable:    8000 kB\n")
    for rel, text in {
        "AC/type": "Mains",
        "AC/online": "1",
        "BAT0/type": "Battery",
        "BAT0/capacity": "87",
        "BAT0/status": "Charging",
        "BAT0/temp": "312",
        "hid-mouse/type": "Battery",
        "hid-mouse/scope": "Device",
        "hid-mouse/capacity": "5",
    }.items():
        write(root, f"sys/class/power_supply/{rel}", text + "\n")
    write(
        root, "proc/net/route", "Iface\tDestination\tGateway\nwlp2s0\t00000000\t0101A8C0\nwlp2s0\t0001A8C0\t00000000\n"
    )
    write(root, "sys/class/net/wlp2s0/operstate", "up\n")
    (root / "sys/class/net/wlp2s0/wireless").mkdir(parents=True)
    return root


@pytest.fixture
def so() -> Path:
    return library("device_info", "libpai_device_info.so", "PAI_DEVICE_INFO_SO")


def call(so: Path, root: Path | None, params: dict | None = None, **env: str) -> dict:
    base = {"PATH": os.environ.get("PATH", ""), "HOME": str(root or Path.home()), "LANG": "de_DE.UTF-8"}
    if root is not None:
        base["PAI_DEVICE_INFO_ROOT"] = str(root)
    out = invoke(so, CAP, params or {}, env={**base, **env})
    result = out["result"]
    if out["error"] is None:
        assert not conforms(SCHEMAS[CAP], result), (result, conforms(SCHEMAS[CAP], result))
    return {**result, "_error": out["error"]}


def test_the_manifest_declares_device_info_only_needs_no_permission_and_does_not_ask() -> None:
    assert sorted(SCHEMAS) == [CAP]
    Draft202012Validator.check_schema(SCHEMAS[CAP])
    assert MANIFEST["permissions"] == []
    assert MANIFEST["capabilities"][0]["requireConfirmation"] is False
    assert MANIFEST["deviceTypes"] == ["desktop"]


def test_device_info_on_a_laptop_reports_every_section(so, tmp_path) -> None:
    out = call(so, laptop(tmp_path), XDG_CURRENT_DESKTOP="GNOME", XDG_SESSION_TYPE="wayland")
    assert out["_error"] is None and out["ok"] is True
    system = out["system"]
    assert system["manufacturer"] == "ACME" and system["model"] == "Book 14"
    assert system["os"] == "Fakix 1.0 LTS"
    assert system["time_zone"] == "Europe/Berlin"
    assert system["uptime_hours"] == pytest.approx(2.0)
    assert system["cpu_model"] == "Fake CPU 3000"
    assert system["memory_total_bytes"] == 16000 * 1024 and system["memory_available_bytes"] == 8000 * 1024
    assert system["desktop"] == "GNOME" and system["session_type"] == "wayland"
    battery = out["battery"]
    assert battery == {
        "present": True,
        "percent": 87,
        "status": "charging",
        "charging": True,
        "temperature_c": pytest.approx(31.2),
        "plugged": "ac",
    }, "a mouse's battery is not the computer's"
    network = out["network"]
    assert network["connected"] is True and network["internet"] is True
    assert network["type"] == "wifi" and network["interface"] == "wlp2s0"
    assert "ipv4" not in network, "addresses are read only from the real system"
    assert "internal" in out["storage"]


def test_a_machine_with_no_battery_and_no_default_route(so, tmp_path) -> None:
    write(tmp_path, "proc/net/route", "Iface\tDestination\tGateway\n")
    out = call(so, tmp_path)
    assert out["battery"] == {"present": False, "plugged": "none"}
    assert out["network"] == {"connected": False, "internet": False, "type": "none"}


def test_a_tunnel_default_route_is_a_vpn_and_a_down_link_is_not_connected(so, tmp_path) -> None:
    write(tmp_path, "proc/net/route", "Iface\tDestination\nwg0\t00000000\n")
    write(tmp_path, "sys/class/net/wg0/operstate", "down\n")
    net = call(so, tmp_path, {"sections": ["network"]})["network"]
    assert net["type"] == "vpn" and net["connected"] is False


def test_two_batteries_are_counted(so, tmp_path) -> None:
    for name, pct in (("BAT0", "40"), ("BAT1", "90")):
        write(tmp_path, f"sys/class/power_supply/{name}/type", "Battery\n")
        write(tmp_path, f"sys/class/power_supply/{name}/capacity", pct + "\n")
    battery = call(so, tmp_path, {"sections": ["battery"]})["battery"]
    assert battery["count"] == 2 and battery["percent"] == 40


def test_sections_limit_what_is_returned(so, tmp_path) -> None:
    out = call(so, laptop(tmp_path), {"sections": ["battery", "storage"]})
    assert set(out) - {"_error"} == {"ok", "battery", "storage"}


def test_an_unknown_section_is_refused(so, tmp_path) -> None:
    assert call(so, tmp_path, {"sections": ["secrets"]})["_error"] == "bad_parameter"
    assert call(so, tmp_path, {"sections": "battery"})["_error"] == "bad_parameter"


def test_device_info_on_this_machine_fits_the_schema(so) -> None:
    out = call(so, None)
    assert out["_error"] is None and out["system"]["kernel"] and out["system"]["arch"]
