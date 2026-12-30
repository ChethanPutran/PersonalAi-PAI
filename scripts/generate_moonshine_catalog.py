"""Write `src/pai/config/models/moonshine_catalog.json`: the Moonshine models and voices PAI offers, with a SHA-256 per file.

The server (`speech_to_text.provider: moonshine`) and the app (speech on the device) download only what this file lists
and refuse a file whose hash differs. Run it when the `moonshine-voice` version changes, then review the diff:

    uv run --with moonshine-voice==0.1.6 python scripts/generate_moonshine_catalog.py --cache /tmp/moonshine

It downloads every listed file once (about 2 GB) into ``--cache``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path
from typing import Any  # the library's manifests are plain JSON

import httpx
from moonshine_voice.download import _stt_catalog as stt_catalog
from moonshine_voice.download import _stt_dependency_manifest as stt_manifest
from moonshine_voice.download import list_tts_dependency_manifest

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src" / "pai" / "config" / "models" / "moonshine_catalog.json"
TTS_BASE = "https://download.moonshine.ai/tts/"
#: only the streaming architectures: they give live captions, and all of them are MIT licensed
SIZES = {2: "tiny", 4: "small", 5: "medium"}
TIMEOUT_SECONDS = 300.0
DOWNLOADS_AT_ONCE = 8

KOKORO = {
    "en-us": ("af_heart af_bella af_nicole af_aoede af_kore af_sarah af_nova af_sky af_alloy af_jessica af_river "
              "am_michael am_fenrir am_puck am_echo am_eric am_liam am_onyx am_adam am_santa"),
    "en-gb": "bf_emma bf_isabella bf_alice bf_lily bm_george bm_fable bm_lewis bm_daniel",
    "hi-in": "hf_alpha hf_beta hm_omega hm_psi",
    "es-mx": "ef_dora em_alex em_santa",
    "pt-br": "pf_dora pm_alex pm_santa",
}  # fmt: skip
PIPER = {
    "en-us": {
        "en_US-lessac-medium": "Lessac, female",
        "en_US-amy-medium": "Amy, female",
        "en_US-kristin-medium": "Kristin, female",
        "en_US-hfc_female-medium": "HFC, female",
        "en_US-ryan-medium": "Ryan, male",
        "en_US-ryan-high": "Ryan (high quality), male",
        "en_US-joe-medium": "Joe, male",
        "en_US-hfc_male-medium": "HFC, male",
    },
    "en-gb": {
        "en_GB-alba-medium": "Alba, female",
        "en_GB-jenny_dioco-medium": "Jenny, female",
        "en_GB-alan-medium": "Alan, male",
        "en_GB-northern_english_male-medium": "Northern English, male",
    },
    "hi-in": {"hi_IN-priyamvada-medium": "Priyamvada, female", "hi_IN-pratham-medium": "Pratham, male"},
}
LANGUAGE_NAMES = {
    "en-us": "US English",
    "en-gb": "British English",
    "hi-in": "Hindi",
    "es-mx": "Spanish",
    "pt-br": "Brazilian Portuguese",
}


def _files(manifest: dict[str, Any]) -> dict[str, str]:
    return {f["name"]: f["url"] for group in manifest["groups"] for f in group["files"]}


def _listening() -> tuple[list[dict[str, object]], dict[str, str]]:
    packs, urls = [], {}
    for language, info in stt_catalog().items():
        for model in info["models"]:
            size = SIZES.get(int(model["model_arch"]))
            if size is None:
                continue
            pack_id = f"{size}-streaming-{language}"
            names = {
                f"stt/{pack_id}/{name}": url
                for name, url in _files(stt_manifest(language, model["model_arch"])).items()
            }
            urls.update(names)
            packs.append(
                {
                    "id": pack_id,
                    "label": f"{info['english_name']}, {size}",
                    "language": language,
                    "arch": int(model["model_arch"]),
                    "files": sorted(names),
                }
            )
    return packs, urls


def _speaking() -> tuple[list[dict[str, object]], dict[str, str]]:
    packs, urls = [], {}
    offered = [
        (
            language,
            f"kokoro_{v}",
            f"{v[3:].capitalize()}, {'female' if v[1] == 'f' else 'male'}, {LANGUAGE_NAMES[language]} (Kokoro)",
        )
        for language, voices in KOKORO.items()
        for v in voices.split()
    ] + [
        (language, f"piper_{stem}", f"{label}, {LANGUAGE_NAMES[language]} (Piper)")
        for language, voices in PIPER.items()
        for stem, label in voices.items()
    ]
    for language, voice, label in offered:
        names = {
            f"tts/{name}": url for name, url in _files(list_tts_dependency_manifest(language, voice=voice)).items()
        }
        urls.update(names)
        packs.append({"id": voice, "label": label, "language": language, "files": sorted(names)})
    return packs, urls


def _fetch(client: httpx.Client, cache: Path, name: str, url: str) -> dict[str, object]:
    if not url.startswith("https://download.moonshine.ai/"):
        raise SystemExit(f"unexpected download host: {url}")
    path = cache / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        with client.stream("GET", url) as reply, part.open("wb") as out:
            reply.raise_for_status()
            for chunk in reply.iter_bytes(1 << 20):
                out.write(chunk)
        part.replace(path)
    with path.open("rb") as f:
        return {"url": url, "size": path.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}


def main() -> int:
    """Download, hash and write the catalogue."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    listening, stt_urls = _listening()
    speaking, tts_urls = _speaking()
    urls = {**stt_urls, **tts_urls}
    with httpx.Client(timeout=TIMEOUT_SECONDS) as client, ThreadPoolExecutor(DOWNLOADS_AT_ONCE) as pool:
        entries = dict(zip(urls, pool.map(lambda item: _fetch(client, args.cache, *item), urls.items()), strict=True))
    catalog = {
        "library_version": version("moonshine-voice"),
        "listening": listening,
        "speaking": speaking,
        "files": dict(sorted(entries.items())),
    }
    OUTPUT.write_text(json.dumps(catalog, indent=1) + "\n")
    total = sum(int(str(e["size"])) for e in entries.values())
    sys.stdout.write(f"{len(listening)} models, {len(speaking)} voices, {len(entries)} files, {total / 1e6:.0f} MB\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
