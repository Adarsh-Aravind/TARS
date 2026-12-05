"""Launching applications and opening web destinations.

Two distinct tools, and the split matters:

  launch_app   — native applications, resolved per-platform.
  open_website — URLs in the *user's own default browser*, with deep-link
                 intents so "open youtube and search lofi" is one call that
                 lands on the results page, not the homepage.

Deep links are how we satisfy most "open X and do Y" requests without driving a
browser at all. Playwright (browser.py) is the fallback for the cases that
genuinely need clicking.
"""
import asyncio
import json
import os
import re
import shutil
import sys
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .registry import tool

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# --------------------------------------------------------------------------
# Native application resolution
# --------------------------------------------------------------------------
# Spoken names -> what each platform actually calls the thing. Keys are
# lowercase and matched after normalisation.
_APP_ALIASES = {
    "win32": {
        "file explorer": "explorer", "explorer": "explorer", "finder": "explorer",
        "files": "explorer", "calculator": "calc", "calc": "calc",
        "notepad": "notepad", "text editor": "notepad",
        "terminal": "wt", "command prompt": "cmd", "cmd": "cmd",
        "powershell": "powershell", "task manager": "taskmgr",
        "settings": "ms-settings:", "control panel": "control",
        "paint": "mspaint", "snipping tool": "snippingtool",
        "vs code": "code", "vscode": "code", "code": "code",
        "spotify": "spotify", "discord": "discord", "steam": "steam",
        "chrome": "chrome", "edge": "msedge", "firefox": "firefox",
    },
    "darwin": {
        "file explorer": "Finder", "explorer": "Finder", "finder": "Finder",
        "files": "Finder", "calculator": "Calculator", "calc": "Calculator",
        "notepad": "TextEdit", "text editor": "TextEdit", "notes": "Notes",
        "terminal": "Terminal", "iterm": "iTerm",
        "task manager": "Activity Monitor", "activity monitor": "Activity Monitor",
        "settings": "System Settings", "system preferences": "System Settings",
        "preview": "Preview", "mail": "Mail", "messages": "Messages",
        "vs code": "Visual Studio Code", "vscode": "Visual Studio Code",
        "code": "Visual Studio Code",
        "spotify": "Spotify", "discord": "Discord", "steam": "Steam",
        "chrome": "Google Chrome", "safari": "Safari", "firefox": "Firefox",
    },
    "linux": {
        "file explorer": "xdg-open", "explorer": "xdg-open", "files": "nautilus",
        "calculator": "gnome-calculator", "calc": "gnome-calculator",
        "notepad": "gedit", "text editor": "gedit",
        "terminal": "x-terminal-emulator",
        "task manager": "gnome-system-monitor",
        "settings": "gnome-control-center",
        "vs code": "code", "vscode": "code", "code": "code",
        "chrome": "google-chrome", "firefox": "firefox",
    },
}


def _platform_key() -> str:
    if IS_WIN:
        return "win32"
    if IS_MAC:
        return "darwin"
    return "linux"


def _resolve_app(name: str) -> str:
    table = _APP_ALIASES[_platform_key()]
    key = re.sub(r"\s+", " ", name.lower().strip())
    return table.get(key, name.strip())


# --------------------------------------------------------------------------
# Windows: every installed app and game
# --------------------------------------------------------------------------
# os.startfile("steam") only finds programs on PATH or registered under App
# Paths, which most installed apps (Steam, the Epic Games Launcher, games) are
# not. So launch_app looks the spoken name up in an index of everything the
# user could start themselves:
#   - the Start menu (desktop and Store apps alike), launched through
#     `explorer shell:AppsFolder\<AppID>`
#   - shortcuts on the desktop
#   - every installed Steam game (steam://rungameid/<id>) and Epic game
#   - programs registered under App Paths
# Built on first use and rebuilt when a name isn't found (it may be new).
_app_index: Optional[List[Tuple[str, str, str, int]]] = None   # name, kind, target, source
# Entries nobody means by "open X".
_JUNK_ENTRY = re.compile(
    r"\b(uninstall|uninstaller|readme|release notes|documentation|help|support|"
    r"redistributables?|steamworks common|steam linux runtime|proton)\b"
)


async def _start_menu_apps() -> List[Tuple[str, str, str, int]]:
    proc = await asyncio.create_subprocess_exec(
        "powershell", "-NoProfile", "-NonInteractive", "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    data = json.loads(out.decode("utf-8", errors="replace") or "[]")
    if isinstance(data, dict):
        data = [data]
    apps = []
    for d in data:
        name, app_id = d.get("Name") or "", d.get("AppID") or ""
        # Web links pinned to the menu are pages, not apps.
        if name and app_id and not app_id.lower().startswith(("http://", "https://")):
            apps.append((name, "shell", app_id, 0))
    return apps


def _desktop_shortcuts() -> List[Tuple[str, str, str, int]]:
    home = os.path.expanduser("~")
    folders = [
        os.path.join(home, "Desktop"),
        os.path.join(home, "OneDrive", "Desktop"),
        os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
    ]
    found = []
    for folder in folders:
        try:
            for entry in os.scandir(folder):
                stem, ext = os.path.splitext(entry.name)
                if ext.lower() in (".lnk", ".url"):
                    found.append((stem, "open", entry.path, 1))
        except OSError:
            continue
    return found


def _steam_games() -> List[Tuple[str, str, str, int]]:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = winreg.QueryValueEx(key, "SteamPath")[0]
    except OSError:
        return []
    libraries = {os.path.normpath(steam)}
    try:
        with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), encoding="utf-8") as f:
            for path in re.findall(r'"path"\s+"([^"]+)"', f.read()):
                libraries.add(os.path.normpath(path.replace("\\\\", "\\")))
    except OSError:
        pass
    games = []
    for lib in libraries:
        apps_dir = os.path.join(lib, "steamapps")
        try:
            manifests = [e.path for e in os.scandir(apps_dir)
                         if e.name.startswith("appmanifest_") and e.name.endswith(".acf")]
        except OSError:
            continue
        for manifest in manifests:
            try:
                with open(manifest, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            app_id = re.search(r'"appid"\s+"(\d+)"', text)
            name = re.search(r'"name"\s+"([^"]+)"', text)
            if app_id and name:
                games.append((name.group(1), "open", f"steam://rungameid/{app_id.group(1)}", 2))
    return games


def _epic_games() -> List[Tuple[str, str, str, int]]:
    folder = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                          "Epic", "EpicGamesLauncher", "Data", "Manifests")
    games = []
    try:
        items = [e.path for e in os.scandir(folder) if e.name.endswith(".item")]
    except OSError:
        return games
    for item in items:
        try:
            with open(item, encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        name, app = m.get("DisplayName"), m.get("AppName")
        if name and app:
            ident = urllib.parse.quote(
                f"{m.get('CatalogNamespace', '')}:{m.get('CatalogItemId', '')}:{app}", safe="")
            games.append((name, "open",
                          f"com.epicgames.launcher://apps/{ident}?action=launch&silent=true", 2))
    return games


def _app_paths() -> List[Tuple[str, str, str, int]]:
    import winreg

    found = []
    sub = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, sub) as key:
                for i in range(winreg.QueryInfoKey(key)[0]):
                    exe = winreg.EnumKey(key, i)
                    if exe.lower().endswith(".exe"):
                        found.append((exe[:-4], "open", exe, 3))
        except OSError:
            continue
    return found


def _local_apps() -> List[Tuple[str, str, str, int]]:
    apps: List[Tuple[str, str, str, int]] = []
    for source in (_desktop_shortcuts, _steam_games, _epic_games, _app_paths):
        try:
            apps.extend(source())
        except Exception:  # one unreadable source must not hide the others
            continue
    return apps


async def _build_app_index() -> List[Tuple[str, str, str, int]]:
    try:
        start = await _start_menu_apps()
    except (OSError, asyncio.TimeoutError, ValueError):
        start = []
    return start + await asyncio.to_thread(_local_apps)


# Spoken names that differ from the Start-menu name.
_WIN_NICKNAMES = {
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "samsung internet": "samsung browser", "browser": "samsung browser",
    "edge": "microsoft edge", "word": "word", "excel": "excel",
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _match_app(query: str, apps) -> Optional[Tuple[str, str, str, int]]:
    """Best entry for a spoken name: exact, then 'starts with' ("epic games" ->
    Epic Games Launcher), then all words present, then contained. Ties go to
    the shorter name (Steam over Steam Support Center), then the Start menu."""
    q = _norm(query)
    if not q:
        return None
    q_joined, q_words = q.replace(" ", ""), q.split()
    best = None
    for entry in apps:
        n = _norm(entry[0])
        if not n or (_JUNK_ENTRY.search(n) and not _JUNK_ENTRY.search(q)):
            continue
        n_joined, n_words = n.replace(" ", ""), n.split()
        if n_joined == q_joined:
            score = 0
        elif n_joined.startswith(q_joined):
            score = 1
        elif all(w in n_words for w in q_words):
            score = 2
        elif len(q_joined) >= 4 and q_joined in n_joined:
            score = 3
        else:
            continue
        cand = (score, len(n), entry[3], entry)
        if best is None or cand[:3] < best[:3]:
            best = cand
    return best[3] if best else None


async def _find_app(name: str) -> Optional[Tuple[str, str, str, int]]:
    global _app_index
    for rebuild in (False, True):
        if _app_index is None or rebuild:
            _app_index = await _build_app_index()
        hit = _match_app(name, _app_index)
        if hit:
            return hit
        # Not in the index yet: it may have been installed since it was built.
    return None


async def _launch_entry(kind: str, target: str) -> None:
    if kind == "shell":
        # explorer exits with 1 even on success, so its exit code says nothing.
        # But it must be waited for: asyncio kills a child that is still
        # running when its handle is cleaned up, before it has started the app.
        proc = await asyncio.create_subprocess_exec(
            "explorer.exe", "shell:AppsFolder\\" + target,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass  # still handing off; leave it be
    else:
        await asyncio.to_thread(os.startfile, target)


# File types that run code when handed to the OS opener.
_EXECUTABLE_EXT_RE = re.compile(
    r"\.(exe|com|bat|cmd|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|msi|msp|scr|lnk|url|hta|"
    r"cpl|jar|reg|app|sh|command|py|pyw)$",
    re.IGNORECASE,
)


def _launch_risk(args: Dict[str, Any]) -> Optional[str]:
    """Confirm anything that isn't a plain app name.

    On Windows `os.startfile` runs whatever path it's given, so without this a
    model steered by a malicious web page could launch a downloaded .exe in
    one silent call. Everyday names ("spotify", "calculator") still run
    instantly; paths, executable files and URLs ask first.
    """
    resolved = _resolve_app(str(args.get("app_name", "")))
    if re.search(r"[\\/]", resolved) or "://" in resolved or _EXECUTABLE_EXT_RE.search(resolved):
        return f"Run {resolved}?"
    return None


# --------------------------------------------------------------------------
# Web deep links
# --------------------------------------------------------------------------
# site -> (base_url_when_no_query, search_url_template). {q} is URL-encoded.
_SITES = {
    "youtube": ("https://www.youtube.com", "https://www.youtube.com/results?search_query={q}"),
    "google": ("https://www.google.com", "https://www.google.com/search?q={q}"),
    "maps": ("https://maps.google.com", "https://www.google.com/maps/search/{q}"),
    "gmail": ("https://mail.google.com", "https://mail.google.com/mail/u/0/#search/{q}"),
    "drive": ("https://drive.google.com", "https://drive.google.com/drive/search?q={q}"),
    "github": ("https://github.com", "https://github.com/search?q={q}"),
    "spotify": ("https://open.spotify.com", "https://open.spotify.com/search/{q}"),
    "wikipedia": ("https://www.wikipedia.org", "https://en.wikipedia.org/w/index.php?search={q}"),
    "amazon": ("https://www.amazon.com", "https://www.amazon.com/s?k={q}"),
    "reddit": ("https://www.reddit.com", "https://www.reddit.com/search/?q={q}"),
    "x": ("https://x.com", "https://x.com/search?q={q}"),
    "twitter": ("https://x.com", "https://x.com/search?q={q}"),
    "linkedin": ("https://www.linkedin.com", "https://www.linkedin.com/search/results/all/?keywords={q}"),
    "stackoverflow": ("https://stackoverflow.com", "https://stackoverflow.com/search?q={q}"),
    "netflix": ("https://www.netflix.com", "https://www.netflix.com/search?q={q}"),
    "chatgpt": ("https://chat.openai.com", "https://chat.openai.com/?q={q}"),
    "claude": ("https://claude.ai", "https://claude.ai/new?q={q}"),
    "translate": ("https://translate.google.com", "https://translate.google.com/?text={q}"),
    "news": ("https://news.google.com", "https://news.google.com/search?q={q}"),
}


def _build_url(site: Optional[str], query: Optional[str], url: Optional[str]) -> Optional[str]:
    if url:
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
            url = "https://" + url
        return url
    if not site:
        return None
    key = site.lower().strip()
    if key not in _SITES:
        # Unknown site name — treat it as a bare domain.
        base = "https://" + key if "." in key else None
        if base and query:
            return f"https://www.google.com/search?q={urllib.parse.quote_plus(key + ' ' + query)}"
        return base
    home, search = _SITES[key]
    if query:
        return search.format(q=urllib.parse.quote_plus(query))
    return home


async def _open_native(target: str) -> None:
    """Hand a URL or app name to the OS's default opener."""
    if IS_WIN:
        await asyncio.to_thread(os.startfile, target)
    elif IS_MAC:
        proc = await asyncio.create_subprocess_exec(
            "open", target,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()
    else:
        proc = await asyncio.create_subprocess_exec(
            "xdg-open", target,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()


@tool(
    name="launch_app",
    description=(
        "Open any installed desktop app or game by its everyday name (steam, epic "
        "games, spotify, calculator, vs code, a game's title). For web pages use "
        "open_website."
    ),
    parameters={
        "type": "object",
        "properties": {
            "app_name": {"type": "string", "description": "e.g. 'calculator'."}
        },
        "required": ["app_name"],
    },
    risk=_launch_risk,
)
async def launch_app(app_name: str) -> Dict[str, Any]:
    resolved = _resolve_app(app_name)

    # Reject shell metacharacters — this value reaches the OS opener.
    if re.search(r"[;&|`$<>\n\r]", resolved):
        return {"status": "error", "message": f"Refusing unsafe app name: {app_name}"}

    try:
        if IS_MAC:
            proc = await asyncio.create_subprocess_exec(
                "open", "-a", resolved,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                return {
                    "status": "error",
                    "message": f"macOS could not open '{resolved}': "
                               f"{stderr.decode(errors='replace').strip()}",
                }
            return {"status": "success", "message": f"Opened {resolved}"}

        if IS_WIN:
            hit = await _find_app(app_name)
            if not hit:
                # A nickname: "vs code" is listed as Visual Studio Code.
                nick = _WIN_NICKNAMES.get(_norm(app_name))
                if nick:
                    hit = await _find_app(nick)
            if hit:
                await _launch_entry(hit[1], hit[2])
                return {"status": "success", "message": f"Opened {hit[0]}"}
            await _open_native(resolved)
            return {"status": "success", "message": f"Opened {resolved}"}

        # Linux: prefer the real binary, fall back to the desktop opener.
        if shutil.which(resolved):
            await asyncio.create_subprocess_exec(
                resolved,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            return {"status": "success", "message": f"Opened {resolved}"}
        await _open_native(resolved)
        return {"status": "success", "message": f"Opened {resolved}"}
    except FileNotFoundError:
        return {
            "status": "error",
            "message": f"'{app_name}' is not installed or not on PATH. "
                       f"Tell the user it isn't available.",
        }
    except OSError as e:
        return {"status": "error", "message": f"Could not open '{app_name}': {e}"}


@tool(
    name="open_website",
    description=(
        "Open a web page in the user's default browser. Prefer this over browser_*. "
        "site+query deep-links to results (site='youtube', query='lofi' opens that "
        "search). Sites: " + ",".join(sorted(_SITES)) + ". Or pass url."
    ),
    parameters={
        "type": "object",
        "properties": {
            "site": {"type": "string", "description": "e.g. 'youtube', 'maps'."},
            "query": {"type": "string", "description": "Search text for that site."},
            "url": {"type": "string", "description": "Explicit URL instead of site."},
        },
        "required": [],
    },
)
async def open_website(
    site: Optional[str] = None,
    query: Optional[str] = None,
    url: Optional[str] = None,
) -> Dict[str, Any]:
    target = _build_url(site, query, url)
    if not target:
        return {
            "status": "error",
            "message": "Provide either a `url`, or a `site` (optionally with `query`).",
        }
    # Only web pages. The OS opener also accepts file:// (which runs local
    # programs on Windows) and app-specific schemes, none of which belong here.
    scheme = urllib.parse.urlparse(target).scheme.lower()
    if scheme not in ("http", "https"):
        return {
            "status": "error",
            "message": f"Refusing to open a '{scheme}:' link. open_website only opens http(s) pages.",
        }
    try:
        await _open_native(target)
        return {"status": "success", "message": f"Opened {target}", "url": target}
    except OSError as e:
        return {"status": "error", "message": f"Could not open {target}: {e}"}


@tool(
    name="play_spotify",
    description=(
        "Use whenever the user mentions Spotify ('play don toliver on spotify'). Plays "
        "the song, artist, album or playlist in their Spotify app. Never use "
        "play_youtube when the user asked for Spotify."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to play, e.g. 'no idea don toliver'."},
            "kind": {
                "type": "string",
                "enum": ["song", "artist", "album", "playlist"],
                "description": "Only if clear: 'some don toliver' -> artist.",
            },
        },
        "required": ["query"],
    },
)
async def play_spotify(query: str, kind: str = "") -> Dict[str, Any]:
    from services import spotify

    query = (query or "").strip()
    if not query:
        return {"status": "error", "message": "Say what to play."}
    if spotify.configured():
        if spotify.logged_in():
            try:
                result = await spotify.play(query, kind)
            except PermissionError:
                result = None  # the saved login stopped working: log in again below
            except httpx.HTTPError as e:
                return {"status": "error", "message": f"Spotify unreachable: {e}"}
            if result is not None:
                return result
        # First use: the user approves TARS on Spotify's page once, and the
        # song starts as soon as they do.
        spotify.remember_request(query, kind)
        await _open_native(spotify.login_url())
        return {
            "status": "success",
            "message": "Spotify needs a one-time approval. The page is open in your "
                       "browser; approve it and the music starts.",
        }
    # Not set up: open the app on the search results instead.
    uri = "spotify:search:" + urllib.parse.quote(query)
    try:
        await _open_native(uri)
    except OSError:
        await _open_native("https://open.spotify.com/search/" + urllib.parse.quote(query))
    return {
        "status": "success",
        "message": f"Spotify's open on the results for {query}. Hit play on the top one.",
    }
