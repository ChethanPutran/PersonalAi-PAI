"""Locate (and, if allowed, download) the model files of the free local engines.

Downloads are restricted to fixed, well-known HTTPS locations and written atomically, so a
failed or interrupted download never leaves a half-written model that later "loads".
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import zipfile
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from loguru import logger

from pai.config.models.moonshine_catalog import ListeningModel, moonshine_catalog
from pai.voice.providers.errors import VoiceConfigurationError, VoiceModelPending

_NAME = re.compile(r"^[A-Za-z0-9._-]{3,80}$")  # a model *name*, never a path
VOSK_URL = "https://alphacephei.com/vosk/models/{name}.zip"
PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang}/{locale}/{speaker}/{quality}/{name}{ext}"
_ALLOWED_HOSTS = {"alphacephei.com", "huggingface.co", "download.moonshine.ai"}
MOONSHINE_FOLDER = "moonshine"  # below the models directory; files keep their catalogue names in it


_jobs: dict[str, Future[Any]] = {}
_jobs_lock = threading.Lock()


def _background(key: str, models_dir: str, fn: Callable[[], object], what: str) -> Future[Any]:
    """Run a model download on a daemon thread (one per ``key``), so server start-up never waits for it.
    Returns the running job's Future; a second request for the same model joins the first."""
    with _jobs_lock:
        job = _jobs.get(key)
        if job is not None and not job.done():
            return job
        if not any(not j.done() for j in _jobs.values()):
            _remove_stale_parts(models_dir)  # leftovers of downloads a restart killed (none is running now)
        job = _jobs[key] = Future()

    def run() -> None:
        try:
            logger.info("Downloading {} in the background (one time); voice turns on when it is ready", what)
            fn()
            logger.info("Downloaded {}", what)
            job.set_result(True)
        except BaseException as exc:  # noqa: BLE001 - reported through the future, never raised here
            logger.warning("Download of {} failed: {}", what, exc)
            job.set_exception(exc)

    threading.Thread(target=run, name=f"model-download-{key}", daemon=True).start()
    return job


def _remove_stale_parts(models_dir: str) -> None:
    for p in Path(models_dir).rglob("*.part"):
        try:
            p.unlink()
        except OSError:
            pass


def _check_name(name: str) -> str:
    if not _NAME.match(name) or ".." in name:
        raise VoiceConfigurationError(f"invalid model name: {name!r}")
    return name


def _download(url: str, dest: Path, *, sha256: str | None = None) -> None:
    if urlparse(url).hostname not in _ALLOWED_HOSTS or not url.startswith("https://"):
        raise VoiceConfigurationError(f"refusing to download from {url}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out, httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as r:
            r.raise_for_status()
            for chunk in r.iter_bytes(1 << 16):
                out.write(chunk)
                digest.update(chunk)
        if sha256 is not None and digest.hexdigest() != sha256:
            raise VoiceConfigurationError(f"{dest.name} did not match its checksum and was not used")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def ensure_vosk_model(models_dir: str, name: str, *, download: bool) -> Path:
    name = _check_name(name)
    target = Path(models_dir) / name
    if (target / "am").exists() or (target / "conf").exists():
        return target
    if not download:
        raise VoiceConfigurationError(
            f"Vosk model '{name}' not found in {models_dir}. Download it from "
            f"{VOSK_URL.format(name=name)} and unzip it there, or set voice.auto_download_models: true."
        )
    job = _background(f"vosk:{name}", models_dir, lambda: _fetch_vosk(models_dir, name), f"Vosk model {name}")
    raise VoiceModelPending(
        f"Vosk model '{name}' is downloading in the background; voice will start when it is ready", job
    )


def _fetch_vosk(models_dir: str, name: str) -> None:
    target = Path(models_dir) / name
    zip_path = Path(models_dir) / f"{name}.zip"
    _download(VOSK_URL.format(name=name), zip_path)
    try:
        root = Path(models_dir).resolve()
        with zipfile.ZipFile(zip_path) as z:
            for member in z.namelist():  # zip-slip guard
                if not (root / member).resolve().is_relative_to(root):
                    raise VoiceConfigurationError("model archive has unsafe paths")
            z.extractall(root)
    finally:
        zip_path.unlink(missing_ok=True)
    if not target.exists():
        raise VoiceConfigurationError(f"archive did not contain the expected folder '{name}'")


def ensure_moonshine_model(models_dir: str, name: str, *, download: bool) -> tuple[Path, int]:
    """The folder of a Moonshine model and its architecture number.

    Raises:
        VoiceModelPending: the model is downloading in the background.
        VoiceConfigurationError: not a model from the catalogue, or missing while downloads are off.
    """
    model = moonshine_catalog().listening_model(name)
    if model is None:
        known = ", ".join(m.id for m in moonshine_catalog().listening)
        raise VoiceConfigurationError(f"unknown Moonshine model '{name}' (known: {known})")
    root = Path(models_dir) / MOONSHINE_FOLDER
    if not _missing_moonshine_files(root, model):
        return (root / model.files[0]).parent, model.arch
    if not download:
        raise VoiceConfigurationError(
            f"Moonshine model '{name}' is not in {root} and voice.local_models.auto_download is off."
        )
    job = _background(f"moonshine:{name}", models_dir, lambda: _fetch_moonshine(root, model), f"Moonshine model {name}")
    raise VoiceModelPending(
        f"Moonshine model '{name}' is downloading in the background; voice will start when it is ready", job
    )


def _missing_moonshine_files(root: Path, model: ListeningModel) -> list[str]:
    """Files still to fetch. The hash was checked when a file arrived, so its size is enough to know it is whole."""
    files = moonshine_catalog().files
    return [n for n in model.files if not (root / n).is_file() or (root / n).stat().st_size != files[n].size]


def _fetch_moonshine(root: Path, model: ListeningModel) -> None:
    files = moonshine_catalog().files
    for name in _missing_moonshine_files(root, model):
        _download(files[name].url, root / name, sha256=files[name].sha256)


def ensure_piper_voice(models_dir: str, name: str, *, download: bool) -> Path:
    """Returns the .onnx path (its .onnx.json config sits next to it)."""
    name = _check_name(name)
    onnx = Path(models_dir) / f"{name}.onnx"
    if onnx.exists() and Path(f"{onnx}.json").exists():
        return onnx
    m = re.match(r"^([a-z]{2})_([A-Z]{2})-(.+)-(x_low|low|medium|high)$", name)
    if not m or not download:
        raise VoiceConfigurationError(
            f"Piper voice '{name}' not found in {models_dir}"
            + ("" if m else " (expected a name like en_US-lessac-medium)")
            + ". Get it from https://huggingface.co/rhasspy/piper-voices or set voice.auto_download_models: true."
        )
    lang, country, speaker, quality = m.groups()
    from pai.config.models.voice_catalog import COMMUNITY_PIPER

    community = COMMUNITY_PIPER.get(name)

    def fetch() -> None:
        for ext in (".onnx.json", ".onnx"):  # the .onnx last: its presence marks a finished download
            if community:
                _download(community[1].format(ext=ext), Path(models_dir) / f"{name}{ext}")
                continue
            _download(
                PIPER_URL.format(
                    lang=lang, locale=f"{lang}_{country}", speaker=speaker, quality=quality, name=name, ext=ext
                ),
                Path(models_dir) / f"{name}{ext}",
            )

    job = _background(f"piper:{name}", models_dir, fetch, f"Piper voice {name}")
    raise VoiceModelPending(
        f"Piper voice '{name}' is downloading in the background; voice will start when it is ready", job
    )
