"""Wake words: what the app may offer, and requests for a word of the user's own.

The DETECTION runs on the user's device (openWakeWord models); nothing here listens to audio. The server only

* lists the words (openWakeWord's pretrained ones + any custom model an admin put in ``voice.wake_word.custom_dir``),
* serves a custom model file to a signed-in user's device, and
* keeps the requests of users who want a phrase of their own. openWakeWord can train a model for any phrase, but training is
  done by a person (an admin) outside PAI; when the trained ``<id>.onnx`` / ``<id>.tflite`` is dropped into ``custom_dir`` the
  admin marks the request done and the word appears in everyone's list.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import BaseModel

from pai.config.models.voice import WakeWordConfig

ENGINE = "openwakeword"
_ID = re.compile(r"^[a-z0-9][a-z0-9_]{1,40}$")
_PHRASE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9' ]{2,39}$")
_FORMATS = ("onnx", "tflite")


class WakeWord(BaseModel):
    id: str
    label: str
    phrase: str
    kind: Literal["builtin", "custom"]
    formats: List[str] = []            # custom only: the model files the server can send


# openWakeWord's pretrained models (names as in its `openwakeword.MODELS`); the app downloads these from the library's release.
BUILTIN: List[WakeWord] = [
    WakeWord(id="alexa", label="Alexa", phrase="alexa", kind="builtin"),
    WakeWord(id="hey_mycroft", label="Hey Mycroft", phrase="hey mycroft", kind="builtin"),
    WakeWord(id="hey_jarvis", label="Hey Jarvis", phrase="hey jarvis", kind="builtin"),
    WakeWord(id="hey_rhasspy", label="Hey Rhasspy", phrase="hey rhasspy", kind="builtin"),
    WakeWord(id="timer", label="Timer", phrase="timer", kind="builtin"),
    WakeWord(id="weather", label="Weather", phrase="weather", kind="builtin"),
]


def custom_words(cfg: WakeWordConfig) -> List[WakeWord]:
    root = Path(cfg.custom_dir)
    found: dict[str, list[str]] = {}
    try:
        for f in root.iterdir():
            ext = f.suffix.lstrip(".").lower()
            if f.is_file() and ext in _FORMATS and _ID.match(f.stem) and not f.is_symlink():
                found.setdefault(f.stem, []).append(ext)
    except OSError:
        return []
    builtin = {b.id for b in BUILTIN}
    return [WakeWord(id=i, label=i.replace("_", " ").title(), phrase=i.replace("_", " "), kind="custom", formats=sorted(fmts))
            for i, fmts in sorted(found.items()) if i not in builtin]


def all_words(cfg: WakeWordConfig) -> List[WakeWord]:
    return [*BUILTIN, *custom_words(cfg)]


def model_path(cfg: WakeWordConfig, word_id: str, fmt: str) -> Optional[Path]:
    """The file of a CUSTOM word, or None. The id and format are matched against fixed patterns first, so a path never comes from the caller."""
    if not _ID.match(word_id or "") or fmt not in _FORMATS:
        return None
    root = Path(cfg.custom_dir).resolve()
    p = (root / f"{word_id}.{fmt}").resolve()
    return p if p.parent == root and p.is_file() and not (root / f"{word_id}.{fmt}").is_symlink() else None


class WakeRequest(BaseModel):
    id: str
    user_id: str
    phrase: str
    status: Literal["open", "done", "rejected"] = "open"
    created_at: float
    note: str = ""
    word_id: Optional[str] = None


class WakeRequestError(ValueError):
    pass


class WakeRequestStore:
    """Small JSON file of requests (a handful per user; not a table). Writes are serialized and atomic."""

    def __init__(self, cfg: WakeWordConfig) -> None:
        self._cfg = cfg
        self._lock = asyncio.Lock()

    def _read(self) -> List[WakeRequest]:
        try:
            raw = json.loads(Path(self._cfg.requests_file).read_text())
            return [WakeRequest.model_validate(r) for r in raw]
        except (OSError, ValueError):
            return []

    def _write(self, items: List[WakeRequest]) -> None:
        path = Path(self._cfg.requests_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps([r.model_dump() for r in items]))
        os.replace(tmp, path)

    async def submit(self, user_id: str, phrase: str) -> WakeRequest:
        phrase = " ".join((phrase or "").split())
        if not _PHRASE.match(phrase):
            raise WakeRequestError("Use 3 to 40 letters, numbers, spaces or apostrophes, e.g. \"Hey Nova\".")
        async with self._lock:
            items = self._read()
            mine = [r for r in items if r.user_id == user_id and r.status == "open"]
            if len(mine) >= self._cfg.max_open_requests_per_user:
                raise WakeRequestError("You already have the most open requests allowed; wait for one to be handled.")
            if any(r.phrase.lower() == phrase.lower() for r in mine):
                raise WakeRequestError("You already asked for that phrase.")
            req = WakeRequest(id=uuid.uuid4().hex[:12], user_id=user_id, phrase=phrase, created_at=time.time())
            self._write([*items, req])
            return req

    async def for_user(self, user_id: str) -> List[WakeRequest]:
        async with self._lock:
            return [r for r in self._read() if r.user_id == user_id]

    async def all(self) -> List[WakeRequest]:
        async with self._lock:
            return self._read()

    async def resolve(self, request_id: str, status: Literal["done", "rejected"], note: str = "",
                      word_id: Optional[str] = None) -> WakeRequest:
        async with self._lock:
            items = self._read()
            for r in items:
                if r.id == request_id:
                    r.status, r.note, r.word_id = status, (note or "")[:300], word_id
                    self._write(items)
                    return r
        raise WakeRequestError("request not found")
