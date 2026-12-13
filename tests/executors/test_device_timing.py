from pai.devices.models import DeviceFrame
from pai.executors.device import device_timing


def test_timing_splits_round_trip_into_device_and_network():
    f = DeviceFrame(
        type="result", request_id="r", result={"ok": True}, device_timing={"handle_ms": 120.0, "run_ms": 100.0}
    )
    assert device_timing(f, 150.0) == {
        "round_trip_ms": 150.0,
        "device_handle_ms": 120.0,
        "network_and_queue_ms": 30.0,
        "device_plugin_run_ms": 100.0,
    }


def test_older_devices_send_no_timing():
    assert device_timing(DeviceFrame(type="result", request_id="r"), 42.04) == {"round_trip_ms": 42.0}


def test_nonsense_timing_is_ignored():
    f = DeviceFrame(type="result", request_id="r", device_timing="oops")
    assert device_timing(f, 10.0) == {"round_trip_ms": 10.0}
