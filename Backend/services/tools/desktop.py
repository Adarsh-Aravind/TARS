"""Window and keyboard control, with no extra packages and nothing that hooks
or logs the keyboard:

  Windows  user32 directly (ctypes)
  macOS    System Events through osascript (needs the Accessibility
           permission, which macOS asks for the first time)

  window_control  list / focus / minimize / maximize / restore / close windows
  press_keys      type text into the focused window, or press a shortcut

Closing a window and a few system shortcuts ask the user first: a model
steered by a web page must not be able to shut apps or open a Run box
silently.
"""
import asyncio
import ctypes
import json
import sys
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional

from ..macos import explain, run_jxa
from .registry import tool

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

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


# ---------------------------------------------------------------------------
# macOS windows (System Events)
# ---------------------------------------------------------------------------
# The overlay itself, in an installed copy and when run from the repo.
_OWN_APPS = {"TARS", "Electron"}

# Windows of visible apps, frontmost app first. If none could be read and
# there was an error (no Accessibility permission), that error is raised so
# the user hears what to do instead of "no windows".
_MAC_LIST = r"""
function run(argv) {
  const se = Application('System Events');
  const procs = se.applicationProcesses.whose({backgroundOnly: false})();
  const out = []; let err = null;
  const front = procs.filter(p => { try { return p.frontmost(); } catch (e) { return false; } });
  for (const p of front.concat(procs.filter(p => !front.includes(p)))) {
    let name, wins;
    try { name = p.name(); wins = p.windows(); } catch (e) { err = err || e; continue; }
    wins.forEach((w, i) => {
      let title = '', min = false;
      try { title = w.name() || ''; } catch (e) {}
      try { min = w.attributes.byName('AXMinimized').value(); } catch (e) {}
      out.push({app: name, index: i + 1, title: title, minimized: !!min});
    });
  }
  if (!out.length && err) throw err;
  return JSON.stringify(out);
}
"""

_MAC_ACT = r"""
function run(argv) {
  const a = JSON.parse(argv[0]);
  const se = Application('System Events');
  if (a.action === 'show_desktop') {
    se.applicationProcesses.whose({visible: true, backgroundOnly: false})().forEach(p => {
      const n = p.name();
      if (n !== 'Finder' && !a.keep.includes(n)) { try { p.visible = false; } catch (e) {} }
    });
    return 'ok';
  }
  const p = se.applicationProcesses.byName(a.app);
  const w = p.windows[a.index - 1];
  const unminimize = () => { try { w.attributes.byName('AXMinimized').value = false; } catch (e) {} };
  const raise = () => { p.frontmost = true; try { w.actions.byName('AXRaise').perform(); } catch (e) {} };
  if (a.action === 'focus') { unminimize(); raise(); }
  else if (a.action === 'restore') { unminimize(); }
  else if (a.action === 'minimize') { w.attributes.byName('AXMinimized').value = true; }
  else if (a.action === 'maximize') {
    // Fill the screen around the menu bar and Dock (what Windows calls maximize;
    // the green button would make a separate full-screen Space instead).
    ObjC.import('AppKit');
    const s = $.NSScreen.mainScreen, f = s.visibleFrame, full = s.frame;
    unminimize(); raise();
    w.position = [f.origin.x, full.size.height - f.origin.y - f.size.height];
    w.size = [f.size.width, f.size.height];
  } else if (a.action === 'close') {
    // A polite close, same as clicking the red button: the app can still ask to save.
    const b = w.buttons.whose({subrole: 'AXCloseButton'})();
    if (b.length) b[0].click();
    else { raise(); se.keystroke('w', {using: 'command down'}); }
  }
  return 'ok';
}
"""


def _mac_windows() -> List[Dict[str, Any]]:
    ok, out = run_jxa(_MAC_LIST, timeout=15)
    if not ok:
        raise RuntimeError(explain(out))
    return [w for w in json.loads(out or "[]")
            if w["app"] not in _OWN_APPS and w["title"].lower() not in _OWN_TITLES - {""}]


def _mac_find(query: str) -> Optional[Dict[str, Any]]:
    q = (query or "").lower().strip()
    if not q:
        return None
    wins = _mac_windows()
    for test in (
        lambda w: w["app"].lower() == q,
        lambda w: q in w["title"].lower(),
        lambda w: q in w["app"].lower(),
        lambda w: all(part in (w["title"] + " " + w["app"]).lower() for part in q.split()),
    ):
        for w in wins:
            if test(w):
                return w
    return None


def _mac_window_control(action: str, window: str) -> Dict[str, Any]:
    try:
        if action == "list":
            return {"status": "success",
                    "windows": [f"{w['app']}: {w['title']}" + (" (minimized)" if w["minimized"] else "")
                                for w in _mac_windows()][:25]}
        if action == "show_desktop":
            ok, out = run_jxa(_MAC_ACT, {"action": action, "keep": sorted(_OWN_APPS)})
            if not ok:
                return {"status": "error", "message": explain(out)}
            return {"status": "success", "message": "Showing the desktop."}
        w = _mac_find(window)
    except RuntimeError as e:
        return {"status": "error", "message": str(e)}
    if not w:
        return {"status": "error", "message": f"No open window matches '{window}'."}
    if action not in ("focus", "minimize", "maximize", "restore", "close"):
        return {"status": "error", "message": f"Unknown action '{action}'."}
    ok, out = run_jxa(_MAC_ACT, {"action": action, "app": w["app"], "index": w["index"]})
    if not ok:
        return {"status": "error", "message": explain(out)}
    return {"status": "success", "message": f"{action.capitalize()}: {w['title'] or w['app']}"}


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
    action = action.lower()
    if IS_MAC:
        return await asyncio.to_thread(_mac_window_control, action, window)
    if not IS_WIN:
        return {"status": "error", "message": "Window control works on Windows and macOS only."}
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


# Key names as written in a shortcut, mapped to one spelling each. "meta" is
# the Windows key on a PC and Command on a Mac (the same physical key).
_ALIASES = {
    "control": "ctrl", "option": "alt", "opt": "alt", "cmd": "meta", "command": "meta",
    "win": "meta", "windows": "meta", "super": "meta", "return": "enter", "escape": "esc",
    "del": "delete", "pgup": "pageup", "pgdn": "pagedown",
}


def _norm(key: str) -> str:
    key = key.lower().strip()
    return _ALIASES.get(key, key)


_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "meta": 0x5B,
    "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "capslock": 0x14,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}
# Shortcuts that act on the whole system: the user confirms these first.
_RISKY_COMBOS = [
    # Windows: Run box, power menu, close app, Task Manager, lock, security screen
    {"meta", "r"}, {"meta", "x"}, {"alt", "f4"}, {"ctrl", "shift", "esc"}, {"meta", "l"},
    {"ctrl", "alt", "delete"},
    # macOS: quit app, Force Quit, lock screen, log out
    {"meta", "q"}, {"meta", "alt", "esc"}, {"ctrl", "meta", "q"}, {"meta", "shift", "q"},
]


def _vk(key: str) -> Optional[int]:
    key = _norm(key)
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
        parts = {_norm(p) for p in combo.split("+") if p.strip()}
        if any(r <= parts for r in _RISKY_COMBOS):
            return f"Press {combo.strip()}?"
    return None


# --- macOS keyboard (System Events) -------------------------------------------
_MAC_MODS = {"ctrl": "control down", "shift": "shift down", "alt": "option down", "meta": "command down"}
_MAC_CODES = {  # virtual key codes
    "enter": 36, "tab": 48, "space": 49, "backspace": 51, "esc": 53, "delete": 117,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}

_MAC_KEYS = r"""
function run(argv) {
  const ops = JSON.parse(argv[0]);
  const se = Application('System Events');
  for (const op of ops) {
    const using = op.mods && op.mods.length ? {using: op.mods} : {};
    if (op.text !== undefined) {
      const lines = op.text.split('\n');
      lines.forEach((line, i) => { if (line) se.keystroke(line); if (i < lines.length - 1) se.keyCode(36); });
    } else if (op.code !== undefined) {
      se.keyCode(op.code, using);
    } else {
      se.keystroke(op.char, using);
    }
    delay(0.05);
  }
  return 'ok';
}
"""


def _mac_combo(combo: str) -> Dict[str, Any]:
    parts = [_norm(p) for p in combo.split("+") if p.strip()]
    mods = [_MAC_MODS[p] for p in parts if p in _MAC_MODS]
    keys = [p for p in parts if p not in _MAC_MODS]
    if len(keys) != 1:
        raise ValueError(f"Can't press '{combo}': name one key, with any of cmd, ctrl, alt/option, shift.")
    key = keys[0]
    if key in _MAC_CODES:
        return {"code": _MAC_CODES[key], "mods": mods}
    if len(key) == 1:
        return {"char": key, "mods": mods}
    raise ValueError(f"Unknown key in {combo}")


def _mac_press(text: str, keys: str) -> Dict[str, Any]:
    ops, done = [], []
    try:
        if text:
            ops.append({"text": text[:2000]})
            done.append(f"typed {len(text)} characters")
        for combo in [c.strip() for c in keys.split(",") if c.strip()][:20]:
            ops.append(_mac_combo(combo))
            done.append(combo)
    except ValueError as e:
        return {"status": "error", "message": str(e)}
    ok, out = run_jxa(_MAC_KEYS, ops, timeout=30)
    if not ok:
        return {"status": "error", "message": explain(out)}
    return {"status": "success", "message": "Done: " + ", ".join(done)}


_SHORTCUT_EXAMPLES = (
    "keys='cmd+c', 'cmd+tab', 'enter', 'cmd+w,cmd+w'" if IS_MAC
    else "keys='ctrl+c', 'alt+tab', 'enter', 'ctrl+w,ctrl+w'"
)


@tool(
    name="press_keys",
    description=(
        "Type text into the window the user is in, and/or press shortcuts there: "
        f"{_SHORTCUT_EXAMPLES} (comma = one after another). "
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
    if not text and not keys:
        return {"status": "error", "message": "Nothing to type or press."}
    if IS_MAC:
        return await asyncio.to_thread(_mac_press, text, keys)
    if not IS_WIN:
        return {"status": "error", "message": "Keyboard control works on Windows and macOS only."}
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
