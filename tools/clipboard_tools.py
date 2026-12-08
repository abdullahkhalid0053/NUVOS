"""Clipboard history inspection, search, and restore tools for NUVOS."""

from __future__ import annotations

from typing import Callable

import pyperclip

from core.memory import MemoryStore
from tools.registry import ToolDefinition


def build_clipboard_tools(
    memory: MemoryStore,
    write_fn: Callable[[str], None] | None = None,
) -> list[ToolDefinition]:
    """Build ToolDefinition list for persistent clipboard history management."""
    writer = write_fn or pyperclip.copy

    def get_clipboard_history(limit: int = 8) -> str:
        """Return recent saved clipboard items with numeric IDs."""
        items = memory.list_clipboard_entries(limit=max(1, min(25, int(limit or 8))))
        if not items:
            return "Clipboard history is empty right now."
        lines = [f"#{it['id']}: {it['preview']}" for it in items]
        return "Recent clipboard items:\n" + "\n".join(lines)

    def search_clipboard_history(query: str) -> str:
        """Search saved clipboard entries matching *query*."""
        q = (query or "").strip()
        if not q:
            return get_clipboard_history(limit=8)
        items = memory.search_clipboard_entries(q, limit=10)
        if not items:
            return f"No clipboard items matched '{q}'."
        lines = [f"#{it['id']}: {it['preview']}" for it in items]
        return f"Matching clipboard items for '{q}':\n" + "\n".join(lines)

    def restore_clipboard_item(item_id: int) -> str:
        """Copy a previously saved clipboard entry back onto the active Windows clipboard."""
        entry = memory.get_clipboard_entry(int(item_id))
        if entry is None:
            return f"Clipboard item #{int(item_id)} was not found."
        writer(str(entry["content"]))
        return f"Restored clipboard item #{int(item_id)} ({entry['preview']})."

    return [
        ToolDefinition(
            name="get_clipboard_history",
            description="List recently copied clipboard entries tracked by NUVOS.",
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of recent items to return (default 8).",
                    }
                },
            },
            handler=get_clipboard_history,
        ),
        ToolDefinition(
            name="search_clipboard_history",
            description="Search past copied text in clipboard history by keyword.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keyword or phrase to search inside saved clipboard items.",
                    }
                },
                "required": ["query"],
            },
            handler=search_clipboard_history,
        ),
        ToolDefinition(
            name="restore_clipboard_item",
            description="Copy an older clipboard history item back to the active clipboard by ID.",
            parameters={
                "type": "object",
                "properties": {
                    "item_id": {
                        "type": "integer",
                        "description": "Numeric clipboard history ID to restore.",
                    }
                },
                "required": ["item_id"],
            },
            handler=restore_clipboard_item,
        ),
    ]
