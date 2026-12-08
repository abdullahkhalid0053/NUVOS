"""Reminder, countdown timer, and Pomodoro focus-session tools for NUVOS."""

from __future__ import annotations

from datetime import datetime, timedelta
import re

from core.memory import MemoryStore
from tools.registry import ToolDefinition

_REL_RE = re.compile(
    r"(?i)(?:in\s+)?(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b"
)
_CLOCK_RE = re.compile(r"(?i)^(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$")


def parse_reminder_due(
    delay_minutes: float | None = None,
    at_time: str = "",
    now_local: datetime | None = None,
) -> datetime:
    """Resolve *delay_minutes* or natural time string (*at_time*) into a timezone-aware local datetime."""
    now = (now_local or datetime.now()).astimezone()
    if delay_minutes is not None:
        secs = max(5.0, float(delay_minutes) * 60.0)
        return now + timedelta(seconds=secs)

    raw = (at_time or "").strip()
    if raw:
        rel = _REL_RE.search(raw)
        if rel:
            qty = float(rel.group(1))
            unit = rel.group(2).lower()
            if unit.startswith("h"):
                return now + timedelta(hours=qty)
            if unit.startswith("s"):
                return now + timedelta(seconds=max(5.0, qty))
            return now + timedelta(minutes=qty)

        clk = _CLOCK_RE.match(raw)
        if clk:
            hour = int(clk.group(1))
            minute = int(clk.group(2) or 0)
            meridiem = (clk.group(3) or "").lower()
            if meridiem == "pm" and hour < 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            hour = max(0, min(23, hour))
            minute = max(0, min(59, minute))
            candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate <= now:
                candidate += timedelta(days=1)
            return candidate

    return now + timedelta(minutes=10)


def build_scheduler_tools(memory: MemoryStore) -> list[ToolDefinition]:
    """Build ToolDefinition list for persistent reminders and Pomodoro sessions."""

    def set_reminder(
        message: str,
        delay_minutes: float | None = None,
        at_time: str = "",
    ) -> str:
        """Schedule a persistent reminder stored in SQLite."""
        due_dt = parse_reminder_due(delay_minutes=delay_minutes, at_time=at_time)
        rec = memory.add_reminder(message=message, due_at=due_dt, kind="reminder")
        due_str = due_dt.strftime("%I:%M %p").lstrip("0")
        return f"Reminder #{rec['id']} scheduled for {due_str}: {rec['message']}"

    def start_pomodoro(
        focus_minutes: int = 25,
        label: str = "Focus session",
    ) -> str:
        """Start a persistent Pomodoro countdown timer."""
        mins = max(1, min(180, int(focus_minutes or 25)))
        due_dt = datetime.now().astimezone() + timedelta(minutes=mins)
        msg = f"{label.strip() or 'Focus session'} ({mins}m) complete — time for a break!"
        rec = memory.add_reminder(message=msg, due_at=due_dt, kind="pomodoro")
        due_str = due_dt.strftime("%I:%M %p").lstrip("0")
        return f"Pomodoro #{rec['id']} started for {mins} minutes (ends at {due_str})."

    def list_reminders() -> str:
        """List active upcoming reminders and Pomodoro timers."""
        items = memory.list_reminders(include_fired=False)
        if not items:
            return "You have no active reminders or timers."
        lines = [
            f"#{item['id']} [{item['kind']}] at {item['due_local']}: {item['message']}"
            for item in items[:10]
        ]
        return "Active reminders:\n" + "\n".join(lines)

    def cancel_reminder(reminder_id: int) -> str:
        """Cancel and delete an active reminder or timer by its numeric ID."""
        if memory.cancel_reminder(int(reminder_id)):
            return f"Cancelled reminder #{int(reminder_id)}."
        return f"Reminder #{int(reminder_id)} was not found."

    return [
        ToolDefinition(
            name="set_reminder",
            description="Schedule a persistent reminder or timer (by delay_minutes or at_time like '5:30 pm' or 'in 15 minutes').",
            parameters={
                "type": "object",
                "properties": {
                    "message": {
                        "type": "string",
                        "description": "What to remind the user about.",
                    },
                    "delay_minutes": {
                        "type": "number",
                        "description": "Minutes from now until the reminder fires.",
                    },
                    "at_time": {
                        "type": "string",
                        "description": "Relative or clock time such as 'in 20 minutes' or '5:30 pm'.",
                    },
                },
                "required": ["message"],
            },
            handler=set_reminder,
        ),
        ToolDefinition(
            name="start_pomodoro",
            description="Start a Pomodoro deep-focus timer (defaults to 25 minutes).",
            parameters={
                "type": "object",
                "properties": {
                    "focus_minutes": {
                        "type": "integer",
                        "description": "Focus duration in minutes (default 25).",
                    },
                    "label": {
                        "type": "string",
                        "description": "Optional label for the focus session.",
                    },
                },
            },
            handler=start_pomodoro,
        ),
        ToolDefinition(
            name="list_reminders",
            description="List all active upcoming reminders and Pomodoro timers.",
            parameters={"type": "object", "properties": {}},
            handler=list_reminders,
        ),
        ToolDefinition(
            name="cancel_reminder",
            description="Cancel an active reminder or Pomodoro timer by ID.",
            parameters={
                "type": "object",
                "properties": {
                    "reminder_id": {
                        "type": "integer",
                        "description": "Numeric reminder ID to cancel.",
                    }
                },
                "required": ["reminder_id"],
            },
            handler=cancel_reminder,
        ),
    ]
