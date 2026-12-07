"""Optional macOS Apple Reminders sink (CLI helper, no-op error on non-macOS)."""

from __future__ import annotations

import subprocess
import sys


def add_to_apple_reminders(list_name: str, title: str, body: str) -> tuple[bool, str]:
    """Create a reminder in Apple Reminders on macOS if an open reminder with the same name doesn't exist."""
    if sys.platform != "darwin":
        return False, "Apple Reminders export is only supported on macOS."

    script = """
on run argv
    set listName to item 1 of argv
    set itemName to item 2 of argv
    set itemBody to item 3 of argv
    tell application "Reminders"
        if not (exists list listName) then
            make new list with properties {name:listName}
        end if
        tell list listName
            set existingNames to name of (every reminder whose completed is false)
            if existingNames does not contain itemName then
                make new reminder with properties {name:itemName, body:itemBody}
                return "added"
            else
                return "exists"
            end if
        end tell
    end tell
end run
"""
    proc = subprocess.run(
        ["osascript", "-e", script, list_name, title, body],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return False, proc.stderr.strip() or "osascript failed"
    return True, proc.stdout.strip()
