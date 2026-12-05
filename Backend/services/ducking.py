"""Turn the browser down while TARS talks ("ducking"), then put it back.

Windows only: each app playing sound has its own volume in the mixer, which
pycaw can read and set. Only web browsers are touched (YouTube and the like
drop to DUCK_TO of their own level); Discord calls, Spotify and games are
left alone.

The overlay refreshes the duck every few seconds while it wants it. If those
refreshes stop (the overlay crashed, the backend lost track), the volumes come
back on their own after STALE_AFTER seconds, so music is never left quiet.
"""
import asyncio
import json
import logging
import os
import sys
import time
from typing import Dict

logger = logging.getLogger(__name__)

DUCK_TO = 0.2          # fraction of each app's own volume while TARS talks
STALE_AFTER = 30.0     # seconds without a refresh before volumes come back
_BROWSERS = {
    "samsunginternet.exe", "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
    "opera.exe", "vivaldi.exe", "arc.exe", "iexplore.exe",
}


def _browser_names():
    """The known browsers, plus whatever BROWSER_EXECUTABLE in .env points at."""
    names = set(_BROWSERS)
    try:
        from config import settings

        exe = os.path.basename(getattr(settings, "BROWSER_EXECUTABLE", "") or "").lower()
        if exe:
            names.add(exe)
    except Exception:
        pass
    return names


# The volumes to restore, also kept on disk: if TARS is killed while the
# browser is turned down, the next start puts it back (restore_leftover).
_STATE = os.path.join(os.path.expanduser("~"), ".tars", "ducked.json")
_saved: Dict[int, float] = {}   # pid -> volume before ducking
_last_refresh = 0.0
_watchdog: "asyncio.Task | None" = None
_lock = asyncio.Lock()


def _sessions():
    from pycaw.pycaw import AudioUtilities

    browsers = _browser_names()
    for s in AudioUtilities.GetAllSessions():
        proc = s.Process
        if proc is None or proc.pid == os.getpid():
            continue
        try:
            name = proc.name().lower()
        except Exception:  # the process exited between listing and asking
            continue
        if name not in browsers:
            continue
        yield proc.pid, s.SimpleAudioVolume


def _com(fn):
    """Run fn on this (worker) thread with COM initialised: COM is per-thread."""
    import comtypes

    comtypes.CoInitialize()
    try:
        return fn()
    finally:
        comtypes.CoUninitialize()


def _write_state() -> None:
    try:
        if _saved:
            os.makedirs(os.path.dirname(_STATE), exist_ok=True)
            with open(_STATE, "w", encoding="utf-8") as f:
                json.dump({str(k): v for k, v in _saved.items()}, f)
        elif os.path.exists(_STATE):
            os.remove(_STATE)
    except OSError as e:
        logger.debug("duck state: %s", e)


def _duck_now() -> int:
    """Lower the browser, including a window that started playing since the
    last call."""
    count = 0
    before = dict(_saved)
    for pid, vol in _sessions():
        try:
            if pid not in _saved:
                _saved[pid] = vol.GetMasterVolume()
            vol.SetMasterVolume(_saved[pid] * DUCK_TO, None)
            count += 1
        except Exception as e:
            logger.debug("duck: pid %s: %s", pid, e)
    if _saved != before:
        _write_state()
    return count


def _restore_now() -> None:
    if not _saved:
        return
    for pid, vol in _sessions():
        if pid in _saved:
            try:
                vol.SetMasterVolume(_saved[pid], None)
            except Exception as e:
                logger.debug("restore: pid %s: %s", pid, e)
    _saved.clear()
    _write_state()


def _restore_leftover() -> None:
    try:
        with open(_STATE, encoding="utf-8") as f:
            _saved.update({int(k): float(v) for k, v in json.load(f).items()})
    except (OSError, ValueError):
        return
    logger.info("Restoring browser volume left turned down by the last run")
    _restore_now()


async def restore_leftover() -> None:
    """At startup: undo a duck the previous run never got to restore."""
    if sys.platform == "win32" and os.path.exists(_STATE):
        try:
            await asyncio.to_thread(_com, _restore_leftover)
        except Exception as e:
            logger.warning("Volume restore failed: %s", e)


async def _watch() -> None:
    global _watchdog
    try:
        while _saved:
            await asyncio.sleep(5)
            if _saved and time.monotonic() - _last_refresh > STALE_AFTER:
                logger.info("Ducking went stale; restoring app volumes")
                await set_ducked(False)
    finally:
        _watchdog = None


async def set_ducked(on: bool) -> Dict[str, object]:
    global _last_refresh, _watchdog
    if sys.platform != "win32":
        return {"status": "unsupported"}
    async with _lock:
        try:
            if on:
                _last_refresh = time.monotonic()
                count = await asyncio.to_thread(_com, _duck_now)
                if _watchdog is None:
                    _watchdog = asyncio.create_task(_watch())
                return {"status": "ok", "ducked": count}
            await asyncio.to_thread(_com, _restore_now)
            return {"status": "ok", "ducked": 0}
        except ImportError:
            return {"status": "unsupported"}
        except Exception as e:  # never let volume trouble break a reply
            logger.warning("Ducking failed: %s", e)
            return {"status": "error", "message": str(e)}
