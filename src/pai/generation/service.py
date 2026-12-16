"""Image, speech and video generation through an OpenAI-compatible API or Gemini. The admin picks provider, model and price per kind.

A generated file is untrusted bytes: its type is read from the bytes, its size is capped, and it is only ever stored,
never executed or parsed beyond its header. Nothing here puts the API key in a message, a log or a trace.
"""

from __future__ import annotations

import asyncio
import base64
import io
import re
import time
import wave
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger

from pai.common.enums.llm import LLMProviderName
from pai.common.provider import ProviderError, ProviderHealth
from pai.config.models.generation import GenerationConfig
from pai.observability.outbound import host_of
from pai.observability.tracer import get_tracer

DEFAULT_BASE = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_HOST = "generativelanguage.googleapis.com"
DEFAULTS = {
    ("image", "openai"): "gpt-image-1",
    ("image", "gemini"): "imagen-4.0-generate-001",
    ("audio", "openai"): "gpt-4o-mini-tts",
    ("audio", "gemini"): "gemini-2.5-flash-preview-tts",
    ("video", "openai"): "sora-2",
    ("video", "gemini"): "veo-3.0-generate-001",
}
DEFAULT_VOICE = {"openai": "alloy", "gemini": "Kore"}
_RATIOS = {"1:1": 1.0, "3:4": 0.75, "4:3": 4 / 3, "9:16": 9 / 16, "16:9": 16 / 9}
_AUDIO_MIME = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/ogg", "flac": "audio/flac", "aac": "audio/aac"}
_AUDIO_EXT = {"opus": "ogg"}
_HTTP_BAD_REQUEST = 400
_HTTP_TOO_MANY_REQUESTS = 429
_MIN_IMAGE_SIDE_PX = 64
_MAX_IMAGE_SIDE_PX = 4096
_MAX_VOICE_NAME_CHARS = 40


class GenerationError(ProviderError):
    """The request could not be made. The message is safe to show the user."""


@dataclass
class Media:
    data: bytes
    ext: str
    mime: str
    kind: str  # image | audio | video
    model: str
    detail: dict[str, Any]


def sniff_image(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def sniff_video(data: bytes) -> tuple[str, str] | None:
    if data[4:8] == b"ftyp":
        return "mp4", "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm", "video/webm"
    return None


def build_key(cfg: GenerationConfig, secrets: Any, llm_keys: Mapping[str, str | None] | None = None) -> str | None:
    """OpenAI-compatible key. An openai LLM provider's key (`llm_keys["openai"]`) is reused ONLY for the same company's
    default endpoint (never sent to another host)."""
    key: str | None = getattr(secrets, "generation_api_key", None) if secrets is not None else None
    if key:
        return key
    if cfg.base_url.rstrip("/") == DEFAULT_BASE:
        return (llm_keys or {}).get(LLMProviderName.OPENAI) or None
    return None


def build_gemini_key(
    cfg: GenerationConfig, secrets: Any, llm_keys: Mapping[str, str | None] | None = None
) -> str | None:
    key: str | None = getattr(secrets, "generation_gemini_api_key", None) if secrets is not None else None
    if key:
        return key
    if cfg.gemini_base_url.rstrip("/") == DEFAULT_GEMINI_BASE:
        return (llm_keys or {}).get(LLMProviderName.GEMINI) or None
    return None


class GenerationService:
    def __init__(
        self,
        cfg: GenerationConfig,
        secrets: Any = None,
        *,
        llm_keys: Mapping[str, str | None] | None = None,
        cost_tracker: Any = None,
        usage_guard: Any = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.cfg, self.secrets, self.llm_keys = cfg, secrets, dict(llm_keys or {})
        self.cost_tracker, self.usage_guard, self._client = cost_tracker, usage_guard, client
        self._keys(cfg)

    def _keys(self, cfg: GenerationConfig) -> None:
        self.api_key = build_key(cfg, self.secrets, self.llm_keys)
        self.gemini_key = build_gemini_key(cfg, self.secrets, self.llm_keys)

    def reconfigure(self, cfg: GenerationConfig) -> str:
        self.cfg = cfg
        self._keys(cfg)
        return (
            f"generation: image={cfg.image.provider.value} audio={cfg.audio.provider.value} "
            f"video={cfg.video.provider.value}"
        )

    # ---- plumbing ---------------------------------------------------------------------------------------------------

    def health(self) -> list[ProviderHealth]:
        """One row per kind (image, audio, video): provider, switched on, key present. Never calls the service."""
        rows = []
        for kind in ("image", "audio", "video"):
            c = getattr(self.cfg, kind)
            prov = c.provider.value if hasattr(c.provider, "value") else str(c.provider)
            label = f"{kind} generation"
            if not c.enabled:
                rows.append(ProviderHealth(prov, label, False, True, "switched off by the administrator"))
                continue
            env = "GENERATION__GEMINI_API_KEY" if prov == "gemini" else "GENERATION__API_KEY"
            has = bool(self.gemini_key if prov == "gemini" else self.api_key)
            rows.append(
                ProviderHealth(prov, label, has, True, "API key set" if has else f"no API key: set {env} in .env")
            )
        return rows

    def _enabled(self, kind: str) -> tuple[str, str]:
        """(provider, model) for this kind, after checking it is on and has a key."""
        c = getattr(self.cfg, kind)
        if not c.enabled:
            raise GenerationError(f"Generating {kind} is switched off by the administrator.")
        prov = c.provider.value if hasattr(c.provider, "value") else str(c.provider)
        key = self.gemini_key if prov == "gemini" else self.api_key
        if not key:
            env = "GENERATION__GEMINI_API_KEY" if prov == "gemini" else "GENERATION__API_KEY"
            raise GenerationError(f"Generating {kind} with {prov} has no API key. Set {env} in .env.")
        return prov, c.model or DEFAULTS[(kind, prov)]

    def _prompt(self, text: Any) -> str:
        p = str(text or "").strip()
        if not p:
            raise GenerationError("A description of what to make is needed.")
        return p[: self.cfg.max_prompt_chars]

    async def _before(self, user_id: str) -> None:
        if self.usage_guard is not None and user_id:
            try:
                await self.usage_guard.check(user_id)
            except Exception as exc:  # noqa: BLE001 - UsageLimitExceeded: its message already says why
                raise GenerationError(str(exc)) from None

    def _record(self, user_id: str, kind: str, model: str, units: float, unit: str, cost: float | None) -> None:
        if self.cost_tracker is None:
            return
        try:
            self.cost_tracker.record_metered(
                provider="generation", model=model, route=f"generate_{kind}", units=units, unit=unit, cost_usd=cost
            )
        except Exception:  # noqa: BLE001 - accounting must never lose the file the user paid for
            logger.debug("generation: could not record metered cost for {}", model, exc_info=True)

    async def _request(self, method: str, path: str, *, prov: str = "openai", **kw: Any) -> httpx.Response:
        if prov == "gemini":
            base, headers = self.cfg.gemini_base_url, {"x-goog-api-key": self.gemini_key or ""}
        else:
            base, headers = self.cfg.base_url, {"Authorization": f"Bearer {self.api_key}"}
        url = base.rstrip("/") + path
        headers.update(kw.pop("headers", {}))
        timeout = kw.pop("timeout", self.cfg.timeout_seconds)
        try:
            async with get_tracer().span(
                "generation.request", provider=prov, method=method, host=host_of(url), path=path
            ) as span:
                if self._client is not None:
                    resp = await self._client.request(method, url, headers=headers, timeout=timeout, **kw)
                else:
                    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as c:
                        resp = await c.request(method, url, headers=headers, **kw)
                span.set_attribute("status_code", resp.status_code)
                if resp.status_code >= _HTTP_BAD_REQUEST:
                    span.set_error(f"HTTP {resp.status_code}")
        except httpx.TimeoutException:
            raise GenerationError("The generation service took too long to answer.") from None
        except httpx.HTTPError as exc:
            raise GenerationError(f"The generation service could not be reached ({type(exc).__name__}).") from None
        if resp.status_code >= _HTTP_BAD_REQUEST:
            raise GenerationError(_why(resp))
        return resp

    def _cap(self, data: bytes, what: str) -> bytes:
        if len(data) > self.cfg.max_output_mb * 1024 * 1024:
            raise GenerationError(
                f"The {what} came out larger than {self.cfg.max_output_mb} MB, which is the most that can be kept."
            )
        if not data:
            raise GenerationError(f"The service returned an empty {what}.")
        return data

    # ---- image ------------------------------------------------------------------------------------------------------

    async def image(self, user_id: str, prompt: Any, size: str | None = None) -> Media:
        prov, model = self._enabled("image")
        await self._before(user_id)
        c, p = self.cfg.image, self._prompt(prompt)
        sz = _size(size or c.size)
        if prov == "gemini":
            raw, revised = await self._gemini_image(model, p, sz)
        else:
            body: dict[str, Any] = {"model": model, "prompt": p, "n": 1, "size": sz}
            if model.startswith("dall-e"):
                body["response_format"] = "b64_json"  # gpt-image-* always answers with base64 and rejects this field
            d = (await self._request("POST", "/images/generations", json=body)).json()
            item = (d.get("data") or [{}])[0]
            try:
                raw = (
                    base64.b64decode(item["b64_json"], validate=False)
                    if item.get("b64_json")
                    else await self._download(item.get("url"))
                )
            except (KeyError, ValueError):
                raise GenerationError("The service returned an image that could not be read.") from None
            revised = str(item.get("revised_prompt") or "")[:300]
        raw = self._cap(raw, "image")
        kind = sniff_image(raw)
        if kind is None:
            raise GenerationError("The service did not return a PNG, JPEG or WebP image.")
        self._record(user_id, "image", model, 1, "images", c.cost_per_image_usd)
        return Media(raw, kind[0], kind[1], "image", model, {"size": sz, "provider": prov, "revised_prompt": revised})

    async def _gemini_image(self, model: str, prompt: str, size: str) -> tuple[bytes, str]:
        ratio = _ratio(size)
        try:
            if model.startswith("imagen"):
                d = (
                    await self._request(
                        "POST",
                        f"/models/{_model(model)}:predict",
                        prov="gemini",
                        json={
                            "instances": [{"prompt": prompt}],
                            "parameters": {"sampleCount": 1, "aspectRatio": ratio},
                        },
                    )
                ).json()
                return base64.b64decode(d["predictions"][0]["bytesBase64Encoded"]), ""
            d = (
                await self._request(
                    "POST",
                    f"/models/{_model(model)}:generateContent",
                    prov="gemini",
                    json={
                        "contents": [{"parts": [{"text": f"{prompt}\n\nAspect ratio {ratio}."}]}],
                        "generationConfig": {"responseModalities": ["IMAGE"]},
                    },
                )
            ).json()
            return _inline(d, "image/"), ""
        except GenerationError:
            raise
        except (KeyError, IndexError, TypeError, ValueError):
            raise GenerationError(
                "Gemini returned no image. The description may have been declined; try rewording it."
            ) from None

    async def _download(self, url: Any) -> bytes:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("no image")
        # a result link on the provider's CDN: https only, no redirects, size capped while reading
        limit = self.cfg.max_output_mb * 1024 * 1024
        try:
            if self._client is not None:
                r = await self._client.get(url, timeout=self.cfg.timeout_seconds)
                return r.content[: limit + 1]
            async with httpx.AsyncClient(timeout=self.cfg.timeout_seconds, follow_redirects=False) as c:
                async with c.stream("GET", url) as r:
                    r.raise_for_status()
                    buf = b""
                    async for part in r.aiter_bytes():
                        buf += part
                        if len(buf) > limit:
                            break
                    return buf
        except httpx.HTTPError:
            raise GenerationError("The generated image could not be downloaded.") from None

    # ---- speech audio -----------------------------------------------------------------------------------------------

    async def audio(self, user_id: str, text: Any, voice: str | None = None, instructions: str | None = None) -> Media:
        prov, model = self._enabled("audio")
        await self._before(user_id)
        c = self.cfg.audio
        t = str(text or "").strip()
        if not t:
            raise GenerationError("The text to speak is needed.")
        if len(t) > c.max_chars:
            raise GenerationError(
                f"The text is {len(t)} characters; at most {c.max_chars} can be spoken at once. Split it into parts."
            )
        v = _word(voice or c.voice or DEFAULT_VOICE[prov], keep_case=prov == "gemini")
        if prov == "gemini":
            data, ext, mime = await self._gemini_speech(model, t, v, instructions)
        else:
            body: dict[str, Any] = {"model": model, "input": t, "voice": v, "response_format": c.format}
            if instructions and model.startswith("gpt-4o"):
                body["instructions"] = str(instructions)[:500]
            r = await self._request("POST", "/audio/speech", json=body)
            if "json" in r.headers.get("content-type", "") or "html" in r.headers.get("content-type", ""):
                raise GenerationError("The service did not return audio.")
            data, ext, mime = r.content, _AUDIO_EXT.get(c.format, c.format), _AUDIO_MIME[c.format]
        data = self._cap(data, "audio")
        self._record(
            user_id,
            "audio",
            model,
            len(t),
            "chars",
            None if c.cost_per_1k_chars_usd is None else len(t) / 1000 * c.cost_per_1k_chars_usd,
        )
        return Media(data, ext, mime, "audio", model, {"voice": v, "chars": len(t), "provider": prov})

    async def _gemini_speech(self, model: str, text: str, voice: str, style: str | None) -> tuple[bytes, str, str]:
        spoken = f"Say {str(style).strip()[:200]}: {text}" if style else text
        d = (
            await self._request(
                "POST",
                f"/models/{_model(model)}:generateContent",
                prov="gemini",
                json={
                    "contents": [{"parts": [{"text": spoken}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
                    },
                },
            )
        ).json()
        try:
            pcm, mime = _inline_with_mime(d, "audio/")
        except (KeyError, IndexError, TypeError, ValueError):
            raise GenerationError(
                "Gemini returned no audio. The text may have been declined; try rewording it."
            ) from None
        rate = 24000
        if "rate=" in mime:
            try:
                rate = max(8000, min(int(mime.split("rate=")[1].split(";")[0]), 48000))
            except ValueError:
                pass
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:  # Gemini returns raw 16-bit mono PCM: wrap it so any player can open it
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)
        return buf.getvalue(), "wav", "audio/wav"

    # ---- video (a job: start, wait, download) -----------------------------------------------------------------------

    async def video(
        self, user_id: str, prompt: Any, seconds: Any = None, size: str | None = None, *, poll_every: float = 5.0
    ) -> Media:
        prov, model = self._enabled("video")
        await self._before(user_id)
        c, p = self.cfg.video, self._prompt(prompt)
        secs = max(1, min(int(seconds or c.seconds), c.max_seconds))
        sz = _size(size or c.size)
        if prov == "gemini":
            data, secs = await self._gemini_video(model, p, sz, secs, poll_every)
        else:
            data = await self._openai_video(model, p, sz, secs, poll_every)
        data = self._cap(data, "video")
        kind = sniff_video(data)
        if kind is None:
            raise GenerationError("The service did not return an MP4 or WebM video.")
        self._record(
            user_id,
            "video",
            model,
            secs,
            "seconds",
            None if c.cost_per_second_usd is None else secs * c.cost_per_second_usd,
        )
        return Media(data, kind[0], kind[1], "video", model, {"seconds": secs, "size": sz, "provider": prov})

    def _deadline(self) -> float:
        return time.monotonic() + self.cfg.video.poll_timeout_seconds

    def _too_slow(self, ref: str) -> GenerationError:
        return GenerationError(
            f"The video was not ready after {int(self.cfg.video.poll_timeout_seconds)} s. It may still finish on the "
            f"provider's side (job {ref}); try a shorter clip."
        )

    async def _openai_video(self, model: str, prompt: str, size: str, secs: int, poll_every: float) -> bytes:
        job = (
            await self._request(
                "POST", "/videos", json={"model": model, "prompt": prompt, "seconds": str(secs), "size": size}
            )
        ).json()
        vid = str(job.get("id") or "")
        if not vid or not vid.replace("_", "").replace("-", "").isalnum():
            raise GenerationError("The service did not start a video job.")
        deadline, status = self._deadline(), str(job.get("status") or "queued")
        while status not in ("completed", "failed", "cancelled", "canceled"):
            if time.monotonic() > deadline:
                raise self._too_slow(vid)
            await asyncio.sleep(poll_every)
            job = (await self._request("GET", f"/videos/{vid}")).json()
            status = str(job.get("status") or "")
        if status != "completed":
            msg = (job.get("error") or {}).get("message") if isinstance(job.get("error"), dict) else ""
            raise GenerationError(f"The video could not be made: {str(msg or status)[:200]}")
        return (
            await self._request("GET", f"/videos/{vid}/content", timeout=max(self.cfg.timeout_seconds, 300))
        ).content

    async def _gemini_video(
        self, model: str, prompt: str, size: str, secs: int, poll_every: float
    ) -> tuple[bytes, int]:
        params: dict[str, Any] = {"aspectRatio": "9:16" if _ratio(size) in ("9:16", "3:4") else "16:9"}
        if model.startswith("veo-3"):
            secs = 8  # Veo 3 renders fixed 8 second clips
        else:
            params["durationSeconds"] = max(5, min(secs, 8))
            secs = params["durationSeconds"]
        job = (
            await self._request(
                "POST",
                f"/models/{_model(model)}:predictLongRunning",
                prov="gemini",
                json={"instances": [{"prompt": prompt}], "parameters": params},
            )
        ).json()
        name = str(job.get("name") or "")
        if not re.fullmatch(r"[\w.\-/]{3,200}", name) or "operations/" not in name or ".." in name:
            raise GenerationError("The service did not start a video job.")
        deadline = self._deadline()
        while not job.get("done"):
            if time.monotonic() > deadline:
                raise self._too_slow(name.rsplit("/", 1)[-1])
            await asyncio.sleep(poll_every)
            job = (await self._request("GET", f"/{name}", prov="gemini")).json()
        if job.get("error"):
            raise GenerationError(
                f"The video could not be made: {str((job['error'] or {}).get('message') or 'failed')[:200]}"
            )
        try:
            resp = job["response"]["generateVideoResponse"]
            uri = resp["generatedSamples"][0]["video"]["uri"]
        except (KeyError, IndexError, TypeError):
            reasons = (job.get("response", {}).get("generateVideoResponse", {}) or {}).get(
                "raiMediaFilteredReasons"
            ) or []
            raise GenerationError(
                "Gemini made no video"
                + (f": {str(reasons[0])[:200]}" if reasons else ". The description may have been declined.")
            ) from None
        return await self._gemini_download(uri), secs

    async def _get_raw(self, url: str, headers: dict[str, str]) -> httpx.Response:
        if self._client is not None:
            return await self._client.get(url, headers=headers, timeout=300)
        async with httpx.AsyncClient(timeout=300, follow_redirects=False) as c:
            return await c.get(url, headers=headers)

    async def _gemini_download(self, uri: str) -> bytes:
        from urllib.parse import urlparse

        u = urlparse(uri)
        base = urlparse(self.cfg.gemini_base_url)
        if u.scheme != "https" or u.hostname != base.hostname or u.username or u.password:
            raise GenerationError(
                "The video link was not on the Gemini service, so it was not downloaded."
            )  # the key goes only there
        try:
            r = await self._get_raw(uri, {"x-goog-api-key": self.gemini_key or ""})
            for _ in range(3):  # a redirect leaves Gemini: follow it WITHOUT the key, https only
                loc = r.headers.get("location")
                if r.status_code not in (301, 302, 303, 307, 308) or not loc:
                    break
                if not loc.startswith("https://"):
                    raise GenerationError("The generated video could not be downloaded.")
                r = await self._get_raw(loc, {})
        except httpx.HTTPError:
            raise GenerationError("The generated video could not be downloaded.") from None
        if r.status_code >= _HTTP_BAD_REQUEST:
            raise GenerationError(_why(r))
        return r.content


def _size(s: Any) -> str:
    v = str(s or "").strip().lower()
    w, _, h = v.partition("x")
    if not (
        w.isdigit()
        and h.isdigit()
        and _MIN_IMAGE_SIDE_PX <= int(w) <= _MAX_IMAGE_SIDE_PX
        and _MIN_IMAGE_SIDE_PX <= int(h) <= _MAX_IMAGE_SIDE_PX
    ):
        raise GenerationError("size must look like 1024x1024 (width x height in pixels).")
    return v


def _word(s: Any, keep_case: bool = False) -> str:
    v = str(s or "").strip()
    v = v if keep_case else v.lower()
    if not v.replace("_", "").replace("-", "").isalnum() or len(v) > _MAX_VOICE_NAME_CHARS:
        raise GenerationError("voice must be a plain name such as alloy, nova or verse.")
    return v


def _ratio(size: str) -> str:
    w, _, h = size.partition("x")
    r = int(w) / int(h)
    return min(_RATIOS, key=lambda k: abs(_RATIOS[k] - r))


def _model(m: str) -> str:
    if not m.replace("-", "").replace(".", "").replace("_", "").isalnum():
        raise GenerationError("model must be a plain model name.")
    return m


def _inline_with_mime(d: dict[str, Any], prefix: str) -> tuple[bytes, str]:
    for part in d["candidates"][0]["content"]["parts"]:
        blob = part.get("inlineData") or part.get("inline_data")
        if blob and str(blob.get("mimeType") or blob.get("mime_type") or "").startswith(prefix):
            return base64.b64decode(blob["data"]), str(blob.get("mimeType") or blob.get("mime_type"))
    raise KeyError("no inline data")


def _inline(d: dict[str, Any], prefix: str) -> bytes:
    return _inline_with_mime(d, prefix)[0]


def _why(resp: httpx.Response) -> str:
    code = resp.status_code
    detail = ""
    try:
        e = resp.json().get("error")
        detail = str((e or {}).get("message") if isinstance(e, dict) else e or "")[:200]
    except (ValueError, AttributeError):  # not JSON, or not the usual error shape: no detail then
        logger.debug("generation: error body of HTTP {} is not readable JSON", code)
    if code in (401, 403):
        return "The generation service refused the API key (or this account may not use that model)."
    if code == _HTTP_TOO_MANY_REQUESTS:
        return "The generation service is rate limited or out of quota right now. Try again later."
    if code == _HTTP_BAD_REQUEST and detail:
        return f"The service declined this request: {detail}"
    return f"The generation service answered HTTP {code}."
