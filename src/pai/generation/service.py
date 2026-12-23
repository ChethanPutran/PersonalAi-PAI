"""Image, speech and video generation through an OpenAI-compatible API or Gemini. The admin picks provider, model and price per kind.

A generated file is untrusted bytes: its type is read from the bytes, its size is capped, and it is only ever stored,
never executed or parsed beyond its header. Nothing here puts the API key in a message, a log or a trace.

Each kind (image, audio, video) names one provider, or ``auto``: a `ProviderChain` per kind over the admin's
``auto_order`` that fails over on a PROVIDER failure (unreachable, timeout, 5xx, 429, key refused, unreadable reply) and
never on a request the provider declined (HTTP 400, content refused): another company must not be asked to make what
one refused, and the input would only spend more money (PAI-BIP-010 phase D). A video job that has STARTED never fails
over: it may already be billed. Each provider keeps its own key and endpoint: the Gemini key goes only to the Gemini host.
"""

from __future__ import annotations

import asyncio
import base64
import io
import re
import time
import wave
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from loguru import logger

from pai.common.enums.llm import LLMProviderName
from pai.common.provider import ServiceProvider
from pai.config.models.generation import GEN_KINDS, GenerationConfig, GenProvider
from pai.websearch.fetch import FetchError, check_url, pinned_client
from pai_providers import (
    ProviderChain,
    ProviderError,
    ProviderFailure,
    ProviderFamilyView,
    ProviderHealth,
    ProviderMode,
    ReadinessState,
    auto_readiness_warning,
    classify_status,
)
from pai_trace.outbound import host_of
from pai_trace.tracer import get_tracer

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
VIDEO_DOWNLOAD_TIMEOUT_SECONDS = 300  # a finished clip can be large: its download gets at least this long
OPENAI_KEY_ENV = "GENERATION__API_KEY"
GEMINI_KEY_ENV = "GENERATION__GEMINI_API_KEY"


class GenerationError(ProviderError):
    """The request could not be made. The message is safe to show the user."""


class GenerationProvider(ServiceProvider):
    """One generation company (its key and endpoint), for readiness and the failover chain. Never calls the service."""

    needs_key = True
    kind = "generation"
    family = "generation"
    env_group = "GENERATION"
    error_class = GenerationError

    def __init__(self, name: str, api_key: str | None, base_url: str, *, env_var: str, url_setting: str) -> None:
        self.name, self.api_key, self.base_url = name, api_key, base_url
        self._env_var, self._url_setting = env_var, url_setting
        self.required_urls = frozenset({url_setting})

    def key_env_var(self) -> str:
        return self._env_var

    def operations(self) -> frozenset[str]:
        return frozenset(GEN_KINDS)

    def url_settings(self) -> dict[str, str | None]:
        return {self._url_setting: self.base_url}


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
        self._apply(cfg)

    def _apply(self, cfg: GenerationConfig) -> None:
        """Keys, providers and one chain per kind set to ``auto``, all built before any is swapped in."""
        api_key = build_key(cfg, self.secrets, self.llm_keys)
        gemini_key = build_gemini_key(cfg, self.secrets, self.llm_keys)
        providers = {
            GenProvider.OPENAI.value: GenerationProvider(
                GenProvider.OPENAI.value, api_key, cfg.base_url, env_var=OPENAI_KEY_ENV, url_setting="base_url"
            ),
            GenProvider.GEMINI.value: GenerationProvider(
                GenProvider.GEMINI.value,
                gemini_key,
                cfg.gemini_base_url,
                env_var=GEMINI_KEY_ENV,
                url_setting="gemini_base_url",
            ),
        }
        chains: dict[str, ProviderChain[GenerationProvider]] = {}
        for kind in GEN_KINDS:
            c = getattr(cfg, kind)
            if c.provider is GenProvider.AUTO:
                chains[kind] = ProviderChain(
                    f"generation.{kind}",
                    providers,
                    c.effective_order(),
                    timeout_seconds=self._chain_timeout(cfg, kind),
                    cooldown_seconds=cfg.auto_cooldown_seconds,
                    error_class=GenerationError,
                )
        self.cfg, self.api_key, self.gemini_key = cfg, api_key, gemini_key
        self.providers, self.chains = providers, chains

    @staticmethod
    def _chain_timeout(cfg: GenerationConfig, kind: str) -> float:
        """One provider attempt's time: a request, or for video the whole job (start, wait for the render, download)."""
        if kind == "video":
            return (
                cfg.timeout_seconds
                + cfg.video.poll_timeout_seconds
                + max(cfg.timeout_seconds, VIDEO_DOWNLOAD_TIMEOUT_SECONDS)
            )
        return cfg.timeout_seconds

    def reconfigure(self, cfg: GenerationConfig) -> str:
        """Apply reloaded settings; a kind in ``auto`` gets a new chain with every circuit closed."""
        self._apply(cfg)
        parts = []
        for kind in GEN_KINDS:
            c = getattr(cfg, kind)
            parts.append(
                f"{kind}={'auto: ' + ', '.join(c.effective_order()) if kind in self.chains else c.provider.value}"
            )
        return "generation: " + " ".join(parts)

    def settings_warnings(self, cfg: GenerationConfig) -> list[tuple[str, str]]:
        """``(setting path, message)`` for each kind of ``cfg`` set to ``auto`` with no READY provider in its order.

        Reads configuration and ``.env`` keys only (for the Settings page: the value is saved, the admin is warned).
        """
        preview = GenerationService(cfg, self.secrets, llm_keys=self.llm_keys)
        out = []
        for kind in GEN_KINDS:
            chain = preview.chains.get(kind)
            if chain is None:
                continue
            ready = [r for r in chain.readiness() if r.provider in chain.order]
            message = auto_readiness_warning(f"generation.{kind}", ready)
            if message:
                out.append((f"generation.{kind}.auto_order", message))
        return out

    def family_views(self) -> list[ProviderFamilyView]:
        """One view per kind for the admin: mode, order and every provider's readiness (circuits in ``auto``).

        No probe: every generation call is paid, so the admin cannot start one from the providers card.
        """
        views = []
        for kind in GEN_KINDS:
            c = getattr(self.cfg, kind)
            chain = self.chains.get(kind)
            if chain is not None:
                views.append(
                    ProviderFamilyView(
                        family=f"generation.{kind}",
                        mode=ProviderMode.AUTO,
                        order=list(chain.order),
                        providers=chain.readiness(),
                    )
                )
            else:
                views.append(
                    ProviderFamilyView(
                        family=f"generation.{kind}",
                        mode=ProviderMode.NAMED,
                        active=c.provider.value,
                        order=[c.provider.value],
                        providers=[p.readiness() for p in self.providers.values()],
                    )
                )
        return views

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
            if c.provider is GenProvider.AUTO:
                ready = [n for n in c.effective_order() if self.providers[n].readiness().state is ReadinessState.READY]
                detail = f"auto: {', '.join(c.effective_order())} ({len(ready)} ready)"
                rows.append(ProviderHealth(prov, label, bool(ready), True, detail))
                continue
            env = "GENERATION__GEMINI_API_KEY" if prov == "gemini" else "GENERATION__API_KEY"
            has = bool(self.gemini_key if prov == "gemini" else self.api_key)
            rows.append(
                ProviderHealth(prov, label, has, True, "API key set" if has else f"no API key: set {env} in .env")
            )
        return rows

    def _check_on(self, kind: str) -> None:
        """Refuse a kind the admin switched off (for every provider: not a failover reason)."""
        if not getattr(self.cfg, kind).enabled:
            raise GenerationError(f"Generating {kind} is switched off by the administrator.")

    def _enabled(self, kind: str) -> tuple[str, str]:
        """(provider, model) for a NAMED kind, after checking it is on and has a key."""
        self._check_on(kind)
        c = getattr(self.cfg, kind)
        prov = c.provider.value if hasattr(c.provider, "value") else str(c.provider)
        key = self.gemini_key if prov == "gemini" else self.api_key
        if not key:
            env = GEMINI_KEY_ENV if prov == "gemini" else OPENAI_KEY_ENV
            raise GenerationError(
                f"Generating {kind} with {prov} has no API key. Set {env} in .env.",
                failure=ProviderFailure.NOT_CONFIGURED,
            )
        return prov, c.model or DEFAULTS[(kind, prov)]

    def _precheck(self, kind: str) -> None:
        """Refuse early (before the usage check): the kind is off, or a NAMED provider has no key."""
        if kind in self.chains:
            self._check_on(kind)
        else:
            self._enabled(kind)

    def _model_for(self, kind: str, prov: str, is_first: bool) -> str:
        """The configured model applies to the named provider, or in ``auto`` to the FIRST one of the order: a
        fallback provider cannot run another company's model, so it uses its own default."""
        configured = getattr(self.cfg, kind).model
        return configured if configured and is_first else DEFAULTS[(kind, prov)]

    async def _dispatch(self, kind: str, make: Callable[[str, bool], Awaitable[Media]]) -> Media:
        """Run ``make(provider, is_first)`` on the named provider, or through the kind's chain (``auto``).

        In ``auto`` the media's detail says which provider answered and, after a failover, ``providers_tried``.
        """
        chain = self.chains.get(kind)
        if chain is None:
            prov, _ = self._enabled(kind)
            return await make(prov, True)
        first = chain.order[0]
        res = await chain.run(kind, lambda p: make(p.name, p.name == first))
        media = res.value
        media.detail["provider"] = res.provider
        if res.tried:
            media.detail["providers_tried"] = res.tried_dicts()
        return media

    def _prompt(self, text: Any) -> str:
        p = str(text or "").strip()
        if not p:
            raise GenerationError("A description of what to make is needed.")
        return p[: self.cfg.max_prompt_chars]

    async def _guarded(self, user_id: str, cost: float | None, work: Coroutine[Any, Any, Media]) -> Media:
        """Run ``work`` under the user's usage limit (ISS-0172, ISS-0176).

        A priced call holds its exact cost until it ends, so concurrent generations cannot all pass the same
        pre-check. An UNPRICED call cannot be limited at all, so for a user who has a limit it is refused instead of
        being allowed to spend without bound."""
        guard = self.usage_guard
        if guard is None or not user_id:
            return await work
        held = 0.0
        try:
            if cost is None and hasattr(guard, "limit_for") and (await guard.limit_for(user_id))[0] is not None:
                work.close()
                raise GenerationError(
                    "Media generation has no price configured, so it cannot be counted against your usage limit. "
                    "Ask an admin to set its price in Settings (generation)."
                )
            try:
                if hasattr(guard, "reserve"):
                    held = await guard.reserve(user_id, cost)
                else:
                    await guard.check(user_id)
            except GenerationError:
                raise
            except Exception as exc:  # noqa: BLE001 - UsageLimitExceeded: its message already says why
                work.close()
                raise GenerationError(str(exc)) from None
            return await work
        finally:
            if held and hasattr(guard, "release"):
                guard.release(user_id, held)

    def _record(self, user_id: str, kind: str, model: str, units: float, unit: str, cost: float | None) -> None:
        if self.cost_tracker is None:
            return
        try:
            self.cost_tracker.record_metered(
                provider="generation",
                model=model,
                route=f"generate_{kind}",
                units=units,
                unit=unit,
                cost_usd=cost,
                user_id=user_id or None,
            )
        except Exception:  # noqa: BLE001 - accounting must never lose the file the user paid for
            logger.debug("generation: could not record metered cost for {}", model, exc_info=True)

    async def _request(self, method: str, path: str, *, prov: str = "openai", **kw: Any) -> httpx.Response:
        if prov == GenProvider.GEMINI.value:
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
            raise GenerationError(
                "The generation service took too long to answer.", failure=ProviderFailure.TIMEOUT
            ) from None
        except httpx.HTTPError as exc:
            raise GenerationError(
                f"The generation service could not be reached ({type(exc).__name__}).",
                failure=ProviderFailure.UNREACHABLE,
            ) from None
        if resp.status_code >= _HTTP_BAD_REQUEST:
            raise GenerationError(_why(resp), failure=classify_status(resp.status_code))
        return resp

    def _cap(self, data: bytes, what: str) -> bytes:
        if len(data) > self.cfg.max_output_mb * 1024 * 1024:
            raise GenerationError(
                f"The {what} came out larger than {self.cfg.max_output_mb} MB, which is the most that can be kept."
            )
        if not data:
            raise GenerationError(f"The service returned an empty {what}.", failure=ProviderFailure.BAD_REPLY)
        return data

    # ---- image ------------------------------------------------------------------------------------------------------

    async def image(self, user_id: str, prompt: Any, size: str | None = None) -> Media:
        """Make one image (usage limit checked and the cost held while it runs)."""
        self._precheck("image")
        return await self._guarded(user_id, self.cfg.image.cost_per_image_usd, self._image(user_id, prompt, size))

    async def _image(self, user_id: str, prompt: Any, size: str | None) -> Media:
        c, p = self.cfg.image, self._prompt(prompt)
        sz = _size(size or c.size)
        return await self._dispatch(
            "image",
            lambda prov, is_first: self._image_on(prov, self._model_for("image", prov, is_first), user_id, p, sz),
        )

    async def _image_on(self, prov: str, model: str, user_id: str, p: str, sz: str) -> Media:
        """The whole image request on ONE provider."""
        c = self.cfg.image
        if prov == GenProvider.GEMINI.value:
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
                raise GenerationError(
                    "The service returned an image that could not be read.", failure=ProviderFailure.BAD_REPLY
                ) from None
            revised = str(item.get("revised_prompt") or "")[:300]
        raw = self._cap(raw, "image")
        kind = sniff_image(raw)
        if kind is None:
            raise GenerationError(
                "The service did not return a PNG, JPEG or WebP image.", failure=ProviderFailure.BAD_REPLY
            )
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
        # a result link on the provider's CDN: https only, public addresses only, no redirects, size capped while reading
        if self._client is None:  # an injected client is the tests' transport; a real one must not reach the LAN
            try:
                await check_url(url)
            except FetchError:
                raise GenerationError(
                    "The generated image link points to a private or internal address, so it was not downloaded.",
                    failure=ProviderFailure.BAD_REPLY,
                ) from None
        limit = self.cfg.max_output_mb * 1024 * 1024
        try:
            if self._client is not None:
                r = await self._client.get(url, timeout=self.cfg.timeout_seconds)
                return r.content[: limit + 1]
            # connect to the address the check approved, not to whatever the name resolves to next (ISS-0432)
            async with pinned_client(timeout=self.cfg.timeout_seconds) as c:
                async with c.stream("GET", url) as r:
                    r.raise_for_status()
                    buf = b""
                    async for part in r.aiter_bytes():
                        buf += part
                        if len(buf) > limit:
                            break
                    return buf
        except httpx.HTTPError:
            raise GenerationError(
                "The generated image could not be downloaded.", failure=ProviderFailure.UNREACHABLE
            ) from None

    # ---- speech audio -----------------------------------------------------------------------------------------------

    async def audio(self, user_id: str, text: Any, voice: str | None = None, instructions: str | None = None) -> Media:
        """Speak text (usage limit checked and the cost held while it runs)."""
        self._precheck("audio")
        c = self.cfg.audio
        n_chars = min(len(str(text or "").strip()), c.max_chars)
        price = c.cost_per_1k_chars_usd
        return await self._guarded(
            user_id, None if price is None else n_chars / 1000 * price, self._audio(user_id, text, voice, instructions)
        )

    async def _audio(self, user_id: str, text: Any, voice: str | None, instructions: str | None) -> Media:
        c = self.cfg.audio
        t = str(text or "").strip()
        if not t:
            raise GenerationError("The text to speak is needed.")
        if len(t) > c.max_chars:
            raise GenerationError(
                f"The text is {len(t)} characters; at most {c.max_chars} can be spoken at once. Split it into parts."
            )

        def speak(prov: str, is_first: bool) -> Awaitable[Media]:
            # voice names are the provider's own (alloy vs Kore): a fallback provider speaks with its default voice
            asked = (voice or c.voice) if is_first else None
            v = _word(asked or DEFAULT_VOICE[prov], keep_case=prov == GenProvider.GEMINI.value)
            return self._audio_on(prov, self._model_for("audio", prov, is_first), user_id, t, v, instructions)

        return await self._dispatch("audio", speak)

    async def _audio_on(self, prov: str, model: str, user_id: str, t: str, v: str, instructions: str | None) -> Media:
        """The whole speech request on ONE provider."""
        c = self.cfg.audio
        if prov == GenProvider.GEMINI.value:
            data, ext, mime = await self._gemini_speech(model, t, v, instructions)
        else:
            body: dict[str, Any] = {"model": model, "input": t, "voice": v, "response_format": c.format}
            if instructions and model.startswith("gpt-4o"):
                body["instructions"] = str(instructions)[:500]
            r = await self._request("POST", "/audio/speech", json=body)
            if "json" in r.headers.get("content-type", "") or "html" in r.headers.get("content-type", ""):
                raise GenerationError("The service did not return audio.", failure=ProviderFailure.BAD_REPLY)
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
        """Make a video (usage limit checked and the cost held while the job runs)."""
        self._precheck("video")
        c = self.cfg.video
        try:
            secs = max(1, min(int(seconds or c.seconds), c.max_seconds))
        except (TypeError, ValueError):
            secs = c.seconds  # the body reports the bad value
        price = c.cost_per_second_usd
        return await self._guarded(
            user_id,
            None if price is None else secs * price,
            self._video(user_id, prompt, seconds, size, poll_every=poll_every),
        )

    async def _video(
        self, user_id: str, prompt: Any, seconds: Any, size: str | None, *, poll_every: float
    ) -> Media:
        c, p = self.cfg.video, self._prompt(prompt)
        secs = max(1, min(int(seconds or c.seconds), c.max_seconds))
        sz = _size(size or c.size)
        return await self._dispatch(
            "video",
            lambda prov, is_first: self._video_on(
                prov, self._model_for("video", prov, is_first), user_id, p, secs, sz, poll_every
            ),
        )

    async def _video_on(
        self, prov: str, model: str, user_id: str, p: str, secs: int, sz: str, poll_every: float
    ) -> Media:
        """The whole video job on ONE provider: start it, wait for the render, download it."""
        c = self.cfg.video
        if prov == GenProvider.GEMINI.value:
            data, secs = await self._gemini_video(model, p, sz, secs, poll_every)
        else:
            data = await self._openai_video(model, p, sz, secs, poll_every)
        try:
            data = self._cap(data, "video")
        except GenerationError as exc:
            raise _started(exc) from None
        kind = sniff_video(data)
        if kind is None:
            # the job ran (and may be billed): never failed over, so this carries no failure kind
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
            raise GenerationError("The service did not start a video job.", failure=ProviderFailure.BAD_REPLY)
        try:
            return await self._openai_video_wait(vid, job, poll_every)
        except GenerationError as exc:
            raise _started(exc) from None

    async def _openai_video_wait(self, vid: str, job: dict[str, Any], poll_every: float) -> bytes:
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
            await self._request(
                "GET", f"/videos/{vid}/content", timeout=max(self.cfg.timeout_seconds, VIDEO_DOWNLOAD_TIMEOUT_SECONDS)
            )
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
            raise GenerationError("The service did not start a video job.", failure=ProviderFailure.BAD_REPLY)
        try:
            return await self._gemini_video_wait(name, job, secs, poll_every)
        except GenerationError as exc:
            raise _started(exc) from None

    async def _gemini_video_wait(
        self, name: str, job: dict[str, Any], secs: int, poll_every: float
    ) -> tuple[bytes, int]:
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


def _started(exc: GenerationError) -> GenerationError:
    """The same message without a failure kind: once a video job started it may be billed, so it never fails over."""
    return GenerationError(str(exc))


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
        # a configuration problem of THIS provider's model setting: the next provider may still answer
        raise GenerationError("model must be a plain model name.", failure=ProviderFailure.NOT_CONFIGURED)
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
