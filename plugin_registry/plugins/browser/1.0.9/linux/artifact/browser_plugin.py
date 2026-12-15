"""browser plugin — Playwright-backed web automation."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


def http_failure(status: Optional[int], url: str, title: str = "") -> Optional[Dict[str, Any]]:
    """The plugin-contract failure for a page the site refused (HTTP 400 and above), or None when it loaded.

    Without this a block page ("unusual traffic", HTTP 429) came back as ok:true text, and later steps summarized it as
    if it were the content. Client errors are not retried (asking again cannot help, and for 429 only makes the block
    worse); server errors are."""
    if not isinstance(status, int) or status < 400:
        return None
    if status == 429:
        code, message = "rate_limited", "The site is rate limiting this browser (HTTP 429) and showed a block page instead of the content."
        hint = "Try again later, or use another source."
    elif status in (401, 403):
        code, message = "access_denied", f"The site refused access to this page (HTTP {status})."
        hint = "It may need a login or may block automated browsers; use another source."
    elif status in (404, 410):
        code, message = "page_not_found", f"The page does not exist (HTTP {status})."
        hint = "Check the address."
    elif status >= 500:
        code, message = "site_error", f"The site had an error (HTTP {status})."
        hint = "Try again in a moment."
    else:
        code, message = "http_error", f"The site answered with HTTP {status}."
        hint = None
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message, "status": status, "url": url,
                           "title": title, "retryable": status >= 500}
    if hint:
        out["hint"] = hint
    return out


# The manifest names parameters in snake_case (since 1.0.8); the camelCase names of older manifests are still accepted
# so a plan or a script written for them keeps working.
_ALIASES = {"waitUntil": "wait_until", "submitSelector": "submit_selector", "startUrl": "start_url", "userId": "user_id"}


def normalize_params(params: Any) -> Dict[str, Any]:
    """The parameters with every legacy camelCase name also under its snake_case name; an explicit snake_case wins."""
    out: Dict[str, Any] = dict(params) if isinstance(params, dict) else {}
    for camel, snake in _ALIASES.items():
        if camel in out and snake not in out:
            out[snake] = out[camel]
    return out


class BrowserPlugin:
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config or {}
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()
        self._out_dir = Path(
            self.config.get("output_dir", "/tmp/pai-browser")
        )
        self._out_dir.mkdir(parents=True, exist_ok=True)

    async def _ensure_browser(self) -> None:
        if self._browser is not None:
            return
        async with self._lock:
            if self._browser is not None:
                return
            from playwright.async_api import async_playwright
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )

    async def shutdown(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Any:
        parameters = normalize_params(parameters)
        missing = {"browser.navigate": ("url",), "browser.fillForm": ("url", "fields"), "browser.fill_form": ("url", "fields"),
                   "browser.book": ("start_url", "steps")}.get(capability, ())
        for name in missing:
            if name not in parameters:
                return {"ok": False, "error": "missing_required_param", "message": f"Missing required parameter: {name}"}
        if capability == "browser.navigate":
            return await self._navigate(parameters)
        if capability in ("browser.fillForm", "browser.fill_form"):   # fillForm: the name older manifests declared
            return await self._fill_form(parameters)
        if capability == "browser.book":
            return await self._book(parameters)
        return {"ok": False, "error": "unknown_capability", "message": f"Unknown capability: {capability}"}

    # ----- internal -----

    def _storage_path(self, user_id: str) -> Path:
        return self._out_dir / f"storage_{user_id}.json"

    def _context_kwargs(self, user_id: str) -> Dict[str, Any]:
        path = self._storage_path(user_id)
        return {"storage_state": str(path)} if path.exists() else {}

    async def _save_state(self, ctx, user_id: str) -> None:
        try:
            await ctx.storage_state(path=self._storage_path(user_id))
        except Exception:
            logger.exception("storage_state save failed for %s", user_id)

    async def _navigate(self, params: Dict[str, Any]) -> Dict[str, Any]:
        user_id = params.get("user_id", "default")
        await self._ensure_browser()
        async with self._lock:
            ctx = await self._browser.new_context(
                **self._context_kwargs(user_id)
            )
            page = await ctx.new_page()
            try:
                resp = await page.goto(
                    params["url"],
                    wait_until=params.get("wait_until", "domcontentloaded"),
                    timeout=30_000,
                )
                title = await page.title()
                text = await page.inner_text("body")
                status = resp.status if resp else None
                failure = http_failure(status, page.url, title)
                if failure:
                    return failure
                return {
                    "ok": True,
                    "url": page.url,
                    "status": status,
                    "title": title,
                    "text": text[:20_000],
                }
            finally:
                await self._save_state(ctx, user_id)
                await ctx.close()

    async def _fill_form(self, params: Dict[str, Any]) -> Dict[str, Any]:
        user_id = params.get("user_id", "default")
        await self._ensure_browser()
        async with self._lock:
            ctx = await self._browser.new_context(
                **self._context_kwargs(user_id)
            )
            page = await ctx.new_page()
            start_url = params["url"]
            try:
                await page.goto(
                    start_url,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )

                # Fill — collect per-field errors instead of aborting on
                # the first bad selector.
                fill_errors: Dict[str, str] = {}
                for selector, value in params["fields"].items():
                    try:
                        # 5s is plenty for any real form field. Bad selectors
                        # should fail fast — 30s default hides problems and
                        # races against the caller's --timeout.
                        await page.fill(selector, str(value), timeout=5_000)
                    except Exception as exc:
                        fill_errors[selector] = str(exc)[:200]

                # Submit — capture whether navigation happened
                submit_info: Optional[Dict[str, Any]] = None
                if params.get("submit_selector"):
                    url_before = page.url
                    navigated = False
                    try:
                        # Native form submit → full navigation
                        async with page.expect_navigation(timeout=15_000):
                            await page.click(params["submit_selector"])
                        navigated = True
                    except Exception:
                        # No navigation — SPA / type="button" / blocked
                        try:
                            await page.wait_for_load_state(
                                "networkidle", timeout=5_000
                            )
                        except Exception:
                            pass
                    submit_info = {
                        "clicked": True,
                        "navigated": navigated,
                        "url_before": url_before,
                        "url_after": page.url,
                    }

                # Screenshot (opt-in)
                shot = None
                if params.get("screenshot"):
                    shot = str(
                        self._out_dir / f"form_{int(time.time())}.png"
                    )
                    await page.screenshot(path=shot, full_page=True)

                # Diagnostic payload — this is what tells you what happened
                title = await page.title()
                try:
                    text = await page.inner_text("body")
                except Exception:
                    text = ""

                return {
                    "ok": True,
                    "url": page.url,
                    "url_changed": page.url != start_url,
                    "title": title,
                    "text": text[:20_000],
                    "screenshot": shot,
                    "fill_errors": fill_errors or None,
                    "submit": submit_info,
                }
            finally:
                await self._save_state(ctx, user_id)
                await ctx.close()

    async def _book(self, params: Dict[str, Any]) -> Dict[str, Any]:
        user_id = params.get("user_id", "default")
        await self._ensure_browser()
        async with self._lock:
            ctx = await self._browser.new_context(
                **self._context_kwargs(user_id)
            )
            page = await ctx.new_page()
            try:
                await page.goto(
                    params["start_url"],
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
                shots: list = []
                for step in params["steps"]:
                    action = step["action"]
                    if action == "fill":
                        await page.fill(
                            step["selector"], str(step["value"])
                        )
                    elif action == "click":
                        await page.click(step["selector"])
                        await page.wait_for_load_state(
                            "networkidle", timeout=30_000
                        )
                    elif action == "select":
                        await page.select_option(
                            step["selector"], step["value"]
                        )
                    elif action == "navigate":
                        await page.goto(step["url"], wait_until="domcontentloaded", timeout=30_000)
                    elif action == "screenshot":
                        shots.append(str(self._out_dir / f"book_{int(time.time())}_{len(shots)}.png"))
                        await page.screenshot(path=shots[-1], full_page=True)
                    elif action == "wait":
                        # the manifest says "ms" (milliseconds); "seconds" is the older name
                        seconds = float(step["seconds"]) if "seconds" in step else float(step.get("ms", 500)) / 1000.0
                        await asyncio.sleep(min(max(seconds, 0.0), 60.0))
                    else:
                        return {"ok": False, "error": "bad_parameter", "message": f"Unknown step action: {action}"}
                body = await page.inner_text("body")
                return {
                    "ok": True,
                    "url": page.url,
                    "text": body[:20_000],
                    "screenshots": shots or None,
                }
            finally:
                await self._save_state(ctx, user_id)
                await ctx.close()


def create_plugin(config: Dict[str, Any]) -> BrowserPlugin:
    """Entry point for the device agent.

    Called once at load time. Return any object exposing:

        async def invoke(capability: str, params: dict) -> Any
        async def shutdown() -> None      # optional
    """
    return BrowserPlugin(config)