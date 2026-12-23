"""Hidden browser for careers pages that only fill in with JavaScript. Uses installed Chrome or Edge."""
import asyncio
import re
import threading
from urllib.parse import urlsplit

from . import net

READ = """() => ({text: (document.body?.innerText || '').slice(0, 20000),
  links: [...document.querySelectorAll('a[href]')].slice(0, 400).map(a =>
    [(a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().slice(0, 120), a.href])})"""
_lock = threading.Lock()
_loop = _browser = _slots = _play = None


async def _start():
    global _browser, _slots, _play
    from playwright.async_api import Error, async_playwright
    if _browser and _browser.is_connected():
        return
    _slots = asyncio.Semaphore(3)
    _play = _play or await async_playwright().start()
    for channel in ("chrome", "msedge"):
        try:
            _browser = await _play.chromium.launch(channel=channel, headless=True, chromium_sandbox=True)
            return
        except Error:
            continue
    raise net.FetchError("no browser")


async def _gate(route):
    """Skip pictures and video, and never touch the home network."""
    req = route.request
    try:
        if req.resource_type in ("image", "media", "font"):
            return await route.abort()
        if urlsplit(req.url).scheme in ("http", "https"):
            await asyncio.to_thread(net.check_public, req.url)
        await route.continue_()
    except net.FetchError:
        await route.abort()


async def _render(url):
    from playwright.async_api import Error
    async with _slots:
        ctx = await _browser.new_context(accept_downloads=False, service_workers="block")
        try:
            await ctx.route("**/*", _gate)
            page = await ctx.new_page()
            seen = []
            page.on("request", lambda r: seen.append(r.url) if len(seen) < 400 else None)
            r = await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            if r and r.status >= 400:
                raise net.FetchError(f"HTTP {r.status}")
            try:
                await page.wait_for_load_state("networkidle", timeout=7000)
            except Error:
                pass  # chat widgets never go quiet; read what is there
            texts, links = [], []
            for f in page.frames[:8]:
                try:
                    got = await asyncio.wait_for(f.evaluate(READ), 5)
                except (Error, asyncio.TimeoutError):
                    continue
                texts.append(got["text"])
                links += [tuple(x) for x in got["links"] if re.match(r"https?://", x[1])]
            return {"url": page.url, "text": "\n".join(texts), "links": list(dict.fromkeys(links)), "requests": seen}
        except Error as e:
            raise net.FetchError("browser: " + str(e).splitlines()[0][:80])
        finally:
            await ctx.close()


def _call(coro, timeout):
    fut = asyncio.run_coroutine_threadsafe(coro, _loop)
    try:
        return fut.result(timeout)
    except TimeoutError:
        fut.cancel()
        raise net.FetchError("browser too slow")


def render(url):
    """Open a page the way a person's browser would and return its text and links."""
    global _loop
    if not net.allowed(url):
        raise net.FetchError("site asks apps to stay out")
    net.check_public(url)
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, daemon=True).start()
        _call(_start(), 40)
    return _call(_render(url), 150)


def close():
    """Called after each run so no hidden browser is left open."""
    global _browser
    with _lock:
        if _browser and _loop:
            b, _browser = _browser, None
            try:
                _call(b.close(), 15)
            except Exception as e:  # already gone is fine
                print(f"browser close: {e!r}")
