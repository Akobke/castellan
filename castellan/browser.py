"""Browser automation with Playwright. Named sessions keep cookies and logins between runs."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import importlib.util
import re
import time
from pathlib import Path

from . import container, log
from .db import new_id
from .tools.registry import safe_name

logger = log.get("browser")
DRIVER = "On Debian and Ubuntu a library may be missing: sudo apt-get install libatomic1"

# Numbers visible interactive elements so an agent can refer to them as [12].
_SNAPSHOT = r"""
() => {
  document.querySelectorAll('[data-cst]').forEach(e => e.removeAttribute('data-cst'));
  const out = []; let n = 0;
  const sel = 'a[href],button,input,select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[contenteditable=true]';
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (!r.width || !r.height || s.visibility === 'hidden' || s.display === 'none' || e.type === 'hidden') continue;
    if (++n > 150) break;
    e.setAttribute('data-cst', n);
    const label = (e.getAttribute('aria-label') || e.innerText || e.placeholder || e.name || e.title || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    const kind = e.tagName.toLowerCase() + (e.type && e.tagName === 'INPUT' ? ':' + e.type : '');
    const value = e.value !== undefined && e.type !== 'password' && e.tagName !== 'BUTTON' && e.value ? ' = ' + String(e.value).slice(0, 60) : '';
    out.push(`[${n}] ${kind} ${label}${value}`);
  }
  return out.join('\n');
}
"""
_CAPTCHA = "iframe[src*='recaptcha'],iframe[src*='hcaptcha'],iframe[src*='challenges.cloudflare.com'],#challenge-form,.g-recaptcha,.h-captcha"


class BrowserError(Exception):
    pass


class Browser:
    def __init__(self, cfg, bus):
        self.cfg, self.bus = cfg, bus
        self._pw = None
        self._contexts: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self.activity: list[dict] = []

    def available(self) -> tuple[bool, str]:
        if not self.cfg.get("browser.enabled"):
            return False, "disabled in settings"
        if importlib.util.find_spec("playwright") is None:
            return False, ("this image has no browser; use the variant with one (docs/DOCKER.md)" if container.inside() else
                           "Playwright is not installed (pip install playwright && playwright install chromium)")
        return True, "ready"

    async def _session(self, name: str) -> dict:
        ok, why = self.available()
        if not ok:
            raise BrowserError(why)
        name = safe_name(name, "default")
        async with self._lock:
            if name in self._contexts:
                return self._contexts[name]
            from playwright.async_api import async_playwright

            if self._pw is None:
                try:
                    self._pw = await async_playwright().start()
                except Exception as exc:
                    raise BrowserError(f"Playwright does not start: {exc}. {DRIVER}") from exc
            try:
                context = await self._pw.chromium.launch_persistent_context(
                    str(self.cfg.dir("browser") / name), headless=self.cfg.get("browser.headless"),
                    viewport={"width": 1280, "height": 900}, accept_downloads=True)
            except Exception as exc:
                raise BrowserError(f"Chromium could not start: {str(exc).splitlines()[0]}") from exc
            context.set_default_timeout(self.cfg.get("browser.timeout_ms"))
            session = {"name": name, "context": context, "tab": 0, "started": time.time(), "last": time.time(), "downloads": []}

            async def save(download):
                target = self.cfg.dir("artifacts") / f"{new_id()}-{safe_name(download.suggested_filename)}"
                with contextlib.suppress(Exception):
                    await download.save_as(target)
                    session["downloads"].append(str(target))

            def watch(page):
                page.on("download", lambda d: asyncio.ensure_future(save(d)))

            for page in context.pages:
                watch(page)
            context.on("page", watch)
            context.on("close", lambda *_: self._contexts.pop(name, None))
            self._contexts[name] = session
            return session

    async def _page(self, session: dict):
        pages = session["context"].pages or [await session["context"].new_page()]
        session["tab"] = min(session["tab"], len(pages) - 1)
        return pages[session["tab"]]

    async def _describe(self, session: dict, page, with_text: bool = True) -> str:
        parts = [f"URL: {page.url}", f"Title: {await page.title()}"]
        if len(session["context"].pages) > 1:
            parts.append(f"Tab {session['tab']} of {len(session['context'].pages)}")
        if await page.locator(_CAPTCHA).count():
            parts.append("NOTICE: this page shows a CAPTCHA or bot check. Do not try to get around it; tell the owner.")
        if await page.locator("input[type=password]").count():
            parts.append("NOTICE: this page asks for a login.")
        if with_text:
            text = re.sub(r"\n{3,}", "\n\n", await page.evaluate("() => document.body ? document.body.innerText : ''"))
            parts += ["", text[:12000] + ("\n[page text cut]" if len(text) > 12000 else "")]
        parts += ["", "Interactive elements:", await page.evaluate(_SNAPSHOT)]
        return "\n".join(parts)

    async def act(self, action: str, session: str = "default", url: str = "", ref: int = 0, selector: str = "", text: str = "",
                  path: str = "", tab: int = 0, submit: bool = False) -> tuple[str, bytes | None, str]:
        """Perform one action. Returns (text, screenshot, page URL)."""
        if action == "sessions":
            return "\n".join(str(s) for s in await self.status()) or "No open sessions", None, ""
        if action == "close":
            state = self._contexts.pop(safe_name(session, "default"), None)
            if state:
                await state["context"].close()
            return "Session closed; its cookies are kept", None, ""
        state = await self._session(session)
        page = await self._page(state)
        shot = None
        note = ""

        def target():
            if not ref and not selector:
                raise BrowserError("give ref (from the element list) or selector")
            return page.locator(f"[data-cst='{ref}']" if ref else selector).first

        try:
            if action == "open":
                if not re.match(r"^https?://", url):
                    url = "https://" + url
                response = await page.goto(url, wait_until="domcontentloaded")
                if response and response.status >= 400:
                    note = f"HTTP status {response.status}\n"
            elif action == "click":
                await target().click()
                await asyncio.sleep(0.3)  # a new tab is reported a moment after the click
            elif action == "fill":
                await target().fill(text)
                if submit:
                    await target().press("Enter")
            elif action == "select":
                await target().select_option(text)
            elif action == "press":
                await page.keyboard.press(text)
            elif action == "upload":
                if not Path(path).is_file():
                    raise BrowserError(f"no file at {path}")
                await target().set_input_files(path)
            elif action == "back":
                await page.go_back()
            elif action == "scroll":
                await page.mouse.wheel(0, 800)
            elif action == "wait":
                await page.wait_for_selector(selector or "body")
            elif action == "new_tab":
                page = await state["context"].new_page()
                state["tab"] = len(state["context"].pages) - 1
                if url:
                    await page.goto(url, wait_until="domcontentloaded")
            elif action == "switch_tab":
                for _ in range(30):  # a link may still be opening it
                    if 0 <= tab < len(state["context"].pages):
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise BrowserError(f"there is no tab {tab}; open tabs are 0 to {len(state['context'].pages) - 1}")
                state["tab"] = tab
                page = await self._page(state)
            elif action == "close_tab":
                await page.close()
                page = await self._page(state)
            elif action == "screenshot":
                shot = await page.screenshot()
            elif action not in ("read", "downloads"):
                raise BrowserError(f"unknown action {action}")
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("networkidle", timeout=2500)
        except BrowserError:
            raise
        except Exception as exc:
            raise BrowserError(f"{action} failed: {str(exc).splitlines()[0]}") from exc
        finally:
            state["last"] = time.time()
            self.activity = (self.activity + [{"ts": time.time(), "session": state["name"], "action": action, "url": page.url}])[-100:]
            self.bus.publish("browser.activity", session=state["name"], action=action, url=page.url)
        if action == "downloads":
            return "\n".join(state["downloads"]) or "No downloads", None, ""
        body = await self._describe(state, page, with_text=action != "screenshot")
        return note + body, shot, page.url

    async def status(self) -> list[dict]:
        out = []
        for state in self._contexts.values():
            pages = [{"url": p.url} for p in state["context"].pages]
            out.append({"name": state["name"], "tabs": pages, "active_tab": state["tab"], "started": state["started"], "last": state["last"]})
        return out

    async def screenshot(self, name: str) -> str | None:
        state = self._contexts.get(name)
        if not state:
            return None
        return base64.b64encode(await (await self._page(state)).screenshot(type="jpeg", quality=60)).decode()

    async def close_idle(self, seconds: float = 1800) -> None:
        for name, state in list(self._contexts.items()):
            if time.time() - state["last"] > seconds:
                self._contexts.pop(name, None)
                with contextlib.suppress(Exception):
                    await state["context"].close()

    async def stop(self) -> None:
        await self.close_idle(-1)
        if self._pw:
            with contextlib.suppress(Exception):
                await self._pw.stop()
            self._pw = None
