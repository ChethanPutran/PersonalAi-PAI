"""What "this device" means, in the goal and in the script (PAI-ORCH-045, section 6).

``this_device`` in a script is the device the request came from. The word is replaced by the name of that device before
anything else looks at the script, so every later check, the approval and a schedule see the real one. PAI asks the user
when it does not know the device, when the words do not fit it ("this laptop", said on a phone) and when it cannot do what
is asked. A step never moves to another device by itself, whichever name the model wrote.

No model and no I/O.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import chain

from pai.planning.device_hint import KINDS
from pai.planning.script.catalogue import ScriptCatalogue
from pai.planning.script.check import dotted_name
from pai.planning.script.devices import ScriptDevice
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.language import THIS_DEVICE
from pai.planning.script.models import ScriptIssue

#: Words for any device, which every device fits.
_ANY_KIND = frozenset({"device", "machine"})
_MAX_OPTIONS = 6
_MAX_TOOLS_NAMED = 3
#: Nobody holds a server in the hand: "this server" is the one that was talked about.
_HELD = tuple(kind for kind in KINDS if "server" not in KINDS[kind])
#: "This phone", and not "this phone number" or "this desktop app".
_PHRASE = re.compile(
    r"\bthis\s+(?:(?:work|home|old|new|android|linux|windows)\s+)?(?P<kind>"
    + "|".join((*sorted(_ANY_KIND), *_HELD))
    + r")\b(?!\s+(?:numbers?|calls?|cases?|bills?|apps?|backgrounds?|wallpapers?|plans?|contracts?|models?|science|shops?"
    r"|games?|programs?|learning|translation|store|names?|lists?)\b)",
    re.IGNORECASE,
)
#: Any way to say it that is known: without one of these the model may have meant nothing by ``this_device``.
_SAID = re.compile(r"\b(?:this|here|current|holding|using)\b", re.IGNORECASE)


class Unclear(StrEnum):
    """Why PAI asks which device is meant (plan metadata and trace attribute ``asked``)."""

    UNKNOWN = "this_device_unknown"  # the request came from no device of the user
    OTHER_KIND = "this_device_other_kind"  # "this laptop", said on a phone
    OFFLINE = "this_device_offline"  # it can send a request and not run anything now
    CANNOT = "this_device_cannot"  # the tool is only on other devices
    OTHER_DEVICE = "this_device_other"  # the goal says this device, and the script uses another one


class DeviceUnclear(Exception):
    """The user has to say which device is meant. Nothing is planned until then."""

    def __init__(self, why: Unclear, question: str, options: Iterable[str]) -> None:
        """``options`` are names of devices as the user knows them."""
        super().__init__(question)
        self.why = why
        self.question = question
        self.options = [*dict.fromkeys(options)][:_MAX_OPTIONS]


@dataclass(frozen=True, slots=True)
class Meant:
    """A script with the real name of the device, or what the model has to write instead."""

    text: str
    issue: ScriptIssue | None = None


@dataclass(slots=True)
class _Uses:
    """What a script does on which device. A name is what stands after the device: ``docker.ps``, ``downloads``."""

    line: int = 1  # of the word, else of the first device
    word: bool = False  # `this_device` is written in it
    here: set[str] = field(default_factory=set)  # on the device of the request
    notifies: bool = False  # `notify` without a device goes to the device of the request
    others: dict[str, set[str]] = field(default_factory=dict)  # script name of another device -> names


class ThisDevice:
    """Settles which device is meant, for every script that is written for one goal."""

    def __init__(self, goal: str, conversation: str) -> None:
        """``goal`` in the words of the user, ``conversation`` what was said before."""
        self._phrases = list(_PHRASE.finditer(goal))
        self._rest = _PHRASE.sub(" ", goal)  # what is named in another way than "this ..."
        self._before = _PHRASE.sub(" ", conversation)
        self._said = bool(_SAID.search(goal))
        self._told = False

    def settle(self, text: str, catalogue: ScriptCatalogue) -> Meant:
        """``text`` with the real device. Raises ``DeviceUnclear`` when only the user can tell."""
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return Meant(text)  # the language check says what is wrong
        uses = _uses(tree, catalogue)
        if not uses.word and not self._phrases:
            return Meant(text)
        holder = catalogue.holder
        odd = next((phrase for phrase in self._phrases if not _fits(holder, phrase["kind"])), None)
        if holder is None or odd is not None:
            return self._without_device(text, uses, catalogue, odd)
        return self._on_device(text, tree, uses, catalogue, holder)

    def _without_device(self, text: str, uses: _Uses, catalogue: ScriptCatalogue, odd: re.Match[str] | None) -> Meant:
        """PAI does not know the device, or the words of the goal do not fit it."""
        holder = catalogue.holder
        unnamed = bool(self._unnamed(uses, catalogue)) or (
            holder is not None and bool(uses.here) and not self._names(holder)
        )
        if not (uses.word or unnamed):
            return Meant(text)  # the device plays no part: "what does this phone cost"
        types = KINDS.get(odd["kind"].lower(), frozenset()) if odd is not None else frozenset()
        talked_about = [
            device for device in catalogue.devices if device.type in types and _is_named(device, self._before)
        ]
        if talked_about:  # "how full is my laptop?" and then "tidy up this laptop"
            if not uses.word:
                return Meant(text)
            return Meant(text, _name_it(f"`{THIS_DEVICE}` is not the device the goal means", talked_about, uses))
        if uses.word and self._is_first_doubt():
            return Meant(text, self._not_said(uses, catalogue))
        online = sorted(
            (device for device in catalogue.devices if device.online), key=lambda one: one.type not in types
        )
        if holder is None:
            meant = f' by "{self._phrases[0][0]}"' if self._phrases else ""
            question = f"I can't tell which device you are using. Which one do you mean{meant}?"
            if not online:
                question = "I can't tell which device you are using, and none of your devices is connected right now."
            raise DeviceUnclear(Unclear.UNKNOWN, question, _labels(online))
        said = odd[0] if odd is not None else ""
        raise DeviceUnclear(
            Unclear.OTHER_KIND,
            f'You said "{said}", but your message came from {holder.label}. Which device do you mean?',
            _labels(online),
        )

    def _on_device(
        self, text: str, tree: ast.Module, uses: _Uses, catalogue: ScriptCatalogue, holder: ScriptDevice
    ) -> Meant:
        """The device is known and the words fit it."""
        unnamed = self._unnamed(uses, catalogue)
        moved = bool(self._phrases) and bool(unnamed) and not (uses.word or uses.here or uses.notifies)
        names = set().union(*(uses.others[device.name] for device in unnamed)) if moved else uses.here
        tools = {name: places for name in names if (places := _devices_with(name, catalogue))}
        missing = {name: places for name, places in tools.items() if holder not in places}
        if not holder.online and (moved or uses.word or uses.here):
            raise DeviceUnclear(
                Unclear.OFFLINE,
                f"{holder.label} is not connected right now, so I can't do anything on it. Should another device do it?",
                _labels(_common(tools.values(), catalogue)),
            )
        if moved and len(missing) < max(len(tools), 1):
            if not self._told:
                self._told = True
                return Meant(text, self._is_this(uses, holder))
            raise DeviceUnclear(
                Unclear.OTHER_DEVICE,
                f'Your message came from {holder.label}. Which device do you mean by "{self._phrases[0][0]}"?',
                _labels([holder, *unnamed]),
            )
        if missing:
            if uses.word and self._is_first_doubt():
                return Meant(text, self._not_said(uses, catalogue))
            what = ", ".join(_capabilities(missing, catalogue)[:_MAX_TOOLS_NAMED])
            raise DeviceUnclear(
                Unclear.CANNOT,
                f"{holder.label} can't do this: {what} is not installed or enabled there. Should another device do it?",
                _labels(_common(missing.values(), catalogue)),
            )
        return Meant(_with_name(text, tree, holder.name))

    # -------------------------------------------------------------- what the goal says

    def _names(self, device: ScriptDevice) -> bool:
        """Whether the goal names this device in another way than "this ..."."""
        return _is_named(device, self._rest)

    def _unnamed(self, uses: _Uses, catalogue: ScriptCatalogue) -> list[ScriptDevice]:
        """Devices the script uses although the goal does not name them."""
        return [device for device in catalogue.devices if device.name in uses.others and not self._names(device)]

    def _is_first_doubt(self) -> bool:
        """True once, when no word of the goal that is known here means the device in the hand. Only English words are
        known, so the same script again is believed."""
        if self._said or self._told:
            return False
        self._told = True
        return True

    # -------------------------------------------------------------- what the model is told

    @staticmethod
    def _not_said(uses: _Uses, catalogue: ScriptCatalogue) -> ScriptIssue:
        places = [places for name in uses.here if (places := _devices_with(name, catalogue))]
        text = f"the goal does not say this device, so `{THIS_DEVICE}` is wrong"
        return _name_it(text, _common(places, catalogue), uses)

    def _is_this(self, uses: _Uses, holder: ScriptDevice) -> ScriptIssue:
        return ScriptIssue(
            code=ScriptErrorCode.WRONG_USE,
            line=uses.line,
            text=f'"{self._phrases[0][0]}" is the device the request came from, {holder.name}, and the script does not use it',
            hint=f"call it on {THIS_DEVICE}",
        )


def _fits(device: ScriptDevice | None, kind: str) -> bool:
    """Whether the device can be called that. An unknown type fits everything, an unknown device only "this device"."""
    if kind.lower() in _ANY_KIND:
        return True
    if device is None:
        return False
    return device.type in KINDS[kind.lower()] or not any(device.type in types for types in KINDS.values())


def _is_named(device: ScriptDevice, text: str) -> bool:
    """By its own name, or by a word for its kind."""
    words = [kind for kind, types in KINDS.items() if device.type in types]
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE) for word in (device.label, *words))


def _uses(tree: ast.Module, catalogue: ScriptCatalogue) -> _Uses:
    """Every device the script names, and every tool that is only on one of them."""
    uses = _Uses()
    inside: set[ast.AST] = set()  # parts of a dotted name that was looked at whole
    lines: list[int] = []
    for node in ast.walk(tree):
        name = None if node in inside else dotted_name(node)
        if name is None:
            continue
        inside.update(ast.walk(node))
        root, _, rest = name.partition(".")
        device = catalogue.device(root)
        if root == THIS_DEVICE:
            if not uses.word:
                uses.word, uses.line = True, getattr(node, "lineno", 1)
            uses.here.add(rest)
            continue
        if device is None:
            found = catalogue.find(name)
            if found is None or found.device is None:
                continue
            if not rest:
                uses.notifies = True
                continue
            device, rest = found.device, name
        lines.append(getattr(node, "lineno", 1))
        (uses.here if device is catalogue.holder else uses.others.setdefault(device.name, set())).add(rest)
    if not uses.word and lines:
        uses.line = min(lines)
    return uses


def _devices_with(name: str, catalogue: ScriptCatalogue) -> list[ScriptDevice]:
    """The devices a tool is on; none for a folder or a name that does not exist."""
    return [device for device in catalogue.devices if name and catalogue.is_tool(f"{device.name}.{name}")]


def _capabilities(missing: Mapping[str, list[ScriptDevice]], catalogue: ScriptCatalogue) -> list[str]:
    """The tools by the names the user finds in the plugin screens: ``files.list`` and not ``ls``."""
    found = [catalogue.find(f"{places[0].name}.{name}") for name, places in missing.items()]
    return sorted({one.tool.capability for one in found if one is not None})


def _common(places: Iterable[list[ScriptDevice]], catalogue: ScriptCatalogue) -> list[ScriptDevice]:
    """The devices that have all of these tools, or else any of them."""
    found = list(places)
    online = [device for device in catalogue.devices if device.online]
    if not found:
        return online
    return [one for one in online if all(one in part for part in found)] or [
        one for one in online if one in chain.from_iterable(found)
    ]


def _labels(devices: Iterable[ScriptDevice]) -> list[str]:
    return [device.label for device in devices]


def _name_it(text: str, devices: Iterable[ScriptDevice], uses: _Uses) -> ScriptIssue:
    names = " or ".join(device.name for device in devices) or "the device"
    return ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=uses.line, text=text, hint=f"write {names}")


def _with_name(text: str, tree: ast.Module, name: str) -> str:
    """``text`` with ``name`` in place of every ``this_device`` that is a name, and not inside a text."""
    lines = [line.encode() for line in text.split("\n")]
    word = THIS_DEVICE.encode()
    found = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == THIS_DEVICE]
    for node in sorted(found, key=lambda one: (one.lineno, one.col_offset), reverse=True):
        line, start = lines[node.lineno - 1], node.col_offset  # in bytes
        if line[start : start + len(word)] == word:
            lines[node.lineno - 1] = line[:start] + name.encode() + line[start + len(word) :]
    return "\n".join(line.decode() for line in lines)
