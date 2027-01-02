"""The tools, devices and folders one script uses, stored with its plan (PAI-ORCH-044, section 5.2).

A later look at the script needs the same names as the first one. The catalogue cannot promise that: a device that went
offline gives its name to another one, and a tool can be switched off. So the plan keeps what its script uses.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from pai.planning.artifacts import is_file_param, is_path_like_param
from pai.planning.plan_links import OUTPUT_PATH_PARAMETERS, WRITTEN_PATH_PARAMETERS
from pai.planning.script.catalogue import NamedTool, ScriptCatalogue
from pai.planning.script.devices import ScriptDevice
from pai.planning.script.language import OPEN_PARAMETERS
from pai.planning.script.program import NameKind, Program
from pai.planning.script.shell_names import (
    CREATE_FILE,
    FILE_TEXT,
    KEEP_FILE,
    READ_AT_MOST,
    READ_FILE,
    WRITE_FILE,
    ResultView,
)
from pai.planning.script.sites import CONTENT

_MAKES_PATH = {**WRITTEN_PATH_PARAMETERS, "files.mkdir": frozenset({"path"})}
_FILES = frozenset({READ_FILE, WRITE_FILE, CREATE_FILE, KEEP_FILE})
#: How much of a file is read: one of these, never two.
PARTS_OF_FILE = frozenset({"head", "tail"})
_LIMIT = "limit"


class TableDevice(BaseModel):
    """A device of the script."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    label: str = Field(description="How a parameter names it: as the user does, or its id when two are called the same")


class TableParameter(BaseModel):
    """A parameter of the script and where its value goes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    target: str
    wording: str = "{}"
    inside: str = ""
    is_device: bool = False


class TableTool(BaseModel):
    """A tool as the script calls it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    device: str = Field(default="", description="Id of the device it runs on")
    parameters: tuple[TableParameter, ...] = ()
    view: ResultView = ResultView()


class ScriptTable(BaseModel):
    """Implements ``ToolNames`` for a script that passed the checks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tools: dict[str, TableTool] = Field(default_factory=dict, description="By the full name in the script")
    constants: dict[str, str] = Field(default_factory=dict, description="laptop.downloads -> its path")
    devices: dict[str, TableDevice] = Field(default_factory=dict)

    def is_tool(self, name: str) -> bool:
        """Whether ``name`` can be called."""
        return name in self.tools

    def opens_files(self, name: str) -> bool:
        """Whether ``name`` works like Python's ``open``."""
        return name in self.tools and self.parameters(name) == OPEN_PARAMETERS

    def is_namespace(self, name: str) -> bool:
        """Whether ``name`` is a device or a tool family."""
        return name in self.devices or any(tool.startswith(f"{name}.") for tool in self.tools)

    def parameters(self, name: str) -> tuple[str, ...]:
        """The parameter names of a tool, in the order of positional arguments."""
        return tuple(parameter.name for parameter in self.tools[name].parameters)

    def constant(self, name: str) -> str | None:
        """A device or one of its folders."""
        return self.constants.get(name)

    def may_be_variable(self, name: str) -> bool:
        """Whether a script may use the name of a tool family for itself."""
        return name not in self.devices

    def hint(self, _name: str) -> str:
        """Nothing: the script was accepted before."""
        return ""

    def parameters_of(self, tool: str, capability: str, given: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        """What the capability is called with when the script gives ``given``. What is not in it is left out.

        Raises ``ValueError`` when a value is no device where one is needed."""
        if capability in _FILES and self.opens_files(tool):
            return _file_parameters(capability, given)
        parameters: dict[str, JsonValue] = {}
        for parameter in self.tools[tool].parameters:
            value = given.get(parameter.name)
            if value is None:
                continue  # `limit=None` means: not given
            if parameter.is_device:
                if str(value) not in self.devices:
                    raise ValueError(f"{parameter.name} is not a device")
                value = self.devices[str(value)].label
            elif parameter.wording != "{}":
                value = parameter.wording.format(value)
            elif parameter.inside:
                value = {parameter.inside: value}
            elif isinstance(value, dict) and "path" in value and takes_file(capability, parameter.target):
                value = value["path"]  # `server.cat(file)`: a file of a listing stands for its path
            parameters[parameter.target] = value
        view = self.tools[tool].view
        if view.all_at_once and view.largest_limit:
            parameters.setdefault(_LIMIT, view.largest_limit)
        return _bounded(parameters) if capability == READ_FILE else parameters


def takes_file(capability: str, parameter: str) -> bool:
    """Whether a parameter names a file or folder."""
    return is_path_like_param(capability, parameter) or is_file_param(capability, parameter)


def makes_path(capability: str, parameter: str) -> bool:
    """Whether a parameter names a file or folder that the step makes, and not one that has to be there."""
    return parameter in OUTPUT_PATH_PARAMETERS or parameter in _MAKES_PATH.get(capability, ())


def _file_parameters(capability: str, given: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """``open`` is one call that reads, or one that writes everything at once."""
    path = {} if given.get("path") is None else {"name" if capability == CREATE_FILE else "path": given["path"]}
    if capability == READ_FILE:
        return _bounded(path)
    content = {"content": given[CONTENT]} if CONTENT in given else {}
    if capability == KEEP_FILE:  # Documents has no folders, and a second report does not replace the first
        name = {"name": posixpath.basename(str(given["path"]))} if path else {}
        return {**name, **content, "if_exists": "number", **({"append": True} if given.get("mode") == "a" else {})}
    return {**path, **content, **({"append": True} if given.get("mode") == "a" else {})}


def _bounded(parameters: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A read that says how much it wants. Without that a device refuses a file it cannot return whole."""
    if PARTS_OF_FILE & parameters.keys():
        return parameters
    return {**parameters, "length": READ_AT_MOST}


def table_of(program: Program, catalogue: ScriptCatalogue) -> ScriptTable:
    """Everything ``program`` uses out of ``catalogue``."""
    tools: dict[str, TableTool] = {}
    constants: dict[str, str] = {}
    names: set[str] = set()
    for reference in program.references.values():
        names.add(reference.name.split(".")[0])
        if reference.kind in (NameKind.TOOL, NameKind.OPEN):
            found = catalogue.find(reference.name)
            if found is None:
                raise ValueError(f"the script uses {reference.name}, which is no tool")
            tools[reference.name] = _tool(found, is_open=reference.kind is NameKind.OPEN)
        elif reference.kind is NameKind.SCHEDULE:
            tools[reference.name] = TableTool()  # gives nothing, and its time is written into the step
        elif reference.kind is NameKind.CONSTANT:
            constants[reference.name] = str(catalogue.constant(reference.name))
    devices = {name: device for name in names if (device := catalogue.device(name)) is not None}
    devices |= {name: device for name in constants.values() if (device := catalogue.device(name)) is not None}
    return ScriptTable(
        tools=tools,
        constants=constants,
        devices={name: TableDevice(id=device.id, label=label(device, catalogue)) for name, device in devices.items()},
    )


def label(device: ScriptDevice, catalogue: ScriptCatalogue) -> str:
    """How a parameter names a device: as the user does, because they read it when they are asked."""
    alike = [other for other in catalogue.devices if other.label.casefold() == device.label.casefold()]
    return device.label if len(alike) == 1 else device.id


def _tool(found: NamedTool, *, is_open: bool) -> TableTool:
    return TableTool(
        device=found.device.id if found.device is not None else "",
        parameters=tuple(
            TableParameter(
                name=part.name,
                target=part.target,
                wording=part.wording,
                inside=part.inside,
                is_device=part.is_device,
            )
            for part in found.tool.parameters
        ),
        view=FILE_TEXT if is_open else found.tool.view,
    )
