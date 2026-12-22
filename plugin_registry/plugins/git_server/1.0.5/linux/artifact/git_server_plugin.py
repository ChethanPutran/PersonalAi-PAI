"""git_server: read-only questions about git repositories on a SERVER device (status, log, diff, show, branches).

Nothing here changes a repository. Every call is ``git`` run with a fixed argument list (never a shell), inside a folder
the owner allowed, and hardened against what a repository's own config could otherwise make git run:

* ``core.fsmonitor``, ``core.hooksPath``, ``core.pager``, external diff and text-conversion programs are switched off;
* a repository whose own config names a program git would run (``filter.*.clean|smudge|process``, ``diff.*.textconv|command``,
  ``merge.*.driver``, ``include``/``includeIf``) is REFUSED (``unsafe_repository_config``):
  ``-c`` overrides cannot name drivers that are not known in advance;
* refs and file names are validated and always come after ``--``; a ref can never start with ``-``;
* the user's and the system's git config are not read; output is cut at 100 KB; every call has a time limit.

The allowed folders are ``PAI_GIT_ROOTS`` (";"-separated, set by the device agent from the owner's settings), else
``/data/pai``; system and secret folders are never reachable. Results follow plugin_registry/interface/CONTRACT.md.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional

ROOTS_ENV = "PAI_GIT_ROOTS"
DEFAULT_ROOTS = ("/data/pai",)
HARD_DENY = ("/etc", "/proc", "/sys", "/root", "/boot", "/dev")
SECRET_DIRS = ("~/.ssh", "~/.gnupg", "~/.aws", "~/.kube", "~/.docker", "~/.config/gcloud", "~/.password-store",
               "~/.local/share/keyrings")
CAPABILITIES = ("git.status", "git.log", "git.diff", "git.show", "git.branch")

OUTPUT_MAX = 100 * 1024
TIMEOUT = 30
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^@{}:+-]{0,200}$")
HARDEN = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat", "-c", "core.editor=true",
          "-c", "protocol.ext.allow=never", "-c", "diff.external=", "-c", "gc.auto=0", "-c", "core.sshCommand=false",
          "--no-pager", "--no-optional-locks"]


def _fail(code: str, message: str, hint: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


class _Refused(Exception):
    def __init__(self, result: Dict[str, Any]) -> None:
        self.result = result


def _real(path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(path)))


def _within(path: str, root: str) -> bool:
    return root == os.sep or path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def allowed_roots() -> List[str]:
    raw = os.environ.get(ROOTS_ENV)
    items = [p for p in raw.split(";") if p.strip()] if raw else list(DEFAULT_ROOTS)
    return [_real(p) for p in items]


def check_repo(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise _Refused(_fail("missing_required_param", "Missing required parameter: path (the repository folder)"))
    real = _real(raw)
    if any(_within(real, _real(d)) for d in (*HARD_DENY, *SECRET_DIRS)):
        raise _Refused(_fail("path_denied", f"'{raw}' is in a folder PAI never opens (system or secrets)."))
    if not any(_within(real, r) for r in allowed_roots()):
        raise _Refused(_fail("path_outside_allowed_roots", f"'{raw}' is outside the folders PAI may use on this device.",
                             "Add its folder under the Git plugin settings for this device."))
    if not os.path.isdir(real):
        raise _Refused(_fail("file_not_found", f"'{raw}' is not a folder that exists."))
    return real


def _ref(value: Any, name: str = "ref") -> str:
    if not isinstance(value, str) or not REF.fullmatch(value) or ".." in value.replace("...", ""):
        raise _Refused(_fail("bad_parameter", f"'{name}' must be a branch, tag or commit name."))
    return value


def _rel(value: Any) -> str:
    if not isinstance(value, str) or not value or value.startswith(("/", "-")) or "\x00" in value \
            or ".." in value.split("/"):
        raise _Refused(_fail("bad_parameter", "'file' must be a path inside the repository."))
    return value


# Config keys (lower-cased) through which a repository's own config makes git execute a program.
EXEC_KEY = re.compile(r"^(filter\..+\.(clean|smudge|process)|diff\..+\.(command|textconv)|merge\..+\.(driver|recursive)"
                      r"|(include|includeif)\..*)$")


def unsafe_config_keys(text: str) -> List[str]:
    """Keys from ``git config --list -z`` output that make git run a program."""
    bad = []
    for entry in text.split("\x00"):
        key = entry.split("\n", 1)[0].strip().lower()
        if key and EXEC_KEY.match(key):
            bad.append(key)
    return bad


def _git(repo: str, *args: str) -> Dict[str, Any]:
    exe = shutil.which("git")
    if exe is None:
        return _fail("git_not_available", "git is not installed on this server.")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "HOME": "/nonexistent",
           # git never climbs above an allowed folder into a parent repository
           "GIT_CEILING_DIRECTORIES": os.pathsep.join(os.path.dirname(r) for r in allowed_roots() if r != os.sep)}
    try:
        listed = subprocess.run([exe, "--no-pager", "-C", repo, "config", "--list", "-z"], capture_output=True,
                                timeout=TIMEOUT, check=False, env=env)
        if listed.returncode == 0:
            bad = unsafe_config_keys(listed.stdout.decode("utf-8", "replace"))
            if bad:
                return _fail("unsafe_repository_config", "This repository's config names a program git would run ("
                             + ", ".join(sorted(set(bad))[:5]) + "), so PAI will not run git there.")
        top = subprocess.run([exe, "--no-pager", "-C", repo, "rev-parse", "--show-toplevel"], capture_output=True,
                             timeout=TIMEOUT, check=False, env=env)
        if top.returncode == 0:
            toplevel = _real(top.stdout.decode("utf-8", "replace").strip())
            if not any(_within(toplevel, r) for r in allowed_roots()):
                return _fail("path_outside_allowed_roots", "That folder belongs to a repository outside the folders PAI "
                             "may use on this device, so PAI will not run git there.")
        done = subprocess.run([exe, *HARDEN, "-C", repo, *args], capture_output=True, timeout=TIMEOUT, check=False, env=env)
    except subprocess.TimeoutExpired:
        return _fail("timeout", f"git did not finish within {TIMEOUT} s.")
    if done.returncode != 0:
        text = done.stderr.decode("utf-8", "replace").strip()
        if "not a git repository" in text:
            return _fail("not_a_repository", "That folder is not a git repository.")
        if "dubious ownership" in text:
            return _fail("unsafe_repository", "git refuses this repository: it belongs to another user.")
        return _fail("git_failed", text.splitlines()[0][:300] if text else "git failed.")
    data = done.stdout
    truncated = len(data) > OUTPUT_MAX
    return {"ok": True, "text": data[:OUTPUT_MAX].decode("utf-8", "replace"), "truncated": truncated}


def _status(p: Dict[str, Any]) -> Dict[str, Any]:
    repo = check_repo(p.get("path"))
    out = _git(repo, "status", "--porcelain=v1", "-b", "--untracked-files=normal")
    if not out["ok"]:
        return out
    lines = out["text"].splitlines()
    branch = lines[0][3:] if lines and lines[0].startswith("## ") else ""
    changes = lines[1:] if branch else lines
    return {"ok": True, "path": repo, "branch": branch, "clean": not changes, "changed": len(changes),
            "text": "".join(c + "\n" for c in changes), "truncated": out["truncated"]}        # XY path, one per line


def _limit(value: Any, default: int, high: int) -> int:
    try:
        return max(1, min(int(value), high))
    except (TypeError, ValueError):
        return default


def _log(p: Dict[str, Any]) -> Dict[str, Any]:
    repo = check_repo(p.get("path"))
    args = ["log", f"--max-count={_limit(p.get('limit'), 20, 100)}", "--no-color", "--no-ext-diff", "--no-textconv",
            "--date=iso-strict", "--format=%h\t%an\t%ad\t%s"]
    for key, flag in (("author", "--author="), ("since", "--since="), ("grep", "--grep=")):
        if p.get(key):
            value = str(p[key])
            if len(value) > 100 or "\x00" in value:
                return _fail("bad_parameter", f"'{key}' is too long.")
            args.append(flag + value)
    if p.get("ref"):
        args.append(_ref(p["ref"]))
    if p.get("file"):
        args += ["--", _rel(p["file"])]
    out = _git(repo, *args)
    if not out["ok"]:
        return out
    # text: hash\tauthor\tdate\tsubject per line (kept for older planners); commits: the same lines as objects.
    commits = []
    for line in out["text"].splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append({"hash": parts[0], "author": parts[1], "date": parts[2], "subject": parts[3]})
    return {"ok": True, "path": repo, "count": len(out["text"].splitlines()), "text": out["text"],
            "truncated": out["truncated"], "commits": commits}


def _diff(p: Dict[str, Any]) -> Dict[str, Any]:
    repo = check_repo(p.get("path"))
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv"]
    if p.get("stat_only") in (True, "true"):
        args.append("--stat")
    if p.get("staged") in (True, "true"):
        args.append("--cached")
    if p.get("ref"):
        args.append(_ref(p["ref"]))
    if p.get("ref2"):
        args.append(_ref(p["ref2"], "ref2"))
    if p.get("file"):
        args += ["--", _rel(p["file"])]
    out = _git(repo, *args)
    return out if not out["ok"] else {"ok": True, "path": repo, "empty": not out["text"].strip(), "text": out["text"],
                                      "truncated": out["truncated"]}


def _show(p: Dict[str, Any]) -> Dict[str, Any]:
    repo = check_repo(p.get("path"))
    args = ["show", "--no-color", "--no-ext-diff", "--no-textconv", "--stat", "--format=%H%n%an <%ae>%n%ad%n%n%B",
            "--date=iso-strict", _ref(p.get("ref") or "HEAD")]
    if p.get("patch") in (True, "true"):
        args.remove("--stat")
        args.append("--patch")
    out = _git(repo, *args)
    return out if not out["ok"] else {"ok": True, "path": repo, "text": out["text"], "truncated": out["truncated"]}


def _branch(p: Dict[str, Any]) -> Dict[str, Any]:
    repo = check_repo(p.get("path"))
    args = ["branch", "--no-color", "-vv"]
    if p.get("all") in (True, "true"):
        args.append("--all")
    out = _git(repo, *args)
    if not out["ok"]:
        return out
    return {"ok": True, "path": repo, "count": len(out["text"].splitlines()), "text": out["text"],
            "truncated": out["truncated"], "branches": _branches(out["text"])}


def _branches(text: str) -> List[Dict[str, Any]]:
    """``git branch -vv`` lines as ``{name, current, commit}`` (commit left out for a symbolic ``a -> b`` line)."""
    out: List[Dict[str, Any]] = []
    for line in text.splitlines():
        if len(line) < 3:
            continue
        current, rest = line[0] == "*", line[2:]
        if rest.startswith("("):                       # (HEAD detached at abc1234) abc1234 message
            end = rest.find(")")
            name, tail = (rest[1:end], rest[end + 1:].split()) if end > 0 else (rest, [])
        else:
            words = rest.split()
            name, tail = (words[0], words[1:]) if words else ("", [])
        if not name:
            continue
        branch: Dict[str, Any] = {"name": name, "current": current}
        if tail and tail[0] != "->":
            branch["commit"] = tail[0]
        out.append(branch)
    return out


_OPS = {"git.status": _status, "git.log": _log, "git.diff": _diff, "git.show": _show, "git.branch": _branch}


class GitServerPlugin:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def describe(self) -> Dict[str, Any]:
        return {"name": "git_server", "capabilities": list(CAPABILITIES), "permissions": ["filesystem"]}

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        op = _OPS.get(capability)
        if op is None:
            return _fail("unknown_capability", f"Unknown capability: {capability}")
        params = parameters if isinstance(parameters, dict) else {}
        try:
            return await asyncio.to_thread(op, params)
        except _Refused as refused:
            return refused.result

    async def shutdown(self) -> None:
        return None


def create_plugin(config: Optional[Dict[str, Any]] = None) -> GitServerPlugin:
    return GitServerPlugin(config)
