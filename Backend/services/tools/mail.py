"""Email (IMAP/SMTP) and calendar (iCal feed + Google Calendar quick-add).

Setup, all in Backend/.env (the user does this; TARS never sees a password
anywhere else):

  EMAIL_ADDRESS=you@gmail.com
  EMAIL_APP_PASSWORD=...      a Gmail *app password* (Google Account ->
                              Security -> 2-Step Verification -> App passwords),
                              not the account password
  CALENDAR_ICS_URL=...        Google Calendar -> Settings -> your calendar ->
                              "Secret address in iCal format"

Reading never marks mail as read. Sending always asks the user first (the
tool's risk prompt shows recipient, subject and text); drafts go to the
Drafts folder for the user to send themselves.
"""
import asyncio
import email
import imaplib
import re
import smtplib
import ssl
import urllib.parse
from datetime import date, datetime, timedelta
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Dict, List, Optional

import httpx

from config import Settings

from .registry import tool


def _cfg():
    # Fresh each call, so details added to .env work without a restart.
    return Settings()


def _email_ready() -> bool:
    c = _cfg()
    return bool(c.EMAIL_ADDRESS.strip() and c.EMAIL_APP_PASSWORD.strip())


_NOT_SET_UP = ("Email isn't set up yet: EMAIL_ADDRESS and EMAIL_APP_PASSWORD (a Gmail app "
               "password) go in Backend/.env.")


def _hdr(value: Optional[str]) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _text_of(msg: email.message.Message) -> str:
    part = None
    if msg.is_multipart():
        for p in msg.walk():
            if p.get_content_type() == "text/plain" and "attachment" not in str(p.get("Content-Disposition")):
                part = p
                break
        if part is None:
            for p in msg.walk():
                if p.get_content_type() == "text/html":
                    part = p
                    break
    else:
        part = msg
    if part is None:
        return ""
    try:
        raw = part.get_payload(decode=True) or b""
        text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
    except Exception:
        return ""
    if part.get_content_type() == "text/html":
        text = re.sub(r"(?s)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split())


def _imap() -> imaplib.IMAP4_SSL:
    c = _cfg()
    box = imaplib.IMAP4_SSL(c.EMAIL_IMAP_HOST, 993, ssl_context=ssl.create_default_context())
    box.login(c.EMAIL_ADDRESS.strip(), c.EMAIL_APP_PASSWORD.strip().replace(" ", ""))
    return box


def _check(count: int, unread_only: bool, search: str) -> List[Dict[str, str]]:
    box = _imap()
    try:
        box.select("INBOX", readonly=True)  # read-only: nothing gets marked as read
        criteria = ["UNSEEN"] if unread_only else ["ALL"]
        if search:
            criteria = criteria + ["TEXT", f'"{search.replace(chr(34), "")}"']
        typ, data = box.search(None, *criteria)
        ids = (data[0] or b"").split()[-count:][::-1]
        out = []
        for i in ids:
            typ, parts = box.fetch(i, "(BODY.PEEK[])")
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            msg = email.message_from_bytes(parts[0][1])
            name, addr = parseaddr(_hdr(msg.get("From")))
            try:
                when = parsedate_to_datetime(msg.get("Date")).astimezone().strftime("%a %d %b %I:%M %p")
            except Exception:
                when = ""
            out.append({"from": name or addr, "address": addr, "subject": _hdr(msg.get("Subject")),
                        "date": when, "preview": _text_of(msg)[:300]})
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass


def _unread() -> int:
    box = _imap()
    try:
        box.select("INBOX", readonly=True)
        typ, data = box.search(None, "UNSEEN")
        return len((data[0] or b"").split())
    finally:
        try:
            box.logout()
        except Exception:
            pass


async def unread_count() -> Optional[int]:
    if not _email_ready():
        return None
    try:
        return await asyncio.to_thread(_unread)
    except Exception:
        return None


@tool(
    name="check_email",
    description=(
        "Read the user's inbox: newest unread by default; search for a sender or "
        "subject. Summarise in speech: who and what, one line each."
    ),
    parameters={
        "type": "object",
        "properties": {
            "count": {"type": "integer", "description": "How many (default 5)."},
            "unread_only": {"type": "boolean", "description": "Default true."},
            "search": {"type": "string", "description": "Words to look for (a sender, a subject)."},
        },
    },
)
async def check_email(count: int = 5, unread_only: bool = True, search: str = "") -> Dict[str, Any]:
    if not _email_ready():
        return {"status": "error", "message": _NOT_SET_UP}
    count = max(1, min(15, int(count or 5)))
    try:
        mails = await asyncio.to_thread(_check, count, bool(unread_only) and not search, search or "")
    except imaplib.IMAP4.error as e:
        return {"status": "error", "message": f"The mail server refused the login: {e}. "
                                              "The app password may be wrong."}
    except OSError as e:
        return {"status": "error", "message": f"Mail server unreachable: {e}"}
    if not mails:
        return {"status": "success", "message": "No unread mail." if unread_only else "Nothing found."}
    return {"status": "success", "emails": mails}


def _default_subject(body: str) -> str:
    words = (body or "").split()
    return " ".join(words[:6]).rstrip(".,!?") + ("..." if len(words) > 6 else "")


def _send_risk(args: Dict[str, Any]) -> Optional[str]:
    if args.get("draft_only"):
        return None
    body = str(args.get("body", ""))
    return (f"Send this email to {args.get('to', '?')}?\nSubject: {args.get('subject') or _default_subject(body)}\n\n"
            f"{body[:600]}{'...' if len(body) > 600 else ''}")


def _deliver(to: str, subject: str, body: str, draft_only: bool) -> str:
    c = _cfg()
    msg = EmailMessage()
    msg["From"] = c.EMAIL_ADDRESS.strip()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if draft_only:
        box = _imap()
        try:
            folder = "[Gmail]/Drafts" if "gmail" in c.EMAIL_IMAP_HOST else "Drafts"
            box.append(folder, "\\Draft", imaplib.Time2Internaldate(datetime.now().timestamp()),
                       msg.as_bytes())
        finally:
            box.logout()
        return "draft"
    with smtplib.SMTP_SSL(c.EMAIL_SMTP_HOST, 465, context=ssl.create_default_context()) as s:
        s.login(c.EMAIL_ADDRESS.strip(), c.EMAIL_APP_PASSWORD.strip().replace(" ", ""))
        s.send_message(msg)
    return "sent"


@tool(
    name="send_email",
    description=(
        "Write an email. The user always sees and approves it before it goes. Only "
        "use an address the user gave or that you remember; if you don't know it, "
        "ask. draft_only=true saves it to Drafts instead of sending."
    ),
    parameters={
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Email address."},
            "subject": {"type": "string", "description": "A short subject line."},
            "body": {"type": "string", "description": "The full email text, signed off naturally."},
            "draft_only": {"type": "boolean"},
        },
        "required": ["to", "body"],
    },
    risk=_send_risk,
)
async def send_email(to: str, body: str, subject: str = "", draft_only: bool = False) -> Dict[str, Any]:
    subject = subject.strip() or _default_subject(body)
    if not _email_ready():
        return {"status": "error", "message": _NOT_SET_UP}
    if not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", (to or "").strip()):
        return {"status": "error", "message": f"'{to}' isn't an email address. Ask the user for it."}
    try:
        how = await asyncio.to_thread(_deliver, to.strip(), subject or "", body or "", bool(draft_only))
    except (smtplib.SMTPException, imaplib.IMAP4.error, OSError) as e:
        return {"status": "error", "message": f"Couldn't send: {e}"}
    return {"status": "success",
            "message": f"Saved to Drafts for {to}." if how == "draft" else f"Sent to {to}."}


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------
async def calendar_events(days: int = 1, on: Optional[date] = None) -> Optional[List[str]]:
    """Events from now through the next `days` days (or on one day), or None if not set up."""
    url = (_cfg().CALENDAR_ICS_URL or "").strip()
    if not url:
        return None
    import icalendar
    import recurring_ical_events

    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        resp = await client.get(url)
        resp.raise_for_status()
    cal = icalendar.Calendar.from_ical(resp.content)
    now = datetime.now().astimezone()
    start_of = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if on is not None and on != now.date():
        start_of = start_of + timedelta(days=(on - now.date()).days)
        days = 1
    end = (start_of + timedelta(days=max(1, days) - 1)).replace(hour=23, minute=59, second=59)  # days=1: that day
    events = []
    for ev in recurring_ical_events.of(cal).between(start_of, end):
        start = ev.get("DTSTART").dt
        title = str(ev.get("SUMMARY", "(no title)"))
        if isinstance(start, datetime):
            start = start.astimezone() if start.tzinfo else start.replace(tzinfo=now.tzinfo)
            if start < now - timedelta(hours=1):
                continue
            label = start.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")
            key = start
        else:  # all-day
            label = f"{start:%a} {start.day} {start:%b}, all day"
            key = datetime.combine(start, datetime.min.time()).replace(tzinfo=now.tzinfo)
        where = str(ev.get("LOCATION", "") or "")
        events.append((key, f"{label}: {title}" + (f" ({where})" if where else "")))
    events.sort(key=lambda x: x[0])
    return [e[1] for e in events][:20]


@tool(
    name="calendar",
    description=(
        "The user's calendar. action=upcoming: events; for one day ('tomorrow', "
        "'on friday') pass date='tomorrow' / date='friday', for a span pass days. "
        "action=add: open a new event in Google Calendar, filled in, for the user to save."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["upcoming", "add"]},
            "days": {"type": "integer", "description": "For upcoming: how many days from today (default 1 = today)."},
            "title": {"type": "string", "description": "For add."},
            "date": {"type": "string", "description": "One day: YYYY-MM-DD, 'today', 'tomorrow' or a weekday. "
                                                      "For upcoming, just that day; for add, the event's day."},
            "time": {"type": "string", "description": "For add: e.g. '3pm', '15:30'. Leave out for all day."},
            "duration_minutes": {"type": "integer", "description": "For add (default 60)."},
        },
        "required": ["action"],
    },
)
async def calendar(action: str, days: int = 1, title: str = "", date: str = "", time: str = "",
                   duration_minutes: int = 60) -> Dict[str, Any]:
    if action == "add":
        from services.reminders import _parse_clock, _resolve_day

        now = datetime.now()
        base = _resolve_day(date or "today", now)
        if not base or not title:
            return {"status": "error", "message": "Need a title and a date. Ask the user."}
        params = {"action": "TEMPLATE", "text": title}
        if time:
            clock = _parse_clock(time)
            if not clock:
                return {"status": "error", "message": f"Couldn't read the time '{time}'."}
            start = base.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
            end = start + timedelta(minutes=int(duration_minutes or 60))
            params["dates"] = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
        else:
            params["dates"] = f"{base:%Y%m%d}/{base + timedelta(days=1):%Y%m%d}"
        from .apps import _open_native

        await _open_native("https://calendar.google.com/calendar/render?" + urllib.parse.urlencode(params))
        return {"status": "success",
                "message": "The event is filled in on Google Calendar in your browser. Hit Save."}
    on = None
    if date:
        from services.reminders import _resolve_day

        resolved = _resolve_day(date, datetime.now())
        if not resolved:
            return {"status": "error", "message": f"Couldn't read the day '{date}'."}
        on = resolved.date()
    try:
        events = await calendar_events(max(1, min(14, int(days or 1))), on)
    except Exception as e:
        return {"status": "error", "message": f"Couldn't read the calendar: {e}"}
    if events is None:
        return {"status": "error", "message": "The calendar isn't set up yet: CALENDAR_ICS_URL "
                                              "(your calendar's secret iCal address) goes in Backend/.env."}
    return {"status": "success", "events": events} if events else \
        {"status": "success", "message": "Nothing on the calendar."}
