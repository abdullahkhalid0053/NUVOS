"""Persistent memory tools exposing MemoryStore to the NUVOS LLM router."""

from __future__ import annotations

import json

from core.memory import MemoryStore
from tools.registry import ToolDefinition


def build_memory_tools(memory: MemoryStore) -> list[ToolDefinition]:
    """Build ToolDefinition list for persistent memory operations."""

    def remember_preference(key: str, value: str) -> str:
        memory.set_preference(key, value)
        return f"Remembered preference '{key}' = '{value}'."

    def remember_folder_path(alias: str, path: str, description: str = "") -> str:
        memory.set_path(alias, path, description)
        return f"Saved folder shortcut '{alias}' -> '{path}'."

    def remember_app_alias(alias: str, target: str) -> str:
        memory.set_app_alias(alias, target)
        return f"Saved app alias '{alias}' -> '{target}'."

    def recall_memory(query: str = "") -> str:
        data = memory.search_memory(query)
        return json.dumps(data, indent=2, ensure_ascii=False)

    def set_my_status(
        activity: str,
        duration_minutes: int | None = None,
        busy: bool | None = None,
        note: str = "",
    ) -> str:
        status = memory.set_owner_status(
            activity=activity,
            busy=busy,
            duration_minutes=duration_minutes,
            note=note,
        )
        if not status["busy"]:
            return "Got it — you're marked as available now."
        msg = f"Got it — I've set your status to {status['activity']}"
        if status.get("until_local"):
            msg += f" until {status['until_local']}"
        elif status.get("remaining_minutes"):
            msg += f" for {status['remaining_minutes']} minutes"
        return msg + ". If anyone calls, I'll let them know."

    def get_my_status() -> str:
        status = memory.get_owner_status()
        if not status["busy"]:
            return "You're currently marked as available."
        msg = f"Your live status is {status['activity']}"
        if status.get("until_local"):
            msg += f" until {status['until_local']}"
        if status.get("note"):
            msg += f" ({status['note']})"
        return msg + "."

    def save_contact(
        name: str,
        phone: str,
        relationship: str = "",
        notes: str = "",
    ) -> str:
        saved = memory.set_contact(
            name=name,
            phone=phone,
            relationship=relationship,
            notes=notes,
        )
        return f"Saved contact {saved['display_name'] if 'display_name' in saved else saved['name']} ({saved['phone']})."

    return [
        ToolDefinition(
            name="remember_preference",
            description="Remember a persistent user preference across restarts.",
            parameters={
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Preference name."},
                    "value": {"type": "string", "description": "Preference value."},
                },
                "required": ["key", "value"],
            },
            handler=remember_preference,
        ),
        ToolDefinition(
            name="remember_folder_path",
            description="Save a frequently used folder path under a short alias (e.g. 'project', 'notes').",
            parameters={
                "type": "object",
                "properties": {
                    "alias": {"type": "string", "description": "Short alias name."},
                    "path": {"type": "string", "description": "Absolute folder path."},
                    "description": {"type": "string", "description": "Optional description."},
                },
                "required": ["alias", "path"],
            },
            handler=remember_folder_path,
        ),
        ToolDefinition(
            name="remember_app_alias",
            description="Save a custom spoken alias for an application executable or Start Menu name.",
            parameters={
                "type": "object",
                "properties": {
                    "alias": {"type": "string", "description": "Spoken alias."},
                    "target": {"type": "string", "description": "App name or executable path."},
                },
                "required": ["alias", "target"],
            },
            handler=remember_app_alias,
        ),
        ToolDefinition(
            name="recall_memory",
            description="Search or list remembered preferences, folder paths, app aliases, and notes.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional search keyword."}
                },
            },
            handler=recall_memory,
        ),
        ToolDefinition(
            name="set_my_status",
            description=(
                "Update the user's live availability/status (e.g., 'going to class', 'sleeping', "
                "'busy for 2 hours', 'coding', or 'free now') so phone callers get real context."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "activity": {
                        "type": "string",
                        "description": "Natural status phrase like 'going to class', 'sleeping', 'busy for 2 hours', or 'free now'.",
                    },
                    "duration_minutes": {
                        "type": "integer",
                        "description": "Optional duration in minutes before auto-expiring back to available.",
                    },
                    "busy": {
                        "type": "boolean",
                        "description": "Optional explicit busy flag.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional extra context note for callers.",
                    },
                },
                "required": ["activity"],
            },
            handler=set_my_status,
        ),
        ToolDefinition(
            name="get_my_status",
            description="Check the user's current live availability status and remaining busy duration.",
            parameters={"type": "object", "properties": {}},
            handler=get_my_status,
        ),
        ToolDefinition(
            name="save_contact",
            description="Save a contact name and phone number so NUVOS recognizes callers and can dial them by name.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Contact name (e.g. 'Hassan')."},
                    "phone": {"type": "string", "description": "Phone number in E.164 format (e.g. '+15551234567')."},
                    "relationship": {"type": "string", "description": "Optional relationship (e.g. 'friend', 'classmate')."},
                    "notes": {"type": "string", "description": "Optional helpful context about this contact."},
                },
                "required": ["name", "phone"],
            },
            handler=save_contact,
        ),
    ]
