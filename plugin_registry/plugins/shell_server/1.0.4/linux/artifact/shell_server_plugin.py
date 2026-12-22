"""shell_server: run a whitelisted command on a SERVER device (same ``shell.exec`` as the desktop Shell plugin).

The command is never given to a shell: it is split into arguments (``shlex``) and executed directly, so ``;  & | > < $ ` ``
and newlines are rejected outright and cannot be smuggled in. On top of the same prefix whitelist as the desktop plugin:

* git runs with the config hardened (fsmonitor, hooks, pager off) and is refused in a repository whose config names a program;
* the default list only LOOKS (no cp, mv, mkdir, no interactive tools); ``PAI_SHELL_WHITELIST`` (semicolon separated)
  REPLACES it;
* a few options that turn a looking command into a changing one are refused (``find -exec/-delete``, ``git -c``,
  ``git --output``);
* the working folder is the home folder, or ``cwd`` when it is inside ``PAI_SHELL_CWD_ROOTS`` (default: home);
* no argument may name a system or secret place (``/etc``, ``/proc``, ``/sys``, ``/dev``, ``/root``, ``/boot``, SSH/cloud
  key folders, the device's own ``~/.pai``), after symlinks are resolved, and neither may the working folder;
* time limit 1-300 s (the whole process group is killed), output READ only up to 200 KB per stream (a command that
  produces more, such as ``cat /dev/zero``, is killed there instead of buffered), secrets and private keys blanked.

Results follow plugin_registry/interface/CONTRACT.md: ``{"ok": true, ...}`` or ``{"ok": false, "error": code, ...}``.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
import subprocess
import threading
from typing import Any, Dict, List, Optional

FORBIDDEN = set(";&|<>$`\n\r\x00")
OUTPUT_MAX = 200 * 1024
DEFAULT_WHITELIST = (
    "ls", "pwd", "whoami", "date", "uptime", "hostname", "uname", "df", "du", "free", "ps", "vmstat", "iostat",
    "cat", "head", "tail", "wc", "grep", "find", "stat", "file", "echo",
    "git status", "git log", "git diff", "git branch", "git show",
    "systemctl status", "systemctl list-units",
    "docker ps", "docker images", "docker logs",
)
# (first word, option) pairs that make a read-only command change things or run another program.
DENIED_OPTIONS = {
    "find": ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"),
    "git": ("-c", "--output", "--exec-path", "--ext-diff", "--textconv", "--open-files-in-pager", "-O", "--no-index"),
    "docker": ("--host", "-H", "--config", "--context"),
}
_SECRET = re.compile(r"(?i)((?:pass(?:word|wd)?|token|secret|api[-_]?key|auth|credential|private[-_]?key)[\w-]*)"
                     r"(\s*[=:]\s*|\s+)((?:bearer|basic)\s+)?(\S+)")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
HARD_DENY = ("/etc", "/proc", "/sys", "/root", "/boot", "/dev")
SECRET_DIRS = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.kube", "~/.docker", "~/.config/gcloud", "~/.password-store",
               "~/.local/share/keyrings", "~/.pai")
# Commands that walk a whole tree: the filesystem root as an argument would walk into the denied places.
RECURSIVE = ("find", "grep", "du", "ls")
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")


def _fail(code: str, message: str, hint: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


def redact(text: str) -> str:
    text = _PRIVATE_KEY.sub("[private key removed]", text)
    return _BEARER.sub(r"\1***", _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}***", text))


def whitelist() -> List[str]:
    raw = os.environ.get("PAI_SHELL_WHITELIST")
    if raw is None or not raw.strip():
        return list(DEFAULT_WHITELIST)
    return [p.strip() for p in raw.split(";") if p.strip()]


def allowed(command: str, prefixes: List[str]) -> bool:
    """The command is exactly a whitelisted prefix, or starts with one followed by a space or tab."""
    if not command or any(c in FORBIDDEN for c in command):
        return False
    text = command.strip()
    for prefix in prefixes:
        if text == prefix or (text.startswith(prefix) and len(text) > len(prefix) and text[len(prefix)] in " \t"):
            return True
    return False


def _roots() -> List[str]:
    items = [p for p in (os.environ.get("PAI_SHELL_CWD_ROOTS") or "").split(";") if p.strip()]
    return [os.path.realpath(os.path.expanduser(p)) for p in (items or [os.path.expanduser("~")])]


def _cwd(requested: Any) -> Optional[str]:
    home = os.path.realpath(os.path.expanduser(os.environ.get("PAI_SHELL_DEFAULT_CWD") or "~"))
    if not requested:
        return home
    real = os.path.realpath(os.path.abspath(os.path.expanduser(str(requested))))
    for root in _roots():
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return real if os.path.isdir(real) else None
    return None


def _real(path: str, cwd: str) -> str:
    return os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def denied_path(argv: List[str], cwd: str) -> Optional[str]:
    """The first argument (or the working folder) that points into a system or secret place, else None.

    Every non-option word is resolved against ``cwd`` with symlinks followed, so ``cat key`` inside ``~/.ssh`` and
    ``cat ./link`` to ``/etc/shadow`` are caught as well as ``cat /etc/shadow``. ``--opt=value`` is checked on its value.
    A word that is not a path (a grep pattern) is checked too: refusing a pattern that happens to spell ``/etc`` is the
    safe side of that doubt.
    """
    deny = [os.path.realpath(os.path.expanduser(d)) for d in (*HARD_DENY, *SECRET_DIRS)]
    candidates = [("the working folder", cwd)]
    for word in argv[1:]:
        value = word.split("=", 1)[1] if word.startswith("--") and "=" in word else word
        if value.startswith("-") or not value:
            continue
        candidates.append((word, value))
    for label, value in candidates:
        real = _real(value, cwd)
        if any(_within(real, d) for d in deny):
            return label
        if real == os.sep and os.path.basename(argv[0]) in RECURSIVE and label != "the working folder":
            return label
    return None


def _drain(stream: Any, cap: int, box: List[Any], proc: "subprocess.Popen[bytes]") -> None:
    """Read ``stream`` keeping at most ``cap`` bytes; past that the command is killed, not buffered."""
    chunks: List[bytes] = []
    size = 0
    while True:
        data = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
        if not data:
            break
        if size < cap:
            chunks.append(data[: cap - size])
        size += len(data)
        if size > cap:
            box[1] = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            break
    box[0] = b"".join(chunks)
    box.append(size)


def _denied_option(argv: List[str]) -> Optional[str]:
    for flag in DENIED_OPTIONS.get(os.path.basename(argv[0]), ()):
        if any(a == flag or (flag.startswith("--") and a.startswith(flag + "=")) for a in argv[1:]):
            return flag
    return None


GIT_EXEC_KEY = re.compile(r"^(filter\..+\.(clean|smudge|process)|diff\..+\.(command|textconv)|merge\..+\.(driver|recursive)"
                          r"|(include|includeif)\..*)$")
# Overrides given through the environment: command-line scope, so the repository config cannot undo them.
GIT_OVERRIDES = (("core.fsmonitor", "false"), ("core.hooksPath", "/dev/null"), ("core.pager", "cat"),
                  ("core.sshCommand", "false"), ("protocol.ext.allow", "never"), ("diff.external", ""),
                  ("gc.auto", "0"), ("core.untrackedCache", "false"))


def _git_env(cwd: str) -> Dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0",
           "HOME": os.environ.get("HOME", "/nonexistent"), "GIT_CONFIG_COUNT": str(len(GIT_OVERRIDES))}
    env["HOME"] = "/nonexistent"
    for i, (k, v) in enumerate(GIT_OVERRIDES):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    return env


def _git_unsafe_keys(cwd: str, env: Dict[str, str]) -> List[str]:
    """Config keys of the repository at ``cwd`` that make git run a program (listing config runs nothing)."""
    try:
        done = subprocess.run(["git", "--no-pager", "config", "--list", "-z"], cwd=cwd, capture_output=True, timeout=15,
                              check=False, env={k: v for k, v in env.items() if not k.startswith("GIT_CONFIG_KEY")
                                                and not k.startswith("GIT_CONFIG_VALUE") and k != "GIT_CONFIG_COUNT"})
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    out = []
    for entry in done.stdout.decode("utf-8", "replace").split("\x00"):
        key = entry.split("\n", 1)[0].strip().lower()
        if key and GIT_EXEC_KEY.match(key):
            out.append(key)
    return out


def _clip(data: bytes, cut: bool = False) -> str:
    text = data[:OUTPUT_MAX].decode("utf-8", "replace")
    return redact(text) + ("\n[output cut]" if cut or len(data) > OUTPUT_MAX else "")


def _timeout(params: Dict[str, Any]) -> int:
    raw = params.get("timeout_sec", params.get("timeoutSec", 30))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 30
    return 30 if value <= 0 else min(value, 300)


def run(params: Dict[str, Any]) -> Dict[str, Any]:
    command = params.get("command")
    if not isinstance(command, str) or not command.strip():
        return _fail("missing_required_param", "command is required.")
    if not allowed(command, whitelist()):
        return _fail("command_not_whitelisted", "That command is not on this server's list.",
                     hint="Metacharacters (; & | > < $ `) are never allowed. Set PAI_SHELL_WHITELIST on the device to change the list.",
                     command=command)
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return _fail("bad_command", f"The command could not be split into arguments: {exc}")
    option = _denied_option(argv)
    if option:
        return _fail("option_not_allowed", f"'{option}' is not allowed with {argv[0]}: it can change things or run another program.")
    cwd = _cwd(params.get("cwd"))
    if cwd is None:
        return _fail("cwd_outside_allowed_roots", f"'{params.get('cwd')}' is not a folder inside this device's allowed shell folders.")
    refused = denied_path(argv, cwd)
    if refused:
        return _fail("path_denied", f"'{refused}' is a system or secret place PAI never opens.",
                     hint="Use the Files plugin for files in the allowed folders.")
    limit = _timeout(params)
    env = None
    if os.path.basename(argv[0]) == "git":
        env = _git_env(cwd)
        bad = _git_unsafe_keys(cwd, env)
        if bad:
            return _fail("unsafe_repository_config", "This repository's config names a program git would run ("
                         + ", ".join(sorted(set(bad))[:5]) + "), so git is not run there.")
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except FileNotFoundError:
        return _fail("command_not_found", f"'{argv[0]}' is not installed on this server.")
    except OSError as exc:
        return _fail("exec_failed", f"Could not start the command: {exc.strerror or exc}")
    timed_out = False
    boxes: List[List[Any]] = [[b"", False], [b"", False]]
    readers = [threading.Thread(target=_drain, args=(stream, OUTPUT_MAX + 1, box, proc), daemon=True)
               for stream, box in ((proc.stdout, boxes[0]), (proc.stderr, boxes[1]))]
    for reader in readers:
        reader.start()
    try:
        proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait()
    for reader in readers:
        reader.join(timeout=5)
    out, err = boxes[0][0], boxes[1][0]
    cut_out, cut_err = bool(boxes[0][1]), bool(boxes[1][1])
    result: Dict[str, Any] = {"ok": proc.returncode == 0 and not timed_out, "exit_code": proc.returncode,
                              "stdout": _clip(out, cut_out), "stderr": _clip(err, cut_err), "timed_out": timed_out,
                              "command": redact(command), "cwd": cwd}
    if timed_out:
        result.update(error="timeout", message=f"The command took longer than {limit} s and was stopped.")
    elif proc.returncode != 0:
        result.update(error="command_failed", message=f"The command exited with code {proc.returncode}.")
    return result


class ShellServerPlugin:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def describe(self) -> Dict[str, Any]:
        return {"name": "shell_server", "capabilities": ["shell.exec"], "permissions": ["shell"]}

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        if capability != "shell.exec":
            return _fail("unknown_capability", f"Unknown capability: {capability}")
        return await asyncio.to_thread(run, parameters if isinstance(parameters, dict) else {})

    async def shutdown(self) -> None:
        return None


def create_plugin(config: Optional[Dict[str, Any]] = None) -> ShellServerPlugin:
    return ShellServerPlugin(config)
