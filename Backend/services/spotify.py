"""Spotify playback through Spotify's Web API.

Starting a specific song needs the API: the desktop app has no "play this"
link. Setup is one-time (see README / .env.example):

  1. Create an app at https://developer.spotify.com/dashboard with the redirect
     URI http://127.0.0.1:8000/api/v1/spotify/callback, and put its Client ID
     in .env as SPOTIFY_CLIENT_ID.
  2. The first "play ... on Spotify" opens Spotify's approval page in the
     browser. After the user approves, TARS plays what was asked.

Login uses Authorization Code with PKCE, the flow meant for desktop apps: no
client secret exists anywhere. The refresh token is kept in
Backend/spotify_token.json (git-ignored). Playback control needs Premium;
Spotify refuses it otherwise and TARS says so.
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import time
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import httpx

from config import settings

logger = logging.getLogger(__name__)

TOKEN_PATH = os.path.join(os.path.dirname(__file__), "..", "spotify_token.json")
SCOPES = "user-read-playback-state user-modify-playback-state"
API = "https://api.spotify.com/v1"
ACCOUNTS = "https://accounts.spotify.com"

# Logins started but not finished: state -> (code_verifier, started_at).
_pending_logins: Dict[str, tuple] = {}
# What the user asked to play when login was needed; played once it's done.
_play_after_login: Optional[Dict[str, str]] = None


def redirect_uri() -> str:
    # Spotify accepts plain http only for a loopback IP written out, not
    # "localhost".
    return f"http://127.0.0.1:{os.environ.get('PORT', '8000')}/api/v1/spotify/callback"


def _client_id() -> str:
    # Read .env every time (a few milliseconds), so adding or changing the
    # Client ID takes effect without restarting TARS.
    from config import Settings

    settings.SPOTIFY_CLIENT_ID = (Settings().SPOTIFY_CLIENT_ID or "").strip()
    return settings.SPOTIFY_CLIENT_ID


def configured() -> bool:
    return bool(_client_id())


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
def _load_token() -> Optional[Dict[str, Any]]:
    try:
        with open(TOKEN_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_token(data: Dict[str, Any], previous: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    token = {
        "access_token": data["access_token"],
        # A refresh response may omit the refresh token: keep the old one.
        "refresh_token": data.get("refresh_token") or (previous or {}).get("refresh_token"),
        "expires_at": time.time() + int(data.get("expires_in", 3600)) - 60,
    }
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        json.dump(token, f)
    return token


def logged_in() -> bool:
    return bool((_load_token() or {}).get("refresh_token"))


def login_url() -> str:
    """Start a login: the URL of Spotify's approval page."""
    now = time.time()
    for state, (_, started) in list(_pending_logins.items()):
        if now - started > 600:
            del _pending_logins[state]
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _pending_logins[state] = (verifier, now)
    return f"{ACCOUNTS}/authorize?" + urlencode({
        "client_id": _client_id(),
        "response_type": "code",
        "redirect_uri": redirect_uri(),
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "scope": SCOPES,
        "state": state,
    })


async def finish_login(code: str, state: str) -> str:
    """The redirect back from Spotify. Returns '' on success, else the reason."""
    pending = _pending_logins.pop(state, None)
    if not pending:
        return "That login link expired or wasn't started by TARS. Ask TARS to play something on Spotify again."
    verifier, _ = pending
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(f"{ACCOUNTS}/api/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
            "client_id": _client_id(),
            "code_verifier": verifier,
        })
    if resp.status_code != 200:
        return f"Spotify refused the login ({resp.status_code}): {resp.text[:200]}"
    _save_token(resp.json())
    logger.info("Spotify connected")
    return ""


async def _access_token(force_refresh: bool = False) -> Optional[str]:
    token = _load_token()
    if not token or not token.get("refresh_token"):
        return None
    if force_refresh or time.time() >= token.get("expires_at", 0):
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(f"{ACCOUNTS}/api/token", data={
                "grant_type": "refresh_token",
                "refresh_token": token["refresh_token"],
                "client_id": _client_id(),
            })
        if resp.status_code != 200:
            # Revoked or expired for good: forget it so the next request logs in again.
            logger.warning("Spotify refresh failed (%s); login needed", resp.status_code)
            try:
                os.remove(TOKEN_PATH)
            except OSError:
                pass
            return None
        token = _save_token(resp.json(), token)
    return token["access_token"]


async def _api(method: str, path: str, **kwargs) -> httpx.Response:
    for attempt in range(2):
        access = await _access_token(force_refresh=attempt == 1)
        if not access:
            raise PermissionError("not logged in")
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.request(method, API + path,
                                        headers={"Authorization": f"Bearer {access}"}, **kwargs)
        if resp.status_code != 401:
            return resp
    return resp


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------
def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


async def _pick(query: str, kind: str) -> Optional[Dict[str, Any]]:
    """What to play for a spoken request: {'label', 'body'} for /me/player/play."""
    q = re.sub(r"\s+by\s+", " ", query.strip(), flags=re.I)  # "nitrous by don toliver"
    resp = await _api("GET", "/search", params={
        # No market=from_token: Spotify refuses it ("Insufficient client scope")
        # without the user-read-private permission, which TARS doesn't need.
        "q": q, "type": "track,artist,album,playlist", "limit": 5,
    })
    resp.raise_for_status()
    data = resp.json()

    def first(section):
        return next((x for x in (data.get(section, {}).get("items") or []) if x), None)

    artist, track, album, playlist = first("artists"), first("tracks"), first("albums"), first("playlists")
    # Spotify's top track is by popularity; prefer one whose title the user
    # actually said ("nitrous don toliver" -> Nitrous, not his biggest hit).
    said = f" {_norm(q)} "
    matched = False
    for t in data.get("tracks", {}).get("items") or []:
        if t and f" {_norm(t['name'])} " in said:
            track, matched = t, True
            break
    # "<song> <artist>" where the song isn't on Spotify: the artist beats a
    # random one of their tracks.
    if (not matched and kind in ("", "song") and artist
            and f" {_norm(artist['name'])} " in said and _norm(artist["name"]) != _norm(q)):
        return {"label": f"{artist['name']} (that one's not on Spotify)",
                "body": {"context_uri": artist["uri"]}}
    kind = (kind or "").lower()
    if kind == "playlist" and playlist:
        return {"label": f"the playlist {playlist['name']}", "body": {"context_uri": playlist["uri"]}}
    if kind == "album" and album:
        return {"label": f"{album['name']} by {album['artists'][0]['name']}",
                "body": {"context_uri": album["uri"]}}
    # Just an artist's name ("don toliver"): their top tracks.
    if artist and (kind == "artist" or _norm(artist["name"]) == _norm(q)):
        return {"label": artist["name"], "body": {"context_uri": artist["uri"]}}
    if track:
        who = ", ".join(a["name"] for a in track.get("artists", [])[:2])
        # In its album, so music carries on after the song instead of stopping.
        return {"label": f"{track['name']} by {who}",
                "body": {"context_uri": track["album"]["uri"], "offset": {"uri": track["uri"]}}}
    if artist:
        return {"label": artist["name"], "body": {"context_uri": artist["uri"]}}
    if playlist:
        return {"label": f"the playlist {playlist['name']}", "body": {"context_uri": playlist["uri"]}}
    return None


async def _device() -> Optional[Dict[str, Any]]:
    resp = await _api("GET", "/me/player/devices")
    if resp.status_code != 200:
        return None
    devices = resp.json().get("devices") or []
    if not devices:
        return None
    host = socket.gethostname().lower()
    for test in (
        lambda d: d.get("is_active"),
        lambda d: d.get("type") == "Computer" and d.get("name", "").lower() == host,
        lambda d: d.get("type") == "Computer",
    ):
        for d in devices:
            if test(d):
                return d
    return devices[0]


async def _wait_for_device() -> Optional[Dict[str, Any]]:
    device = await _device()
    if device:
        return device
    # The app isn't running (or hasn't signed in to Spotify Connect yet):
    # start it and give it a moment to appear.
    try:
        from services.tools.apps import _find_app, _launch_entry

        hit = await _find_app("spotify")
        if hit:
            await _launch_entry(hit[1], hit[2])
    except Exception as e:
        logger.debug("Couldn't start Spotify: %s", e)
    for _ in range(12):
        await asyncio.sleep(1)
        device = await _device()
        if device:
            return device
    return None


def _reason(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        return err.get("reason") or err.get("message") or ""
    except ValueError:
        return resp.text[:120]


async def play(query: str, kind: str = "") -> Dict[str, Any]:
    choice = await _pick(query, kind)
    if not choice:
        return {"status": "error", "message": f"Spotify found nothing for '{query}'."}
    device = await _wait_for_device()
    if not device:
        return {"status": "error",
                "message": "Spotify didn't come online. Open it and sign in, then ask again."}
    resp = await _api("PUT", "/me/player/play", params={"device_id": device["id"]}, json=choice["body"])
    if resp.status_code == 404:
        # The device exists but isn't the active one yet: hand playback to it.
        await _api("PUT", "/me/player", json={"device_ids": [device["id"]], "play": False})
        await asyncio.sleep(0.5)
        resp = await _api("PUT", "/me/player/play", params={"device_id": device["id"]}, json=choice["body"])
    if resp.status_code in (200, 202, 204):
        return {"status": "success", "message": f"Playing {choice['label']} on Spotify."}
    reason = _reason(resp)
    if resp.status_code == 403 and "PREMIUM" in reason.upper():
        return {"status": "error",
                "message": "Spotify only lets apps start songs on Premium accounts."}
    return {"status": "error", "message": f"Spotify refused to play ({resp.status_code} {reason})."}


def remember_request(query: str, kind: str) -> None:
    global _play_after_login
    _play_after_login = {"query": query, "kind": kind}


async def play_remembered() -> None:
    """Right after login: play what the user asked for before logging in."""
    global _play_after_login
    req, _play_after_login = _play_after_login, None
    if req:
        try:
            result = await play(req["query"], req["kind"])
            logger.info("Spotify after login: %s", result.get("message"))
        except Exception as e:
            logger.warning("Spotify play after login failed: %s", e)
