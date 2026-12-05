"""Reminders, timers and alarms.

Kept in Backend/reminders.json (git-ignored) so they survive a restart. The
overlay polls /api/v1/reminders/due every few seconds and has TARS say each
one when it comes due; a Windows notification goes up too, so a reminder that
fires while the user is away from the speakers isn't lost. Ones that came due
while TARS was off are announced at the next start, marked as late.
"""
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(__file__), "..", "reminders.json")
_lock = threading.Lock()
_items: List[Dict] = []

_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _load() -> None:
    global _items
    try:
        with open(PATH, encoding="utf-8") as f:
            _items = json.load(f)
    except FileNotFoundError:
        _items = []
    except (OSError, ValueError) as e:
        logger.warning("reminders.json unreadable (%s); starting empty", e)
        _items = []


def _save() -> None:
    try:
        with open(PATH, "w", encoding="utf-8") as f:
            json.dump(_items, f, indent=2, ensure_ascii=False)
    except OSError as e:
        logger.warning("Could not save reminders: %s", e)


def _parse_clock(text: str) -> Optional[tuple]:
    """'7', '7am', '7:30 pm', '19:30' -> (hour, minute)."""
    m = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*", text.lower())
    if not m:
        return None
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _resolve_day(day: str, now: datetime) -> Optional[datetime]:
    day = (day or "").strip().lower()
    if not day or day == "today":
        return now
    if day == "tomorrow":
        return now + timedelta(days=1)
    if day in _WEEKDAYS:
        ahead = (_WEEKDAYS.index(day) - now.weekday()) % 7 or 7
        return now + timedelta(days=ahead)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(day, fmt)
        except ValueError:
            continue
    return None


def add(message: str, in_minutes: float = 0, at: str = "", day: str = "", kind: str = "reminder") -> Dict:
    message = " ".join((message or "").split()) or ("Time's up" if kind == "timer" else "Reminder")
    now = datetime.now()
    if in_minutes and float(in_minutes) > 0:
        due = now + timedelta(minutes=float(in_minutes))
    elif at:
        clock = _parse_clock(at)
        base = _resolve_day(day, now)
        if not clock or not base:
            return {"status": "error", "message": f"Couldn't read the time '{at}' {day}. Ask the user."}
        due = base.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if due <= now and not day:
            due += timedelta(days=1)  # "at 7" said at 9pm means tomorrow
        if due <= now:
            return {"status": "error", "message": "That time has already passed."}
    else:
        return {"status": "error", "message": "Need either in_minutes or at. Ask the user when."}
    with _lock:
        item = {
            "id": max([i["id"] for i in _items] + [0]) + 1,
            "message": message,
            "kind": kind if kind in ("reminder", "timer", "alarm") else "reminder",
            "due": due.isoformat(timespec="seconds"),
            "fired": False,
        }
        _items.append(item)
        _save()
    return {"status": "success", "id": item["id"], "kind": item["kind"], "message": message,
            "due": _say_when(due, now)}


def _say_when(due: datetime, now: datetime) -> str:
    mins = (due - now).total_seconds() / 60
    clock = due.strftime("%I:%M %p").lstrip("0")
    if mins < 90:
        n = max(1, round(mins))
        return f"in {n} minute{'s' if n != 1 else ''}, at {clock}"
    if due.date() == now.date():
        return f"today at {clock}"
    if due.date() == (now + timedelta(days=1)).date():
        return f"tomorrow at {clock}"
    return due.strftime("%A %d %B at ") + clock


def upcoming() -> List[Dict]:
    now = datetime.now()
    with _lock:
        pending = [i for i in _items if not i["fired"]]
    pending.sort(key=lambda i: i["due"])
    return [{"id": i["id"], "kind": i["kind"], "message": i["message"],
             "when": _say_when(datetime.fromisoformat(i["due"]), now)} for i in pending]


def cancel(which: str) -> Dict:
    which = (which or "").strip().lower()
    with _lock:
        pending = [i for i in _items if not i["fired"]]
        if which in ("all", "everything"):
            gone = pending
        elif which.isdigit():
            gone = [i for i in pending if i["id"] == int(which)]
        else:
            words = set(re.findall(r"[a-z0-9]+", which)) - {"the", "a", "my", "reminder", "timer", "alarm"}
            gone = [i for i in pending if words & set(re.findall(r"[a-z0-9]+", i["message"].lower()))]
            if not gone and which in ("timer", "alarm", "reminder"):
                gone = [i for i in pending if i["kind"] == which][-1:]
            if not gone and len(pending) == 1:
                gone = pending
        if not gone:
            return {"status": "error", "message": f"No pending reminder matches '{which}'."}
        for i in gone:
            _items.remove(i)
        _save()
    return {"status": "success", "message": "Cancelled: " + "; ".join(i["message"] for i in gone)}


def take_due() -> List[Dict]:
    """Reminders that have come due and not been announced; marks them fired."""
    now = datetime.now()
    out = []
    with _lock:
        for i in _items:
            if i["fired"]:
                continue
            due = datetime.fromisoformat(i["due"])
            if due <= now:
                i["fired"] = True
                late = (now - due).total_seconds() > 120
                out.append({**i, "late": late, "due_clock": due.strftime("%I:%M %p").lstrip("0")})
        # Keep a day of history at most.
        cutoff = (now - timedelta(days=1)).isoformat()
        _items[:] = [i for i in _items if not i["fired"] or i["due"] > cutoff]
        if out:
            _save()
    return out


def announcement(item: Dict) -> str:
    msg = item["message"].rstrip(".")
    msg = msg[:1].upper() + msg[1:]
    if item["kind"] == "timer":
        # "Timer complete", "Time's up!": the model's filler, not a label.
        plain = msg.lower().rstrip("!.")
        text = "Timer's done." if "timer" in plain or plain in ("time's up", "times up", "done")             else f"Timer's done: {msg}."
    elif item["kind"] == "alarm":
        text = f"Alarm. {msg}."
    else:
        text = f"Reminder: {msg}."
    if item.get("late"):
        text += f" That was due at {item['due_clock']}."
    return text


_load()
