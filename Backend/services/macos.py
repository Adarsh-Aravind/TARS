"""Running JavaScript for Automation (osascript -l JavaScript) on macOS.

TARS's window, keyboard and browser-volume control on a Mac go through
System Events and the browsers' own scripting, so nothing extra is installed.
macOS asks the user once for each: Accessibility (for System Events) and
Automation (TARS controlling an app). Until they're granted, the scripts fail
with the errors below, which are turned into a plain instruction.
"""
import json
import subprocess
from typing import Any, Tuple

ACCESSIBILITY_HINT = (
    "TARS needs the Accessibility permission for that: System Settings > Privacy & Security > "
    "Accessibility, turn on TARS, then ask again."
)
AUTOMATION_HINT = (
    "TARS isn't allowed to control that app yet: System Settings > Privacy & Security > "
    "Automation, turn on the app under TARS, then ask again."
)


def run_jxa(script: str, arg: Any = None, timeout: float = 10.0) -> Tuple[bool, str]:
    """Run a JXA script whose run(argv) gets `arg` as JSON in argv[0].
    Returns (ok, stdout or error text)."""
    cmd = ["osascript", "-l", "JavaScript", "-e", script]
    if arg is not None:
        cmd.append(json.dumps(arg))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "macOS didn't answer in time."
    except FileNotFoundError:
        return False, "osascript isn't available."
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()
    return True, r.stdout.strip()


def explain(error: str) -> str:
    """A permission error turned into what the user has to do."""
    e = error.lower()
    if "-1719" in e or "assistive access" in e or "accessibility" in e or "-25211" in e:
        return ACCESSIBILITY_HINT
    if "-1743" in e or "not authorized to send apple events" in e or "not allowed to send" in e:
        return AUTOMATION_HINT
    return error
