"""Everything a script may call for one goal: which names exist, what is behind them, and how the prompt describes them.

Built from ``PlanningInputs`` (PAI-ORCH-044, section 4.2). A tool on a device is ``server.ls``; a tool of PAI itself is
``maps.geocode``. Well-known tools have the names of ``shell_names``, every other capability keeps its id.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pai.common.extent import TOTAL, TRUNCATED
from pai.files.models import KnownFolder
from pai.planning.planning_inputs import PlanningInputs
from pai.planning.script.devices import ScriptDevice, script_devices
from pai.planning.script.kinds import (
    DATETIME,
    TEXT,
    Kind,
    KindType,
    describe,
    kind_of_schema,
    schema_at,
)
from pai.planning.script.language import MODULES, OPEN, OPEN_PARAMETERS, RESERVED_NAMES, THIS_DEVICE, WRITE_METHOD
from pai.planning.script.shell_names import (
    CREATE_FILE,
    FAMILIES,
    FAMILY_NAMES,
    KEEP_FILE,
    LEFT_OUT,
    READ_FILE,
    SEND_FILE,
    SHELL_TOOLS,
    WRITE_FILE,
    ResultView,
    ShellParameter,
    ShellTool,
    ViewKind,
    Work,
)

#: The place for files PAI itself holds: ``temp.open("x.md", "w")``, ``temp.send("x.md", to=phone)``.
TEMP = "temp"
#: The place for files of the user in PAI: ``document.open("report.md", "w")``. PAI writes it itself.
DOCUMENT = "document"
NOTIFY = "notify"
_HOLDER_TOOLS = (NOTIFY,)  # without a device they go to the device the request came from
_MAX_DESCRIPTION_CHARS = 140
_MAX_RESULT_CHARS = 260
_MAX_CHOICES = 12
_CLOSE_NAMES = 3
_ALIKE = 0.75  # how much of two names has to be the same
_MAX_CALLS_TOLD = 12
_FIRST_SENTENCE = re.compile(r"(?<=[.;:])\s")
_NO_DEVICE = (None, "", "self", "server")
#: Families whose tools end or look at one job by its id: a device written in front of one says nothing.
_BY_ID_FAMILIES = frozenset({"watch", "transfer", "agent"})


class ScriptParameter(BaseModel):
    """A parameter a script gives, and where it goes."""

    model_config = ConfigDict(frozen=True)

    name: str
    target: str = Field(description="The name in the capability")
    required: bool
    default: str = "None"
    value: Kind | None = Field(default=None, description="What is known about its values")
    wording: str = "{}"
    inside: str = ""
    is_device: bool = False
    one_value: bool = Field(default=False, description="Takes text or one object, never a list")


class ScriptTool(BaseModel):
    """A tool as a script sees it. The same for every device it is on."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description='Without the device: "docker.ps"')
    capability: str
    parameters: tuple[ScriptParameter, ...] = ()
    fixed: Mapping[str, Any] = Field(default_factory=dict)  # Any: JSON values of the capability
    view: ResultView = ResultView()
    result: Kind | None = Field(default=None, description="What is known about the result")
    device_parameter: str = ""
    always_shown: bool = Field(default=False, description="Described in every prompt")
    hint: str = ""
    doing: str = ""

    @property
    def family(self) -> str:
        """The part before the first dot, empty for a plain name such as ``ls``."""
        return self.name.split(".")[0] if "." in self.name else ""


@dataclass(frozen=True, slots=True)
class NamedTool:
    """What a full name of the script stands for: a tool, and the device it runs on."""

    tool: ScriptTool
    device: ScriptDevice | None = None


class ScriptCatalogue:
    """The names of one plan. Implements ``ToolNames`` for the language check."""

    def __init__(self, inputs: PlanningInputs, requester_id: str | None = None) -> None:
        """``requester_id`` is the device the request came from."""
        capabilities = {name: entry for name, entry in inputs.capabilities.items() if not name.startswith("chat.")}
        families = {_script_name(name).split(".")[0] for name in capabilities}
        self.devices = script_devices(
            inputs.devices,
            inputs.offline_devices,
            inputs.folders,
            taken={*MODULES, *RESERVED_NAMES, *families, *(tool.name for tool in SHELL_TOOLS), TEMP, OPEN, THIS_DEVICE},
        )
        #: The device the request came from, also when nothing can run on it now.
        self.holder = next((device for device in self.devices if device.id == requester_id), None)
        self.requester = self.holder if self.holder is not None and self.holder.online else None
        self._device_names = {name: device for device in self.devices for name in (device.name, *device.other_names)}
        self.tools: dict[str, ScriptTool] = {}
        self._schemas = {name: entry.get("parameters") or {} for name, entry in capabilities.items()}
        self._where: dict[str, tuple[ScriptDevice, ...]] = {}  # tool -> its devices; empty: no device is needed
        self._names: dict[str, NamedTool] = {}
        self._namespaces: set[str] = set(self._device_names)
        self._add_shell_tools(capabilities)
        self._add_other_tools(capabilities)
        self._add_files(capabilities)
        self.shown = {name for name, tool in self.tools.items() if tool.always_shown or tool.capability in inputs.shown}

    # -------------------------------------------------------------- building

    def _add_shell_tools(self, capabilities: Mapping[str, Mapping[str, Any]]) -> None:
        for row in SHELL_TOOLS:
            entry = capabilities.get(row.capability)
            if entry is not None:
                where = () if row.work is Work.ANYWHERE else self._devices_of(entry)
                if row.work is Work.FROM_A_DEVICE:
                    where = tuple(device for device in self.devices if device.online)
                self._add(_from_row(row, entry), where)

    def _add_other_tools(self, capabilities: Mapping[str, Mapping[str, Any]]) -> None:
        covered = {row.capability for row in SHELL_TOOLS}
        for capability, entry in sorted(capabilities.items()):
            if capability in covered or capability.startswith(LEFT_OUT):
                continue
            name = _free_name(_script_name(capability), self.tools)
            self._add(_from_entry(name, capability, entry), self._devices_of(entry))

    def _add_files(self, capabilities: Mapping[str, Mapping[str, Any]]) -> None:
        for capability in (READ_FILE, WRITE_FILE):
            for device in self._devices_of(capabilities.get(capability) or {}):
                self._names.setdefault(f"{device.name}.{OPEN}", NamedTool(_open_tool(READ_FILE), device))
        if KEEP_FILE in capabilities:
            self._namespaces.add(DOCUMENT)
            self._names[f"{DOCUMENT}.{OPEN}"] = NamedTool(_open_tool(KEEP_FILE, doing="Saving {path} in Documents"))
        if CREATE_FILE in capabilities:
            self._namespaces.add(TEMP)
            self._names[f"{TEMP}.{OPEN}"] = NamedTool(_open_tool(CREATE_FILE))
            sender = next((tool for tool in self.tools.values() if tool.capability == SEND_FILE), None)
            if sender is not None:
                self._names[f"{TEMP}.{sender.name}"] = NamedTool(sender)

    def _add(self, tool: ScriptTool, where: tuple[ScriptDevice, ...]) -> None:
        self.tools[tool.name] = tool
        self._where[tool.name] = where
        for device in where:
            self._names[f"{device.name}.{tool.name}"] = NamedTool(tool, device)
            self._add_namespaces(f"{device.name}.{tool.name}")
        without_device = None
        if len(where) == 1 and tool.family:
            without_device = where[0]  # only the phone has contacts: `contacts.search` can mean nothing else
        elif tool.name in _HOLDER_TOOLS and self.requester in where:
            without_device = self.requester
        if without_device is not None or not where:
            self._names[tool.name] = NamedTool(tool, without_device)
            self._add_namespaces(tool.name)

    def _add_namespaces(self, name: str) -> None:
        parts = name.split(".")
        self._namespaces.update(".".join(parts[:length]) for length in range(1, len(parts)))

    def _devices_of(self, entry: Mapping[str, Any]) -> tuple[ScriptDevice, ...]:
        targets = {target.get("device_id") for target in entry.get("targets") or []}
        return tuple(device for device in self.devices if device.online and device.id in targets.difference(_NO_DEVICE))

    # -------------------------------------------------------------- what the language check asks

    def find(self, name: str) -> NamedTool | None:
        """What a full name stands for. ``desktop.ls`` is ``laptop.ls`` when they are the same device."""
        return self._names.get(self._main_name(name))

    def is_tool(self, name: str) -> bool:
        """Whether ``name`` can be called."""
        return self.find(name) is not None

    def opens_files(self, name: str) -> bool:
        """Whether ``name`` works like Python's ``open``: ``laptop.open``, and not ``laptop.app.open``."""
        found = self.find(name)
        return found is not None and found.tool.name == OPEN

    def is_namespace(self, name: str) -> bool:
        """Whether ``name`` is a device or a tool family."""
        return self._main_name(name) in self._namespaces

    def parameters(self, name: str) -> tuple[str, ...]:
        """The parameter names of a tool, in the order of positional arguments."""
        found = self._names[self._main_name(name)]
        return tuple(parameter.name for parameter in found.tool.parameters)

    def constant(self, name: str) -> Any:  # Any: the value of a constant, here always text
        """``laptop`` is the name of the device, ``laptop.downloads`` the path of the folder."""
        root, _, folder = name.partition(".")
        device = self._device_names.get(root)
        if device is None:
            return None
        return device.folders.get(folder) if folder else device.name

    def may_be_variable(self, name: str) -> bool:
        """A tool family may also be a variable: ``location = phone.location.get()``. A device or a tool may not."""
        return name in self._namespaces and name != TEMP and name not in {device.name for device in self.devices}

    def hint(self, name: str) -> str:
        """What to write instead of a name that does not exist."""
        root, _, rest = self._main_name(name).partition(".")
        device = self._device_names.get(root)
        if device is None:
            return self._hint_without_device(name)
        if not device.online:
            return f"{device.name} is offline; say so with print, or use another device"
        if rest == WRITE_METHOD:
            return f'{device.name}.{OPEN}(path, "w").{WRITE_METHOD}(text)'
        if not rest:
            return f"{device.name} is a device: {device.name}.ls(path)"
        if rest == WRITE_FILE and self.opens_files(f"{device.name}.{OPEN}"):
            return f'{device.name}.{OPEN}(path, "w").{WRITE_METHOD}(text) writes a file'
        called = [tool for tool, places in self._where.items() if device in places and self.tools[tool].capability == rest]
        if called:  # "files.read" is what PAI calls it, a script says "cat"
            return f"it is {device.name}.{called[0]}({', '.join(self.parameters(f'{device.name}.{called[0]}'))})"
        here = [tool for tool, places in self._where.items() if device in places]
        same_end = [tool for tool in here if tool.endswith(f".{rest}")]  # phone.info for phone.device.info
        close = self._family(rest, here) or same_end or (self._close(rest, here) if rest not in KnownFolder else [])
        if close:
            return f"{device.name} has {', '.join(close)}"
        elsewhere = [rest] if rest in self._where else self._family(rest, self._where)
        if elsewhere:
            return f"{device.name} does not have it; write {self._calls_of(elsewhere)}"
        return f"its folders are {', '.join(device.folders)}; its tools are described above"

    def _hint_without_device(self, name: str) -> str:
        if name in self._where:  # it exists, on more than one device or on one that has to be named
            return f"on which device? {self._calls_of([name])}"
        family = self._family(name, self._where)
        if family:
            on_devices = all(self._where[tool] for tool in family)
            return f"{'on which device?' if on_devices else 'there is'} {self._calls_of(family)}"
        close = self._close(name, self._where)
        return f"there is {self._calls_of(close)}" if close else ""

    @staticmethod
    def _family(name: str, tools: Iterable[str]) -> list[str]:
        """The tools of the family a name belongs to. ``watch`` is a tool and a family."""
        family = name.split(".")[0]
        found = [tool for tool in tools if tool.startswith(f"{family}.")]
        return [*([family] if family in tools and "." in name else []), *found]

    @staticmethod
    def _close(name: str, tools: Iterable[str]) -> list[str]:
        alike = [tool for tool in tools if ("." in tool) is ("." in name)]
        return difflib.get_close_matches(name, alike, _CLOSE_NAMES, _ALIKE)

    def _calls_of(self, tools: Sequence[str]) -> str:
        """How these tools are called, with their devices."""
        calls = [
            f"{place.name}.{tool}(...)" if place else f"{tool}(...)"
            for tool in tools
            for place in (self._where[tool] or (None,))
        ]
        return " or ".join(calls[:_MAX_CALLS_TOLD])

    def _main_name(self, name: str) -> str:
        root, dot, rest = name.partition(".")
        device = self._device_names.get(root)
        if device is None:
            return name
        full = f"{device.name}{dot}{rest}"
        if full not in self._names and rest.split(".")[0] in _BY_ID_FAMILIES and self._where.get(rest) == ():
            return rest
        return full

    def shown_capabilities(self) -> set[str]:
        """What the prompt describes."""
        return {self.tools[name].capability for name in self.shown}

    def places(self, tool: str) -> tuple[ScriptDevice, ...]:
        """The devices a tool is on."""
        return self._where.get(tool, ())

    def schema(self, capability: str) -> dict[str, Any]:  # Any: a JSON schema
        """The parameters of a capability as it declares them."""
        return dict(self._schemas.get(capability) or {})

    def device(self, name: str) -> ScriptDevice | None:
        """A device by any of its script names."""
        return self._device_names.get(name)

    def folders(self) -> set[str]:
        """Every folder the prompt names, and the folders the files tools may use."""
        return {path for device in self.devices for path in (*device.folders.values(), *device.allowed)}

    # -------------------------------------------------------------- what the prompt shows

    def device_lines(self) -> str:
        """The DEVICES block."""
        return "\n".join(f"- {device.line()}" for device in self.devices)

    def tool_lines(self, *, on_a_device: bool) -> str:
        """The well-known tools, on a device or without one."""
        chosen = [
            tool for tool in self.tools.values() if tool.always_shown and bool(self._where[tool.name]) is on_a_device
        ]
        return "\n".join(self.line(tool) for tool in chosen)

    def other_lines(self) -> str:
        """The other tools that fit the goal."""
        return "\n".join(
            self.line(tool) for name, tool in self.tools.items() if name in self.shown and not tool.always_shown
        )

    def hidden_families(self) -> str:
        """The families with tools that are not described, one line each."""
        hidden = dict.fromkeys(tool.family for name, tool in self.tools.items() if name not in self.shown)
        return "\n".join(f"- {name}: {FAMILIES[name]}" if name in FAMILIES else f"- {name}" for name in hidden)

    @staticmethod
    def result_line(tool: ScriptTool) -> str:
        """What a tool returns, as its line says it."""
        return describe(tool.result)[:_MAX_RESULT_CHARS]

    def line(self, tool: ScriptTool) -> str:
        """One tool: ``ls(path, limit=None)  # list of {name, size: int (bytes)}; biggest first (only server)``."""
        given = ", ".join(_shown_parameter(parameter) for parameter in tool.parameters)
        result = self.result_line(tool)
        notes = [note for note in ((result if result != TEXT.type else "text"), tool.hint) if note]
        if not tool.always_shown:
            notes = [note for note in (tool.hint, f"returns {result}" if result else "") if note]
        where = self._where[tool.name]
        everywhere = len(where) == sum(device.online for device in self.devices)
        place = f" (only {', '.join(device.name for device in where)})" if where and not everywhere else ""
        return f"{tool.name}({given})" + (f"  # {'; '.join(notes)}" if notes else "") + place

    def hidden_tools(self, names: Iterable[str]) -> list[str]:
        """Capabilities that are not described yet and belong to these names: a family (``maps``), a tool
        (``maps.geocode``), one that was guessed (``maps.distance``), each with or without a device in front."""
        wanted = set()
        for name in names:
            parts = name.split(".")
            wanted.add(parts[1] if len(parts) > 1 and parts[0] in self._device_names else parts[0])
        return sorted(
            tool.capability for name, tool in self.tools.items() if name not in self.shown and tool.family in wanted
        )


def _shown_parameter(parameter: ScriptParameter) -> str:
    text = parameter.name if parameter.required else f"{parameter.name}={parameter.default}"
    choices = parameter.value.choices if parameter.value else ()
    if (
        parameter.value
        and parameter.value.type is KindType.TRUTH
        and not parameter.required
        and parameter.default == "None"
    ):
        choices = ("True", "False")
    return f"{text}{{{'|'.join(choices)}}}" if 0 < len(choices) <= _MAX_CHOICES else text


def _script_name(capability: str) -> str:
    """A capability id as a dotted Python name: ``computer.click`` is ``screen_control.click``."""
    parts = [re.sub(r"\W", "_", part) or "_" for part in capability.split(".")]
    parts[0] = FAMILY_NAMES.get(parts[0], parts[0])
    return ".".join(f"_{part}" if part[0].isdigit() else part for part in parts)


def _free_name(name: str, used: Mapping[str, ScriptTool]) -> str:
    free, number = name, 2
    while free in used:
        free, number = f"{name}_{number}", number + 1
    return free


def _schema_of(entry: Mapping[str, Any]) -> tuple[Mapping[str, Any], Sequence[str]]:
    schema = entry.get("parameters") or {}
    return schema.get("properties") or {}, schema.get("required") or ()


def _largest_limit(properties: Mapping[str, Any]) -> int:  # Any: a JSON schema
    """The largest ``limit`` a capability takes, 0 when it has none or does not say."""
    most = (properties.get("limit") or {}).get("maximum")
    return most if isinstance(most, int) else 0


def _from_row(row: ShellTool, entry: Mapping[str, Any]) -> ScriptTool:
    properties, _required = _schema_of(entry)
    return ScriptTool(
        name=row.name,
        capability=row.capability,
        parameters=tuple(_row_parameter(parameter, properties) for parameter in row.parameters),
        fixed=row.fixed,
        view=row.view.model_copy(update={"largest_limit": _largest_limit(properties)}),
        result=_row_result(row, entry.get("output")),
        device_parameter=row.device_parameter,
        always_shown=True,
        hint=row.hint,
        doing=row.doing,
    )


def _row_parameter(parameter: ShellParameter, properties: Mapping[str, Any]) -> ScriptParameter:
    kind = kind_of_schema(properties.get(parameter.target))
    if parameter.inside:
        kind = TEXT
    if kind is not None and parameter.choices:
        kind = Kind(kind.type, choices=parameter.choices)
    return ScriptParameter(
        name=parameter.name,
        target=parameter.target,
        required=parameter.required,
        default=parameter.default,
        value=Kind(KindType.DEVICE) if parameter.is_device else kind,
        wording=parameter.wording,
        inside=parameter.inside,
        is_device=parameter.is_device,
    )


def _row_result(row: ShellTool, output: Mapping[str, Any] | None) -> Kind | None:
    view = row.view
    if view.kind is ViewKind.NOTHING:
        return None
    found = kind_of_schema(schema_at(output, view.path))
    if view.kind is ViewKind.VALUE:
        return Kind(found.type, first_part_of_file=row.capability == READ_FILE) if found else None
    known = (found.item if found and view.kind is ViewKind.RECORDS else found) or Kind(KindType.RECORD)
    names = view.fields or tuple(known.fields)
    fields: dict[str, Kind | None] = {name: _row_field(row, name, known.fields.get(name)) for name in names}
    if view.full_path:
        fields = {"name": fields.pop("name", TEXT), "path": TEXT, **fields}
    record = Kind(KindType.RECORD, fields=fields)
    return Kind(KindType.LIST, item=record) if view.kind is ViewKind.RECORDS else record


def _row_field(row: ShellTool, name: str, kind: Kind | None) -> Kind | None:
    if name in row.view.times:
        return DATETIME
    if kind is None:
        return None
    return Kind(
        kind.type,
        fields=kind.fields,
        item=kind.item,
        choices=row.states.get(name, ()),
        use_instead=row.free_text.get(name, ""),
        note=row.notes.get(name, ""),
    )


def _takes_one_value(schema: Any) -> bool:  # Any: part of a JSON schema
    """Whether a parameter accepts several types, and a list is not among them: a place on the map, for example."""
    choices = (schema.get("anyOf") if isinstance(schema, Mapping) else None) or ()
    return bool(choices) and not any(part.get("type") == "array" for part in choices if isinstance(part, Mapping))


def _from_entry(name: str, capability: str, entry: Mapping[str, Any]) -> ScriptTool:
    """A tool without a row: its own parameters, required ones first, and its whole result."""
    properties, required = _schema_of(entry)
    order = [*(name for name in required if name in properties), *(name for name in properties if name not in required)]
    output = kind_of_schema(entry.get("output"))
    description = _FIRST_SENTENCE.split(" ".join(str(entry.get("description") or "").split()))[0]
    return ScriptTool(
        name=name,
        capability=capability,
        parameters=tuple(
            ScriptParameter(
                name=part,
                target=part,
                required=part in required,
                value=kind_of_schema(properties[part]),
                one_value=_takes_one_value(properties[part]),
            )
            for part in order
            if part.isidentifier()
        ),
        view=ResultView(
            kind=ViewKind.RECORD,
            largest_limit=_largest_limit(properties),
            all_at_once=output is not None and {TOTAL, TRUNCATED} <= output.fields.keys(),
        ),
        result=output,
        hint=description[:_MAX_DESCRIPTION_CHARS].rstrip(".;:"),
        doing=description[:_MAX_DESCRIPTION_CHARS].rstrip(".;:"),
    )


def _open_tool(capability: str, *, doing: str = "Opening {path}") -> ScriptTool:
    """``<device>.open``. Which capability it is depends on the mode; the compiler decides."""
    return ScriptTool(
        name=OPEN,
        capability=capability,
        parameters=tuple(
            ScriptParameter(name=name, target=name, required=name == OPEN_PARAMETERS[0], value=TEXT)
            for name in OPEN_PARAMETERS
        ),
        always_shown=True,
        doing=doing,
    )
