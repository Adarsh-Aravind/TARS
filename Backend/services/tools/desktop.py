"""Window and keyboard control on Windows, through user32 directly (ctypes):
no extra packages, and nothing that hooks or logs the keyboard.

  window_control  list / focus / minimize / maximize / restore / close windows
  press_keys      type text into the focused window, or press a shortcut

Closing a window and a few system shortcuts ask the user first: a model
steered by a web page must not be able to shut apps or open a Run box
silently.
"""
import asyncio
import ctypes
import sys
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional

from .registry import tool

IS_WIN = sys.platform == "win32"

if IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")

# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
WM_CLOSE = 0x0010
DWMWA_CLOAKED = 14
_OWN_TITLES = {"tars", ""}  # the overlay itself


def _windows() -> List[Dict[str, Any]]:
    """Top-level windows a person would see in Alt+Tab."""
    import psutil

    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # 4 = GW_OWNER
            return True
        cloaked = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:  # on another virtual desktop, or a suspended Store app
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title.lower() in _OWN_TITLES or title in ("Program Manager", "Windows Input Experience"):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            app = psutil.Process(pid.value).name().rsplit(".", 1)[0]
        except Exception:
            app = ""
        found.append({"hwnd": hwnd, "title": title, "app": app,
                      "minimized": bool(user32.IsIconic(hwnd))})
        return True

    user32.EnumWindows(each, 0)
    return found


def _find(query: str) -> Optional[Dict[str, Any]]:
    q = (query or "").lower().strip()
    if not q:
        return None
    wins = _windows()
    for test in (
        lambda w: w["app"].lower() == q,
        lambda w: q in w["title"].lower(),
        lambda w: q in w["app"].lower(),
        lambda w: all(part in (w["title"] + " " + w["app"]).lower() for part in q.split()),
    ):
        for w in wins:  # EnumWindows lists front to back: most recent first
            if test(w):
                return w
    return None


def _focus(hwnd) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    # Windows only lets the foreground app hand focus away. A tap of Alt
    # counts as user input and lifts that lock for this call.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    ok = bool(user32.SetForegroundWindow(hwnd))
    user32.BringWindowToTop(hwnd)
    return ok


def _close_risk(args: Dict[str, Any]) -> Optional[str]:
    if str(args.get("action", "")).lower() == "close":
        return f"Close the window '{args.get('window', '')}'? Unsaved work in it may be lost."
    return None


@tool(
    name="window_control",
    description=(
        "Manage open windows: list them, or focus (switch to), minimize, maximize, "
        "restore or close one by app name or title ('switch to discord', 'minimize "
        "spotify', 'close notepad'). show_desktop minimizes everything."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string",
                       "enum": ["list", "focus", "minimize", "maximize", "restore", "close", "show_desktop"]},
            "window": {"type": "string", "description": "App name or words from the title."},
        },
        "required": ["action"],
    },
    risk=_close_risk,
)
async def window_control(action: str, window: str = "") -> Dict[str, Any]:
    if not IS_WIN:
        return {"status": "error", "message": "Window control is Windows-only for now."}
    action = action.lower()
    if action == "list":
        wins = await asyncio.to_thread(_windows)
        return {"status": "success",
                "windows": [f"{w['app']}: {w['title']}" + (" (minimized)" if w["minimized"] else "")
                            for w in wins][:25]}
    if action == "show_desktop":
        await _keys(["win", "d"])
        return {"status": "success", "message": "Showing the desktop."}
    w = await asyncio.to_thread(_find, window)
    if not w:
        return {"status": "error", "message": f"No open window matches '{window}'."}
    hwnd, name = w["hwnd"], w["title"] or w["app"]
    if action == "focus":
        _focus(hwnd)
    elif action == "minimize":
        user32.ShowWindow(hwnd, SW_MINIMIZE)
    elif action == "maximize":
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
        _focus(hwnd)
    elif action == "restore":
        user32.ShowWindow(hwnd, SW_RESTORE)
    elif action == "close":
        # A polite close: the app can still ask to save, same as clicking X.
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    else:
        return {"status": "error", "message": f"Unknown action '{action}'."}
    return {"status": "success", "message": f"{action.capitalize()}: {name}"}


# ---------------------------------------------------------------------------
# Keyboard
# ---------------------------------------------------------------------------
INPUT_KEYBOARD, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 1, 0x0002, 0x0004


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        # Sized for the largest member (MOUSEINPUT), as SendInput requires.
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


_VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "capslock": 0x14,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
# Shortcuts that act on the whole system: the user confirms these first.
_RISKY_COMBOS = [{"win", "r"}, {"win", "x"}, {"alt", "f4"}, {"ctrl", "shift", "esc"},
                 {"win", "l"}, {"ctrl", "alt", "delete"}, {"ctrl", "alt", "del"}]


def _vk(key: str) -> Optional[int]:
    key = key.lower().strip()
    if key in _VK:
        return _VK[key]
    if len(key) == 1 and key.isalnum():
        return ord(key.upper())
    if len(key) == 1:
        res = user32.VkKeyScanW(ord(key))
        return res & 0xFF if res != -1 else None
    return None


def _send(inputs: List[_INPUT]) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))


def _key_input(vk: int, up: bool) -> _INPUT:
    i = _INPUT(type=INPUT_KEYBOARD)
    i.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=0)
    return i


async def _keys(parts: List[str]) -> None:
    vks = [_vk(p) for p in parts]
    if None in vks:
        raise ValueError(f"Unknown key in {'+'.join(parts)}")
    _send([_key_input(v, False) for v in vks] + [_key_input(v, True) for v in reversed(vks)])
    await asyncio.sleep(0.05)


async def _type(text: str) -> None:
    for ch in text:
        if ch == "\n":
            await _keys(["enter"])
            continue
        down = _INPUT(type=INPUT_KEYBOARD)
        down.ki = _KEYBDINPUT(wVk=0, wScan=ord(ch), dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
        up = _INPUT(type=INPUT_KEYBOARD)
        up.ki = _KEYBDINPUT(wVk=0, wScan=ord(ch), dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                            time=0, dwExtraInfo=0)
        _send([down, up])
        await asyncio.sleep(0.004)


def _keys_risk(args: Dict[str, Any]) -> Optional[str]:
    for combo in str(args.get("keys", "")).lower().split(","):
        parts = {p.strip() for p in combo.split("+")}
        if any(r <= parts for r in _RISKY_COMBOS):
            return f"Press {combo.strip()}?"
    return None


@tool(
    name="press_keys",
    description=(
        "Type text into the window the user is in, and/or press shortcuts there: "
        "keys='ctrl+c', 'alt+tab', 'enter', 'ctrl+w,ctrl+w' (comma = one after another). "
        "Switch to the right window with window_control first if needed."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Text to type."},
            "keys": {"type": "string", "description": "Shortcut(s) to press after typing."},
        },
    },
    risk=_keys_risk,
)
async def press_keys(text: str = "", keys: str = "") -> Dict[str, Any]:
    if not IS_WIN:
        return {"status": "error", "message": "Keyboard control is Windows-only for now."}
    if not text and not keys:
        return {"status": "error", "message": "Nothing to type or press."}
    done = []
    try:
        if text:
            await _type(text[:2000])
            done.append(f"typed {len(text)} characters")
        for combo in [c.strip() for c in keys.split(",") if c.strip()][:20]:
            await _keys([p for p in combo.split("+") if p])
            done.append(combo)
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    return {"status": "success", "message": "Done: " + ", ".join(done)}
