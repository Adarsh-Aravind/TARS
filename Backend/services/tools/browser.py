"""Browser control: clicking, typing and reading pages in the user's own browser.

`open_website` and `play_youtube` handle most requests by opening a link. This
module is for the rest: tasks where TARS has to actually click, type and read a
page back ("click the second result", "search my orders for headphones").

Two modes:

  Your browser (default): TARS drives the browser at settings.BROWSER_EXECUTABLE
  (Samsung Internet) through its remote-debugging port, using your real profile,
  so you're already logged in everywhere. If the browser is running without
  that port, TARS asks before restarting it, and --restore-last-session brings
  your tabs back.

  Security trade-off, chosen deliberately: while the browser runs with remote
  debugging on, any program on this PC can control it, including your logged-in
  sessions. Chrome refuses this on its main profile for exactly that reason;
  Samsung Internet allows it. To opt out, set BROWSER_EXECUTABLE empty in .env.

  Fallback: if BROWSER_EXECUTABLE is empty or missing, TARS opens a separate
  Chromium window it owns (profile in ~/.tars/browser), the original behaviour.

Playwright is an optional dependency. If it isn't installed, every tool here
returns an actionable error instead of raising, so the rest of TARS still works.
"""
import asyncio
import logging
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from config import settings

from .registry import tool

logger = logging.getLogger(__name__)

PROFILE_DIR = Path.home() / ".tars" / "browser"   # fallback mode only
IS_WIN = sys.platform == "win32"

_playwright = None
_browser = None      # your-browser mode: the CDP connection
_context = None
_last_page = None    # the tab TARS last opened or acted on
_lock = asyncio.Lock()

_INSTALL_HINT = (
    "Browser automation is unavailable: Playwright is not installed. "
    "Run: pip install playwright"
)


# --------------------------------------------------------------------------
# Your-browser mode helpers
# --------------------------------------------------------------------------
def _use_own_browser() -> bool:
    exe = (settings.BROWSER_EXECUTABLE or "").strip()
    return bool(exe) and os.path.exists(exe)


def _exe_name() -> str:
    return os.path.basename(settings.BROWSER_EXECUTABLE).lower()


def _browser_label() -> str:
    name = os.path.splitext(os.path.basename(settings.BROWSER_EXECUTABLE))[0]
    return "Samsung Internet" if name.lower() == "samsunginternet" else name


def _port_open() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", settings.BROWSER_DEBUG_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def _browser_running() -> bool:
    try:
        import psutil
    except ImportError:
        return False
    target = _exe_name()
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower() == target:
            return True
    return False


def _restart_risk(args: Dict[str, Any]) -> Optional[str]:
    """Ask before restarting the user's browser; anything else runs freely.

    The browser only needs restarting when it is open without the remote
    debugging port, which is the one case where TARS would close the user's
    windows. Starting it when it's closed, or using it when it's already
    reachable, needs no confirmation.
    """
    if not _use_own_browser() or _port_open() or not _browser_running():
        return None
    return (
        f"To control {_browser_label()} I need to restart it. Your tabs will reopen. Restart it?"
    )


# Clicks that spend money, send something, or destroy something in a logged-in
# browser. A web page TARS reads can carry instructions aimed at it, so these
# get the user's OK. A keyword list is not airtight, but every other click
# stays instant, which is the point of an assistant.
_CONSEQUENTIAL_CLICK = re.compile(
    r"\b(buy|purchase|pay|checkout|check out|place order|order now|subscribe|donate|"
    r"send|post|publish|share|delete|remove|unsubscribe|transfer|withdraw|confirm|"
    r"submit|sign out|log out)\b",
    re.IGNORECASE,
)


def _click_risk(args: Dict[str, Any]) -> Optional[str]:
    restart = _restart_risk(args)
    if restart:
        return restart
    label = str(args.get("text", "")).strip()
    if _CONSEQUENTIAL_CLICK.search(label):
        return f"Click '{label}' in your browser?"
    return None


async def _close_browser() -> None:
    """Close the browser politely, then forcefully if it ignores us."""
    name = _exe_name()
    if IS_WIN:
        # Without /F, taskkill sends WM_CLOSE: the same as clicking the X, so
        # the browser saves its session.
        await asyncio.to_thread(
            subprocess.run, ["taskkill", "/IM", name], capture_output=True
        )
    for _ in range(16):  # up to ~8s
        if not _browser_running():
            return
        await asyncio.sleep(0.5)
    if IS_WIN:
        await asyncio.to_thread(
            subprocess.run, ["taskkill", "/F", "/IM", name], capture_output=True
        )
        await asyncio.sleep(1.0)


async def _start_with_debugging() -> None:
    if _port_open():
        return
    if _browser_running():
        await _close_browser()
    flags = 0
    if IS_WIN:
        # Detached, so the browser outlives the backend.
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [
            settings.BROWSER_EXECUTABLE,
            f"--remote-debugging-port={settings.BROWSER_DEBUG_PORT}",
            "--restore-last-session",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    for _ in range(30):  # up to ~15s
        if _port_open():
            return
        await asyncio.sleep(0.5)
    raise RuntimeError(
        f"{_browser_label()} started but its remote-control port "
        f"{settings.BROWSER_DEBUG_PORT} never opened."
    )


# --------------------------------------------------------------------------
# Session
# --------------------------------------------------------------------------
async def _ensure_context():
    """Connect to (or start) the browser and return its browser context."""
    global _playwright, _browser, _context

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        raise RuntimeError(_INSTALL_HINT)

    if _playwright is None:
        _playwright = await async_playwright().start()

    if _use_own_browser():
        if _browser is not None and _browser.is_connected():
            return _context
        await _start_with_debugging()
        _browser = await _playwright.chromium.connect_over_cdp(
            f"http://127.0.0.1:{settings.BROWSER_DEBUG_PORT}"
        )
        # The default context is the user's real profile.
        _context = _browser.contexts[0] if _browser.contexts else await _browser.new_context()
        return _context

    if _context is None:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            _context = await _playwright.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=False,          # the user should see what TARS is doing
                viewport={"width": 1280, "height": 800},
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception as e:
            raise RuntimeError(
                f"Could not start TARS's browser ({e}). Run: playwright install chromium"
            )
    return _context


def _usable(page) -> bool:
    return page is not None and not page.is_closed() and not page.url.startswith(
        ("devtools://", "chrome-extension://")
    )


async def _active_page():
    """The tab the user means: the one TARS last used if it's still in front,
    else whichever tab is focused or visible, else the newest."""
    global _last_page
    context = await _ensure_context()
    pages = [p for p in context.pages if _usable(p)]

    async def check(page, expr: str) -> bool:
        try:
            return bool(await page.evaluate(expr))
        except Exception:
            return False   # internal pages (new tab, settings) can't run scripts

    if _usable(_last_page) and await check(_last_page, "document.visibilityState === 'visible'"):
        return _last_page
    for expr in ("document.hasFocus()", "document.visibilityState === 'visible'"):
        for page in reversed(pages):
            if await check(page, expr):
                _last_page = page
                return page
    _last_page = pages[-1] if pages else await context.new_page()
    return _last_page


async def shutdown() -> None:
    """Called from the FastAPI lifespan shutdown hook.

    In your-browser mode we only disconnect: the browser is the user's and
    stays open. In fallback mode TARS owns the window, so it closes.
    """
    global _playwright, _browser, _context, _last_page
    try:
        if _context is not None and _browser is None:
            await _context.close()
        if _playwright is not None:
            await _playwright.stop()
    except Exception as e:
        logger.warning("Browser shutdown failed: %s", e)
    finally:
        _playwright = _browser = _context = _last_page = None


def _guard(fn):
    """Serialise browser access and turn Playwright faults into tool errors."""

    async def wrapper(*args, **kwargs):
        async with _lock:
            try:
                return await fn(*args, **kwargs)
            except RuntimeError as e:
                return {"status": "error", "message": str(e)}
            except Exception as e:
                return {"status": "error", "message": f"Browser action failed: {e}"}

    wrapper.__name__ = fn.__name__
    return wrapper


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
@tool(
    name="browser_open",
    description=(
        "Open a URL in a new tab of the user's browser (logged in as them) when the task "
        "needs clicking/typing/reading afterwards. Just showing a page: use open_website."
    ),
    parameters={
        "type": "object",
        "properties": {"url": {"type": "string", "description": "URL to open."}},
        "required": ["url"],
    },
    risk=_restart_risk,
)
@_guard
async def browser_open(url: str) -> Dict[str, Any]:
    global _last_page
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    context = await _ensure_context()
    # A new tab, so TARS never navigates away from whatever the user had open.
    page = await context.new_page()
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    await page.bring_to_front()
    await page.wait_for_timeout(1200)  # let client-rendered content settle
    _last_page = page
    text = (await page.inner_text("body"))[:4000]
    return {
        "status": "success",
        "url": page.url,
        "title": await page.title(),
        "content": text,
        "message": f"Opened {page.url}",
    }


@tool(
    name="browser_click",
    description="Click an element on the current browser tab, by its visible text.",
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Visible text to click."},
            "index": {"type": "integer", "description": "Nth match, default 0."},
        },
        "required": ["text"],
    },
    risk=_click_risk,
)
@_guard
async def browser_click(text: str, index: int = 0) -> Dict[str, Any]:
    page = await _active_page()

    # Try progressively looser strategies: an exact role match reads intent best,
    # a substring match catches the rest.
    candidates = [
        page.get_by_role("link", name=text),
        page.get_by_role("button", name=text),
        page.get_by_text(text),
    ]
    for locator in candidates:
        try:
            target = locator.nth(int(index or 0))
            if await target.count() == 0:
                continue
            await target.click(timeout=8000)
            await page.wait_for_timeout(1500)
            return {
                "status": "success",
                "url": page.url,
                "title": await page.title(),
                "content": (await page.inner_text("body"))[:3000],
                "message": f"Clicked '{text}'.",
            }
        except Exception:
            continue

    return {"status": "error", "message": f"Nothing matching '{text}' was clickable on this page."}


@tool(
    name="browser_type",
    description="Type into a field on the current browser tab.",
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Text to type."},
            "field": {"type": "string", "description": "Placeholder/label; omit for main input."},
            "submit": {"type": "boolean", "description": "Press Enter, default true."},
        },
        "required": ["text"],
    },
    risk=_restart_risk,
)
@_guard
async def browser_type(text: str, field: Optional[str] = None, submit: bool = True) -> Dict[str, Any]:
    page = await _active_page()

    locator = None
    if field:
        for candidate in (page.get_by_placeholder(field), page.get_by_label(field)):
            if await candidate.count() > 0:
                locator = candidate.first
                break
    if locator is None:
        # Fall back to the first visible text-ish input on the page.
        generic = page.locator(
            "input[type='search'], input[type='text'], textarea, [contenteditable='true']"
        )
        if await generic.count() == 0:
            return {"status": "error", "message": "No text input found on this page."}
        locator = generic.first

    await locator.click(timeout=8000)
    await locator.fill(text, timeout=8000)
    if submit:
        await locator.press("Enter")
        await page.wait_for_timeout(2000)

    return {
        "status": "success",
        "url": page.url,
        "content": (await page.inner_text("body"))[:3000],
        "message": f"Typed '{text}'" + (" and submitted." if submit else "."),
    }


@tool(
    name="browser_read",
    description="Read the text of the current browser tab.",
    parameters={"type": "object", "properties": {}, "required": []},
    risk=_restart_risk,
)
@_guard
async def browser_read() -> Dict[str, Any]:
    page = await _active_page()
    return {
        "status": "success",
        "url": page.url,
        "title": await page.title(),
        "content": (await page.inner_text("body"))[:6000],
        "message": f"Read {page.url}",
    }
