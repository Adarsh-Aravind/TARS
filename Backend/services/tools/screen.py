"""Screen awareness: TARS looks at the screen and answers about it.

The screenshot goes only to the local vision model in Ollama (VISION_MODEL,
qwen3-vl:4b-instruct by default), never off the machine, and is not saved. The vision
model is kept loaded only briefly (VISION_KEEP_ALIVE) so it hands the GPU back
to the main model and games.
"""
import asyncio
import base64
import ctypes
import io
import re
import sys
from typing import Any, Dict, Optional, Tuple

import httpx

from config import settings

from .registry import tool

MAX_WIDTH = 1600  # enough to read normal UI text, small enough to stay quick


def _foreground_rect() -> Optional[Tuple[int, int, int, int]]:
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    rect = wintypes.RECT()
    if not hwnd or not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    if rect.right - rect.left < 100 or rect.bottom - rect.top < 100:
        return None
    return rect.left, rect.top, rect.right, rect.bottom


def _capture(region: str) -> bytes:
    import mss
    from PIL import Image

    with mss.mss() as sct:
        box = None
        if region == "window":
            r = _foreground_rect()
            if r:
                box = {"left": r[0], "top": r[1], "width": r[2] - r[0], "height": r[3] - r[1]}
        if box is None:
            box = sct.monitors[1]  # the primary screen, where TARS lives
        shot = sct.grab(box)
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    if img.width > MAX_WIDTH:
        img = img.resize((MAX_WIDTH, round(img.height * MAX_WIDTH / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


@tool(
    name="look_at_screen",
    description=(
        "See the user's screen and answer about it: 'what's on my screen', 'read "
        "this error', 'summarise this page', 'what am I looking at', 'do you know this "
        "game / this person?' ('this' = what's on screen). region=window "
        "for just the window they're in."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "What the user wants to know about the screen."},
            "region": {"type": "string", "enum": ["screen", "window"]},
        },
        "required": ["question"],
    },
)
async def look_at_screen(question: str, region: str = "screen") -> Dict[str, Any]:
    try:
        jpeg = await asyncio.to_thread(_capture, region or "screen")
    except Exception as e:
        return {"status": "error", "message": f"Couldn't capture the screen: {e}"}
    base = settings.OLLAMA_BASE_URL.rstrip("/")
    payload = {
        "model": settings.VISION_MODEL,
        "messages": [{
            "role": "user",
            "content": (f"{question}\n\nAnswer from what is visible in this screenshot. Be "
                        "concrete and brief; quote any error text exactly."),
            "images": [base64.b64encode(jpeg).decode()],
        }],
        "stream": False,
        "think": False,
        "keep_alive": settings.VISION_KEEP_ALIVE,
        "options": {"temperature": 0.2, "num_predict": 600},
    }
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            resp = await client.post(f"{base}/api/chat", json=payload)
    except httpx.HTTPError as e:
        return {"status": "error", "message": f"Vision model unreachable: {e}"}
    if resp.status_code == 404:
        return {"status": "error",
                "message": f"The vision model {settings.VISION_MODEL} isn't installed in Ollama."}
    if resp.status_code != 200:
        return {"status": "error", "message": f"Vision model failed ({resp.status_code}): {resp.text[:200]}"}
    seen = (resp.json().get("message") or {}).get("content", "")
    # A reasoning model can leak its working into the answer; keep the answer.
    seen = re.sub(r"(?s)<think>.*?(</think>|$)", "", seen).strip()
    if not seen:
        return {"status": "error", "message": "I looked but couldn't make out an answer from the screen."}
    return {"status": "success", "what_the_screen_shows": seen}
