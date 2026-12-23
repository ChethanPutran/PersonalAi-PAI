"""Crash reports: write what broke to the state dir, upload it once the agent is back online.

When the agent dies from an unexpected error, `record` saves a redacted traceback (a few small files, newest kept) under
``<state_dir>/crash``. After the next successful start, `upload_pending` sends each one to the backend
(``POST /devices/{id}/crash-report``, the owner reads them in the app or admin panel) and deletes it once accepted.
A report holds the error, the version and the platform, no files and no settings. The redaction here is repeated by the
server; this copy exists so that nothing readable is left on disk either.
"""

from __future__ import annotations

import json
import logging
import platform
import re
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

KEEP = 5  # unsent reports kept (a crash loop must not fill the disk)
MAX_TRACEBACK_CHARS = 24_000

# These read text a crash produced, of any length. A repetition that can start anywhere has an upper limit, or the time
# grows with the square of the length.
_HOME = re.compile(r"(?:/home/[^/\s\"']+|/Users/[^/\s\"']+|[A-Za-z]:\\Users\\[^\\\s\"']+|/root)")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,1000}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_ENROLL = re.compile(r"pai_enr_[A-Za-z0-9_-]+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
# A variable or key NAME that ends in a secret word (PAI_PASSWORD, OPENAI_API_KEY, db_secret), as ``NAME=value``,
# ``NAME: value`` or the quoted forms of a printed dict (``'password': 'x'``, ``"token": "x"``).
_ASSIGN = re.compile(
    r"(?i)((?:password|passwd|secret|token|api[_-]?key|authorization|credential|private[_-]?key)[A-Za-z0-9_]{0,200})"
    r"([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,300}://)[^/\s:@]+:[^/\s@]+@")
# Well-known key shapes, whatever surrounds them: AWS access keys, GitHub, Slack, Google and sk- style API keys.
_KEY_SHAPES = re.compile(
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAIza[A-Za-z0-9_-]{30,}\b|\bsk-[A-Za-z0-9_-]{16,}"
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,300}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(text: str) -> str:
    text = _HOME.sub("~", text or "")
    text = _JWT.sub("[token]", text)
    text = _ENROLL.sub("[token]", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} [token]", text)
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}[redacted]@", text)
    text = _KEY_SHAPES.sub("[token]", text)
    text = _ASSIGN.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    return _EMAIL.sub("[email]", text)


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("pai-device")
    except Exception:  # noqa: BLE001 - metadata lookup failure reads as an unknown version
        return "unknown"


def _dir(state_dir: Path) -> Path:
    return Path(state_dir) / "crash"


def _free_path(folder: Path) -> Path:
    """A report file name that is not taken: `<ms since the epoch, 15 digits><sequence, 3 digits>.json`.

    The millisecond stamp alone let two crashes in the same millisecond overwrite each other (one report lost, ISS-0403).
    The sequence keeps names sorted oldest first, also against files saved before it existed (`<15 digits>.json` sorts
    before `<15 digits><3 digits>.json`).
    """
    stamp = f"{int(time.time() * 1000):015d}"
    sequence = 0
    path = folder / f"{stamp}{sequence:03d}.json"
    while path.exists():
        sequence += 1
        path = folder / f"{stamp}{sequence:03d}.json"
    return path


def record(state_dir: Path, exc: BaseException, *, kind: str = "crash") -> Path | None:
    """Save a redacted report of `exc`. Never raises: a crash handler that crashes helps nobody."""
    try:
        tb = redact("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        if len(tb) > MAX_TRACEBACK_CHARS:
            tb = "[... cut ...]\n" + tb[-MAX_TRACEBACK_CHARS:]
        report = {
            "kind": kind,
            "summary": redact(f"{type(exc).__name__}: {exc}")[:300],
            "version": _version(),
            "python": platform.python_version(),
            "platform": f"{sys.platform} {platform.machine()}",
            "occurred_at": datetime.now(UTC).isoformat(),
            "traceback": tb,
        }
        folder = _dir(state_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = _free_path(folder)
        path.write_text(json.dumps(report))
        path.chmod(0o600)
        for old in sorted(folder.glob("*.json"))[:-KEEP]:
            old.unlink(missing_ok=True)
        return path
    except Exception:
        logger.debug("could not save a crash report", exc_info=True)
        return None


def pending(state_dir: Path) -> list[Path]:
    folder = _dir(state_dir)
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


async def upload_pending(api: Any, device_id: str, state_dir: Path) -> int:
    """Send every saved report; one that the server accepts is deleted, one that fails stays for next time."""
    sent = 0
    for path in pending(state_dir):
        try:
            report: dict[str, Any] = json.loads(path.read_text())
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        try:
            await api.request_json("POST", f"/devices/{device_id}/crash-report", json=report)
        except Exception as exc:  # noqa: BLE001 - boundary: an upload failure is logged and retried at the next start
            logger.debug("crash report not uploaded yet: %s", exc)
            break  # offline or refused: try again at the next start
        path.unlink(missing_ok=True)
        sent += 1
    if sent:
        logger.info("Uploaded %d crash report(s) from an earlier run", sent)
    return sent
