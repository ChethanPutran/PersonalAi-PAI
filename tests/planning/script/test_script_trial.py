"""The scripts a model wrote in the trial of PAI-ORCH-042, as it wrote them: the language has to take them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.models import Replay, ScriptFailure
from tests.planning.script.kit import PATIENT, Host, calls, issues, output, program

TRIAL = {
    entry["id"]: entry["script"]
    for entry in json.loads((Path(__file__).parent / "data" / "trial_scripts.json").read_text(encoding="utf-8"))
}
#: Passed in the trial and are refused here on purpose, with the reason the model is told.
REFUSED = {
    "b_contact_number_to_laptop": ScriptErrorCode.NOT_ALLOWED,  # uses `contacts`, which it never gave a value
}
_SEND = ("path", "to", "dest")
_NOTIFY = ("title", "message")
_DIRECTIONS = ("origin", "destination", "mode")
_NEARBY = ("location", "category", "limit", "radius_m")
TOOLS: dict[str, tuple[str, ...]] = {
    "notify": _NOTIFY,
    "summarize": ("text", "instruction"),
    "extract": ("text", "what"),
    "watch": ("name", "process", "log"),
    "image.describe": ("image",),
    "web.search": ("query", "limit"),
    "research.search_papers": ("query", "limit"),
    "notes.create": ("title", "body", "tags"),
    "phone.notes.create": ("title", "body", "tags"),
    "device.list": ("online_only",),
    "maps.get_directions": _DIRECTIONS,
    "maps.calculate_distance": ("origin", "destination", "by_route"),
    "maps.search_nearby": _NEARBY,
    "phone.maps.search_nearby": _NEARBY,
    "phone.maps.get_directions": _DIRECTIONS,
    "phone.maps.calculate_eta": ("origin", "destination", "departure", "mode"),
    "phone.location.get": ("precision",),
    "phone.contacts.search": ("query", "limit"),
    "phone.contacts.get": ("id",),
    "phone.device.info": (),
    "phone.camera.capture": (),
    "laptop.camera.capture": (),
    "laptop.clipboard.read": (),
    "server.git.status": ("path",),
    "server.git.log": ("path", "limit"),
    "server.git.diff": ("path",),
    "server.docker.ps": ("all",),
    "server.docker.stats": ("name",),
    "server.docker.logs": ("name", "tail"),
    "server.docker.inspect": ("name",),
    "server.uptime": (),
    "server.df": (),
    "server.free": (),
    "server.du": ("path", "top"),
    "server.ps": ("sort", "limit"),
    "server.ping": ("host", "port"),
    "server.grep": ("pattern", "path", "ignore_case"),
    "server.diff": ("a", "b"),
    "server.cp": ("path", "dest"),
    "server.sha256sum": ("path",),
    "laptop.sha256sum": ("path",),
    **{f"{device}.notify": _NOTIFY for device in ("server", "phone", "laptop")},
    **{f"{device}.send": _SEND for device in ("server", "phone", "laptop")},
    **{f"{device}.open": ("path", "mode") for device in ("server", "phone", "laptop")},
    **{f"{device}.ls": ("path", "pattern", "type", "sort", "limit") for device in ("server", "phone", "laptop")},
    **{f"{device}.cat": ("path", "head", "tail") for device in ("server", "phone", "laptop")},
}
CONSTANTS = {
    "server": "server",
    "phone": "phone",
    "laptop": "laptop",
    "laptop.downloads": "/home/u/Downloads",
    "laptop.documents": "/home/u/Documents",
    "phone.documents": "/sdcard/Documents",
}


def _host(**answers: object) -> Host:
    return Host(answers, tools=TOOLS, constants=CONSTANTS)


@pytest.mark.parametrize("name", sorted(TRIAL.keys() - REFUSED))
def test_a_trial_script_is_accepted_and_can_start(name: str) -> None:
    host = _host()
    parsed = program(TRIAL[name], host)
    answers = [calls(TRIAL[name], call.id, host) for call in parsed.calls]
    for answer in answers:
        assert isinstance(answer, Replay) or answer.code is ScriptErrorCode.UNDECIDED, answer
    ready = [answer for answer in answers if isinstance(answer, Replay) and any(not run.missing for run in answer.runs)]
    assert ready or not parsed.calls, "no call of it could ever start"
    shown = output(TRIAL[name], host)
    assert not isinstance(shown, ScriptFailure) or shown.code is ScriptErrorCode.UNDECIDED, shown


@pytest.mark.parametrize(("name", "code"), REFUSED.items())
def test_the_known_exceptions_are_refused_with_a_reason(name: str, code: ScriptErrorCode) -> None:
    assert issues(TRIAL[name], _host(), PATIENT)[0].code is code
