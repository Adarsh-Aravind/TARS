"""Shared risk classifiers.

The policy is "confirm destructive only": anything that opens, reads, or is
trivially reversible runs instantly; anything that deletes, overwrites, moves,
or takes the machine down asks first.

Shell is the exception: every command is confirmed. An earlier version tried to
pattern-match destructive verbs, but a shell string is open-ended and a
blocklist is trivially bypassed (`ri` is Remove-Item, `iex` runs arbitrary
code, `Set-Content` overwrites a file, `powershell -enc` hides everything).
That matters because the model also reads untrusted web pages, which can carry
instructions aimed at it. One confirmation click is a cheap price for that.
"""
from typing import Any, Dict, Optional


def shell_risk(args: Dict[str, Any]) -> Optional[str]:
    command = str(args.get("command", "")).strip()
    if not command:
        return None  # the tool rejects an empty command itself
    return f"Run this command? {command}"


def always(template: str):
    """Risk classifier that always confirms, formatting args into the prompt."""

    def _risk(args: Dict[str, Any]) -> Optional[str]:
        try:
            return template.format(**args)
        except (KeyError, IndexError):
            return template

    return _risk
