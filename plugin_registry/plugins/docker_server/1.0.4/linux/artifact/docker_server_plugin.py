"""docker_server: look at and restart Docker containers on a SERVER device (ps, logs, inspect, stats, start/stop/restart).

Uses the ``docker`` command line with a fixed argument list (never a shell) and a validated container name, so it
needs a server device that can run ``docker``. Access to Docker is close to root on that machine, so:

* start, stop and restart always ask the user (``requireConfirmation``) and name exactly one container;
* nothing can create a container, run a command inside one, mount anything or change an image;
* logs and the environment are shown with secrets blanked, and ``docker.inspect`` lists environment variable NAMES only.

Results follow plugin_registry/interface/CONTRACT.md: ``{"ok": true, ...}`` or ``{"ok": false, "error": code, ...}``.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional

CAPABILITIES = ("docker.ps", "docker.logs", "docker.inspect", "docker.stats", "docker.start", "docker.stop",
                "docker.restart")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
SINCE = re.compile(r"^\d{1,4}[smhd]$")
OUTPUT_MAX = 200 * 1024
TIMEOUT = 30
_SECRET = re.compile(r"(?i)((?:pass(?:word|wd)?|token|secret|api[-_]?key|auth|credential|private[-_]?key)[\w-]*)"
                     r"(\s*[=:]\s*|\s+)((?:bearer|basic)\s+)?(\S+)")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_ONE_LINE = re.compile(r"[\t\r\n]+")


def _fail(code: str, message: str, hint: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


def redact(text: str) -> str:
    return _BEARER.sub(r"\1***", _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}***", text))


def _docker(*args: str) -> Dict[str, Any]:
    exe = shutil.which("docker")
    if exe is None:
        return _fail("docker_not_available", "Docker is not installed (or not on the PATH) on this server.")
    try:
        done = subprocess.run([exe, *args], capture_output=True, timeout=TIMEOUT, check=False,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C",
                                   "DOCKER_HOST": os.environ.get("DOCKER_HOST", ""), "HOME": os.environ.get("HOME", "/")})
    except subprocess.TimeoutExpired:
        return _fail("timeout", f"docker did not answer within {TIMEOUT} s.")
    if done.returncode != 0:
        text = done.stderr.decode("utf-8", "replace").strip()
        if "permission denied" in text.lower():
            return _fail("permission_denied", "The PAI agent's user may not use Docker on this server.")
        if "no such container" in text.lower() or "no such object" in text.lower():
            return _fail("container_not_found", "There is no such container.")
        if "cannot connect" in text.lower():
            return _fail("docker_not_running", "The Docker service is not running.")
        return _fail("docker_failed", text.splitlines()[0][:300] if text else "docker failed.")
    data = done.stdout[:OUTPUT_MAX]
    return {"ok": True, "text": data.decode("utf-8", "replace"), "truncated": len(done.stdout) > OUTPUT_MAX}


def _container(params: Dict[str, Any]) -> Optional[str]:
    value = params.get("container")
    return value if isinstance(value, str) and NAME.fullmatch(value) else None


_BAD = _fail("bad_parameter", "'container' must be a container name or id.")


def _rows(text: str) -> List[Dict[str, Any]]:
    """One object per ``{{json .}}`` line; an unreadable line, or one that is not an object, is skipped."""
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _field(row: dict[str, Any], key: str) -> str:
    """A docker field as one line of text: tabs and line breaks become spaces so a value cannot split a row of
    ``entries``, and a non-text value (null, a number) becomes its text (or "")."""
    value = row.get(key)
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value) if isinstance(value, (dict, list)) else str(value)
    return _ONE_LINE.sub(" ", text)


_CREATED_PARTS = 3                                      # date, time, offset; the zone name after them is ignored


def _iso_created(text: str) -> str:
    """Docker's CreatedAt (``2026-12-01 10:30:00 +0000 UTC``) as ISO-8601 UTC (``2026-12-01T10:30:00Z``); any other
    text is returned as given."""
    parts = text.split(" ")
    if len(parts) >= _CREATED_PARTS:
        try:
            stamp = datetime.strptime(" ".join(parts[:3]), "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            return text
        return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return text


def _ps(p: Dict[str, Any]) -> Dict[str, Any]:
    args = ["ps", "--no-trunc", "--format", "{{json .}}"]
    if p.get("all") in (True, "true"):
        args.insert(1, "--all")
    if p.get("name"):
        if not isinstance(p["name"], str) or not NAME.fullmatch(p["name"]):
            return _fail("bad_parameter", "'name' must be a container name.")
        args += ["--filter", f"name={p['name']}"]
    out = _docker(*args)
    if not out["ok"]:
        return out
    containers = [{"name": _field(r, "Names"), "image": _field(r, "Image"), "state": _field(r, "State"),
                   "status": _field(r, "Status"), "ports": _field(r, "Ports"),
                   "created": _iso_created(_field(r, "CreatedAt"))} for r in _rows(out["text"])]
    lines = [f"{c['name']}\t{c['image']}\t{c['state']}\t{c['status']}\t{c['ports']}" for c in containers]
    # entries: name\timage\tstate\tstatus\tports (kept for older planners); containers: the same rows as objects,
    # in the same order, so a later step can pick one by field (data.select).
    return {"ok": True, "count": len(lines), "entries": "".join(x + "\n" for x in lines), "containers": containers}


def _logs(p: Dict[str, Any]) -> Dict[str, Any]:
    name = _container(p)
    if name is None:
        return _BAD
    try:
        tail = max(1, min(int(p.get("tail", 100)), 2000))
    except (TypeError, ValueError):
        tail = 100
    args = ["logs", "--tail", str(tail), "--timestamps"]
    if p.get("since"):
        if not isinstance(p["since"], str) or not SINCE.fullmatch(p["since"]):
            return _fail("bad_parameter", "'since' must look like 30m, 2h or 1d.")
        args += ["--since", p["since"]]
    out = _docker(*args, name)
    if not out["ok"]:
        return out
    return {"ok": True, "container": name, "text": redact(out["text"]), "truncated": out["truncated"]}


def _inspect(p: Dict[str, Any]) -> Dict[str, Any]:
    name = _container(p)
    if name is None:
        return _BAD
    out = _docker("inspect", name)
    if not out["ok"]:
        return out
    try:
        c = json.loads(out["text"])[0]
    except (ValueError, IndexError):
        return _fail("docker_failed", "Docker returned something unreadable.")
    state, cfg, host = c.get("State") or {}, c.get("Config") or {}, c.get("HostConfig") or {}
    ports = sorted((c.get("NetworkSettings") or {}).get("Ports") or {})
    mounts = [f"{m.get('Source', '')} -> {m.get('Destination', '')}{'' if m.get('RW', True) else ' (ro)'}"
              for m in c.get("Mounts") or []]
    return {"ok": True, "container": name, "image": cfg.get("Image", ""), "status": state.get("Status", ""),
            "running": bool(state.get("Running")), "started_at": state.get("StartedAt", ""),
            "exit_code": state.get("ExitCode"), "restart_count": c.get("RestartCount", 0),
            "restart_policy": (host.get("RestartPolicy") or {}).get("Name", ""),
            "health": (state.get("Health") or {}).get("Status", ""), "ports": ports, "mounts": mounts,
            "env_names": sorted(e.split("=", 1)[0] for e in cfg.get("Env") or [])}      # names only, never values


def _stats(p: Dict[str, Any]) -> Dict[str, Any]:
    args = ["stats", "--no-stream", "--format", "{{json .}}"]
    if p.get("container"):
        name = _container(p)
        if name is None:
            return _BAD
        args.append(name)
    out = _docker(*args)
    if not out["ok"]:
        return out
    rows = list(_rows(out["text"]))
    lines = [f"{r.get('Name', '')}\t{r.get('CPUPerc', '')}\t{r.get('MemUsage', '')}\t{r.get('MemPerc', '')}\t{r.get('NetIO', '')}"
             for r in rows]
    # entries: name\tcpu\tmemory\tmem%\tnetwork (kept for older planners); containers: the same rows as objects, in the
    # same order, so a later step can pick one by field (data.select). A percentage docker did not report as a number is
    # left out of the object, never guessed.
    containers = []
    for r in rows:
        c: Dict[str, Any] = {"name": _field(r, "Name"), "memory": _field(r, "MemUsage"), "network": _field(r, "NetIO")}
        for key, raw in (("cpu_percent", r.get("CPUPerc")), ("memory_percent", r.get("MemPerc"))):
            value = _percent(raw)
            if value is not None:
                c[key] = value
        containers.append(c)
    return {"ok": True, "count": len(lines), "entries": "".join(x + "\n" for x in lines), "containers": containers}


def _percent(raw: Any) -> Optional[float]:
    """``"12.5%"`` -> 12.5; anything else -> None."""
    try:
        return float(str(raw).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None


def _change(verb: str):
    def run(p: Dict[str, Any]) -> Dict[str, Any]:
        name = _container(p)
        if name is None:
            return _BAD
        out = _docker(verb, name)
        return out if not out["ok"] else {"ok": True, "container": name, "action": verb}
    return run


_OPS = {"docker.ps": _ps, "docker.logs": _logs, "docker.inspect": _inspect, "docker.stats": _stats,
        "docker.start": _change("start"), "docker.stop": _change("stop"), "docker.restart": _change("restart")}


class DockerServerPlugin:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def describe(self) -> Dict[str, Any]:
        return {"name": "docker_server", "capabilities": list(CAPABILITIES), "permissions": ["server", "process"]}

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        op = _OPS.get(capability)
        if op is None:
            return _fail("unknown_capability", f"Unknown capability: {capability}")
        params = parameters if isinstance(parameters, dict) else {}
        return await asyncio.to_thread(op, params)

    async def shutdown(self) -> None:
        return None


def create_plugin(config: Optional[Dict[str, Any]] = None) -> DockerServerPlugin:
    return DockerServerPlugin(config)
