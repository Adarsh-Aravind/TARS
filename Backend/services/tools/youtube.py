"""Play a YouTube video in one step.

"Play a MrBeast video" should start a video, not leave the user on a page of
search results. YouTube's search page embeds its results as JSON
(`ytInitialData`), so we read the first real video from that and open its
watch URL in the user's browser, where it autoplays. No API key, no browser
automation, no clicking.

For "latest"/"newest", YouTube's search no longer honours a sort-by-date
switch, so we take the channel from the top search result and read its Videos
tab instead, which lists uploads newest first.

That JSON is YouTube's internal page data, not a contracted API. If its shape
changes, this returns an error and the model falls back to open_website.
"""
import json
import re
from typing import Any, Dict, Iterator, List, Optional

import httpx

from .apps import _open_native
from .registry import tool

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
_INITIAL_DATA_RE = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.DOTALL)

_HEADERS = {"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}


def _walk(node: Any, key: str = "videoRenderer") -> Iterator[Dict[str, Any]]:
    """Yield every `key` object in the page data, in page order."""
    if isinstance(node, dict):
        if key in node:
            yield node[key]
        for value in node.values():
            yield from _walk(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value, key)


def _initial_data(html: str) -> Optional[Dict[str, Any]]:
    match = _INITIAL_DATA_RE.search(html)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def _text(field: Optional[Dict[str, Any]]) -> str:
    if not field:
        return ""
    if "simpleText" in field:
        return field["simpleText"]
    return "".join(run.get("text", "") for run in field.get("runs", []))


def parse_results(html: str) -> List[Dict[str, Any]]:
    """Extract videos from a YouTube results page. Shorts and ads aren't videoRenderers."""
    data = _initial_data(html)
    if data is None:
        return []

    videos = []
    for v in _walk(data):
        video_id = v.get("videoId")
        if not video_id:
            continue
        owner_runs = (v.get("ownerText") or {}).get("runs") or [{}]
        channel_path = (
            owner_runs[0].get("navigationEndpoint", {}).get("browseEndpoint", {}).get("canonicalBaseUrl")
        )
        videos.append({
            "id": video_id,
            "title": _text(v.get("title")),
            "channel": _text(v.get("ownerText")),
            "channel_path": channel_path,           # e.g. "/@MrBeast"
            "length": _text(v.get("lengthText")),   # empty for live streams
            "url": f"https://www.youtube.com/watch?v={video_id}",
        })
    return videos


def parse_channel_videos(html: str, channel: str = "") -> List[Dict[str, Any]]:
    """Extract uploads from a channel's Videos tab (newest first)."""
    data = _initial_data(html)
    if data is None:
        return []
    videos = []
    for item in _walk(data, "lockupViewModel"):
        if item.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO" or not item.get("contentId"):
            continue
        meta = item.get("metadata", {}).get("lockupMetadataViewModel", {})
        videos.append({
            "id": item["contentId"],
            "title": meta.get("title", {}).get("content", ""),
            "channel": channel,
            "length": "",
            "url": f"https://www.youtube.com/watch?v={item['contentId']}",
        })
    return videos


@tool(
    name="play_youtube",
    description=(
        "Find a YouTube video and play it in the user's browser. Use whenever the user "
        "wants to WATCH or PLAY something on YouTube ('play a MrBeast video', 'put on "
        "lofi'). Set newest=true for 'latest'/'newest'/'new' requests."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for, e.g. 'mrbeast'."},
            "newest": {"type": "boolean", "description": "Prefer the most recent upload."},
        },
        "required": ["query"],
    },
)
async def play_youtube(query: str, newest: bool = False) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=_HEADERS) as client:
            resp = await client.get("https://www.youtube.com/results", params={"search_query": query})
            resp.raise_for_status()
            videos = parse_results(resp.text)

            # "Latest": the top result's channel, newest upload first. If that
            # page can't be read, fall back to the search order below.
            if newest and videos and videos[0].get("channel_path"):
                try:
                    chan = await client.get(f"https://www.youtube.com{videos[0]['channel_path']}/videos")
                    chan.raise_for_status()
                    uploads = parse_channel_videos(chan.text, videos[0]["channel"])
                    if uploads:
                        videos = uploads
                except httpx.HTTPError:
                    pass
    except httpx.HTTPError as e:
        return {"status": "error", "message": f"YouTube search failed: {e}"}

    if not videos:
        return {
            "status": "error",
            "message": "Couldn't read YouTube's results. Use open_website with site='youtube' "
                       "and the query instead, and tell the user to pick a video.",
        }

    # Prefer a regular video over a live stream when the user didn't ask for
    # one. (Channel uploads carry no length, so they're taken in order.)
    pick = next((v for v in videos if v["length"]), videos[0])
    try:
        await _open_native(pick["url"])
    except OSError as e:
        return {"status": "error", "message": f"Found '{pick['title']}' but couldn't open it: {e}"}

    return {
        "status": "success",
        "playing": pick,
        "other_results": [{"title": v["title"], "channel": v["channel"]} for v in videos[:5] if v is not pick],
        "message": f"Playing '{pick['title']}' by {pick['channel'] or 'unknown channel'}.",
    }
