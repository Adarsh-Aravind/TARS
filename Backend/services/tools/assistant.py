"""Personal-assistant tools: memory, reminders/timers/alarms, morning briefing."""
from datetime import datetime
from typing import Any, Dict

from services import memory, reminders

from .registry import tool


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------
@tool(
    name="remember",
    description=(
        "Save a lasting fact about the user: when they say 'remember...', or share a "
        "preference, a person in their life, a project, a routine. One short fact in "
        "third person ('Prefers lo-fi while coding', 'Sister is called Anu')."
    ),
    parameters={
        "type": "object",
        "properties": {"fact": {"type": "string", "description": "The fact, short."}},
        "required": ["fact"],
    },
)
async def remember(fact: str) -> Dict[str, Any]:
    return memory.remember(fact)


@tool(
    name="forget",
    description="Delete something you remembered about the user ('forget my sister's name', or 'everything').",
    parameters={
        "type": "object",
        "properties": {"what": {"type": "string", "description": "What to forget, or 'everything'."}},
        "required": ["what"],
    },
)
async def forget(what: str) -> Dict[str, Any]:
    return memory.forget(what)


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------
@tool(
    name="set_reminder",
    description=(
        "Reminders, timers and alarms. 'in 20 minutes' -> in_minutes=20. 'at 7am "
        "tomorrow' -> at='7am', day='tomorrow'. kind: timer for 'set a timer', alarm "
        "for 'wake me up'/'alarm', else reminder. You say it out loud when it's due."
    ),
    parameters={
        "type": "object",
        "properties": {
            "message": {"type": "string", "description": "What to remind them of, e.g. 'check the oven'."},
            "in_minutes": {"type": "number", "description": "Minutes from now (hours x 60)."},
            "at": {"type": "string", "description": "Clock time, e.g. '7am', '18:30'."},
            "day": {"type": "string", "description": "'today', 'tomorrow', a weekday, or YYYY-MM-DD. Only with at."},
            "kind": {"type": "string", "enum": ["reminder", "timer", "alarm"]},
        },
        "required": ["message"],
    },
)
async def set_reminder(message: str, in_minutes: float = 0, at: str = "", day: str = "",
                       kind: str = "reminder") -> Dict[str, Any]:
    try:
        minutes = float(in_minutes or 0)
    except (TypeError, ValueError):
        minutes = 0
    kind = (kind or "reminder").lower()
    said = (message or "").lower()
    if kind == "reminder" and "timer" in said:  # the model left kind out
        kind = "timer"
    elif kind == "reminder" and ("alarm" in said or "wake up" in said):
        kind = "alarm"
    return reminders.add(message, minutes, at or "", day or "", kind)


@tool(
    name="manage_reminders",
    description="List pending reminders/timers/alarms, or cancel one ('cancel the oven reminder', 'cancel all').",
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "cancel"]},
            "which": {"type": "string", "description": "For cancel: words from it, its id, or 'all'."},
        },
        "required": ["action"],
    },
)
async def manage_reminders(action: str, which: str = "") -> Dict[str, Any]:
    if action == "cancel":
        return reminders.cancel(which)
    items = reminders.upcoming()
    return {"status": "success", "pending": items,
            "message": f"{len(items)} pending." if items else "Nothing pending."}


# ---------------------------------------------------------------------------
# Morning briefing
# ---------------------------------------------------------------------------
@tool(
    name="morning_briefing",
    description=(
        "A quick daily briefing: date, weather, top headlines, today's reminders and "
        "calendar, unread email. Use for 'good morning', 'brief me', 'what's my day like'."
    ),
    parameters={"type": "object", "properties": {}},
)
async def morning_briefing() -> Dict[str, Any]:
    from . import info

    now = datetime.now()
    brief: Dict[str, Any] = {"status": "success", "date": now.strftime("%A %d %B, %I:%M %p")}
    weather = await info.get_weather()
    brief["weather"] = weather.get("summary") or weather.get("message")
    news = await info.get_news(count=3)
    brief["headlines"] = [s["headline"] for s in news.get("stories", [])]
    today = [r for r in reminders.upcoming() if r["when"].startswith(("in ", "today"))]
    brief["reminders_today"] = [f"{r['message']} ({r['when']})" for r in today]
    try:  # optional parts: only if the user set them up
        from . import mail

        cal = await mail.calendar_events(days=1)
        if cal is not None:
            brief["calendar_today"] = cal
        unread = await mail.unread_count()
        if unread is not None:
            brief["unread_email"] = unread
    except Exception:
        pass
    brief["how_to_answer"] = (
        "A short spoken briefing in character: a one-line greeting with the day, the "
        "weather in one line, the three headlines one short line each, then reminders, "
        "calendar and email only if there are any. No lists or numbering."
    )
    return brief


# ---------------------------------------------------------------------------
# Voice recognition
# ---------------------------------------------------------------------------
@tool(
    name="voice_id",
    description=(
        "Voice recognition, so TARS answers only the user. action=learn when they "
        "say 'learn my voice' (they then say three sentences); forget to stop "
        "recognising; status to check."
    ),
    parameters={
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["learn", "forget", "status"]}},
        "required": ["action"],
    },
)
async def voice_id(action: str) -> Dict[str, Any]:
    from services import voiceid

    action = (action or "").lower()
    if action == "learn":
        return voiceid.start_enrollment()
    if action == "forget":
        return voiceid.forget_voice()
    return {"status": "success",
            "message": "I know your voice and ignore other people." if voiceid.enrolled()
            else "I don't know your voice yet; I answer anyone. Say 'learn my voice' to change that."}
