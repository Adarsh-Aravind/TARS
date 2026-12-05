"""Long-term memory: facts about the user that TARS keeps between runs.

Plain and inspectable on purpose: a JSON list in Backend/memory.json
(git-ignored) that the user can read or edit. Every fact goes into the system
prompt, so the model "just knows" them; the list is capped so the prompt
stays small.
"""
import json
import logging
import os
import re
import time
from typing import Dict, List

logger = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(__file__), "..", "memory.json")
MAX_FACTS = 60

_facts: List[Dict] = []


def _load() -> None:
    global _facts
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        _facts = [x for x in data if isinstance(x, dict) and x.get("text")]
    except FileNotFoundError:
        _facts = []
    except (OSError, ValueError) as e:
        logger.warning("memory.json unreadable (%s); starting empty", e)
        _facts = []


def _save() -> None:
    try:
        with open(PATH, "w", encoding="utf-8") as f:
            json.dump(_facts, f, indent=2, ensure_ascii=False)
    except OSError as e:
        logger.warning("Could not save memory: %s", e)


def _words(text: str) -> set:
    return set(re.findall(r"[a-z0-9']+", text.lower()))


def remember(fact: str) -> Dict:
    fact = " ".join((fact or "").split()).strip()
    if not fact:
        return {"status": "error", "message": "Nothing to remember."}
    # A near-repeat replaces the old version ("my sister is Anu" -> "my
    # sister Anu lives in Kochi") instead of piling up.
    new = _words(fact)
    for f in _facts:
        old = _words(f["text"])
        if old and (old <= new or len(new & old) / len(old | new) >= 0.6):
            f["text"], f["added"] = fact, time.strftime("%Y-%m-%d")
            _save()
            return {"status": "success", "message": f"Updated: {fact}"}
    _facts.append({"text": fact, "added": time.strftime("%Y-%m-%d")})
    del _facts[:-MAX_FACTS]  # oldest go first
    _save()
    return {"status": "success", "message": f"Remembered: {fact}"}


def forget(what: str) -> Dict:
    what = (what or "").strip()
    if what.lower() in ("everything", "all", "all of it"):
        count = len(_facts)
        _facts.clear()
        _save()
        return {"status": "success", "message": f"Forgot all {count} things."}
    want = _words(what)
    if not want:
        return {"status": "error", "message": "Say what to forget."}
    scored = sorted(((len(want & _words(f["text"])), f) for f in _facts), key=lambda x: -x[0])
    if not scored or scored[0][0] == 0:
        return {"status": "error", "message": f"Nothing remembered about '{what}'."}
    best = scored[0][0]
    gone = [f for score, f in scored if score == best]
    for f in gone:
        _facts.remove(f)
    _save()
    return {"status": "success", "message": "Forgot: " + "; ".join(f["text"] for f in gone)}


def facts() -> List[str]:
    return [f["text"] for f in _facts]


def prompt_block() -> str:
    if not _facts:
        return ""
    return ("What you know about the user (from memory; use it naturally, don't recite it):\n"
            + "\n".join(f"- {t}" for t in facts()))


_load()
