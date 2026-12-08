"""Unified tool registry merging local Python tools and Windows-MCP tools."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from core.mcp_bridge import MCPToolSpec, WindowsMCPBridge

logger = logging.getLogger("nuvos.registry")


@dataclass
class ToolDefinition:
    """Unified tool descriptor for LLM function calling."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    is_async: bool = False
    source: str = "custom"


class ToolRegistry:
    """Stores and dispatches all custom and MCP tools."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    @property
    def tools(self) -> list[ToolDefinition]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool

    def register_many(self, tools: list[ToolDefinition]) -> None:
        for tool in tools:
            self.register(tool)

    def register_mcp_tools(
        self,
        mcp_tools: list[MCPToolSpec],
        bridge: WindowsMCPBridge,
    ) -> None:
        """Register or refresh all dynamic tools from Windows-MCP."""
        # Remove stale MCP entries first
        for key in [k for k, v in self._tools.items() if v.source == "windows-mcp"]:
            del self._tools[key]

        for spec in mcp_tools:
            tool_name = spec.name

            async def _mcp_caller(_name: str = tool_name, **kwargs: Any) -> str:
                return await bridge.call_tool(_name, kwargs)

            self.register(
                ToolDefinition(
                    name=tool_name,
                    description=spec.description or f"Windows-MCP tool {spec.original_name}",
                    parameters=spec.input_schema,
                    handler=_mcp_caller,
                    is_async=True,
                    source="windows-mcp",
                )
            )

    def export_schemas(self) -> list[dict[str, Any]]:
        """Return tool descriptors suitable for LLMRouter."""
        return [
            {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            }
            for t in self._tools.values()
        ]

    _TOOL_GROUPS: dict[str, set[str]] = {
        "hardware": {
            "get_brightness",
            "set_brightness",
            "get_volume",
            "set_volume",
            "toggle_mute",
            "toggle_wireless",
            "get_battery_status",
            "lock_screen",
            "system_power",
        },
        "workspace": {
            "read_clipboard",
            "write_clipboard",
            "summarize_clipboard",
            "get_clipboard_history",
            "search_clipboard_history",
            "restore_clipboard_item",
            "search_files",
            "organize_folder",
        },
        "web": {
            "play_youtube",
            "google_search",
            "open_url",
            "summarize_webpage",
        },
        "memory": {
            "remember_preference",
            "remember_folder_path",
            "remember_app_alias",
            "recall_memory",
            "set_my_status",
            "get_my_status",
            "save_contact",
        },
        "phone": {
            "call_owner",
            "call_person",
            "get_mobile_call_link",
            "get_recent_calls",
            "start_phone_bridge",
            "preview_call_persona",
        },
        "macros": {
            "list_macros",
            "run_macro",
            "save_macro",
        },
        "whatsapp": {
            "whatsapp_open_chat",
            "whatsapp_send_message",
            "whatsapp_call",
            "whatsapp_read_recent",
        },
        "vision": {
            "analyze_screen",
            "capture_screenshot",
        },
        "scheduler": {
            "set_reminder",
            "start_pomodoro",
            "list_reminders",
            "cancel_reminder",
        },
        "diagnostics": {
            "get_system_health",
            "get_top_processes",
            "check_network_status",
        },
    }

    _GROUP_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
        (
            "hardware",
            (
                "battery",
                "volume",
                "sound",
                "audio",
                "mute",
                "unmute",
                "speaker",
                "brightness",
                "screen",
                "wifi",
                "wi-fi",
                "bluetooth",
                "lock",
                "sleep",
                "shutdown",
                "shut down",
                "restart",
                "reboot",
                "power",
                "awaz",
                "aawaz",
                "roshni",
                "band karo",
                "بیٹری",
                "والیوم",
                "آواز",
                "روشنی",
            ),
        ),
        (
            "workspace",
            (
                "clipboard",
                "clipboard history",
                "copied",
                "copy",
                "paste",
                "file",
                "files",
                "folder",
                "folders",
                "directory",
                "downloads",
                "desktop",
                "documents",
                "organize",
                "clean",
                "sort",
                "search file",
                "find file",
                "kholo",
                "کھولو",
                "فائل",
                "فولڈر",
            ),
        ),
        (
            "web",
            (
                "youtube",
                "video",
                "play",
                "music",
                "song",
                "search",
                "google",
                "web",
                "website",
                "url",
                "http",
                "link",
                "page",
                "browser",
                "chrome",
                "edge",
                "summarize",
                "chalao",
                "چلاؤ",
                "یوٹیوب",
            ),
        ),
        (
            "memory",
            (
                "remember",
                "memory",
                "recall",
                "prefer",
                "preference",
                "alias",
                "status",
                "busy",
                "in class",
                "sleeping",
                "free now",
                "available",
                "contact",
                "phone number",
                "save number",
                "yaad",
                "یاد",
            ),
        ),
        (
            "phone",
            (
                "call",
                "phone",
                "ring",
                "dial",
                "persona",
                "bridge",
                "mobile",
                "voicemail",
                "recent call",
                "فون",
                "کال",
            ),
        ),
        (
            "macros",
            (
                "macro",
                "macros",
                "coding mode",
                "study mode",
                "meeting mode",
                "chill mode",
                "workflow",
            ),
        ),
        (
            "whatsapp",
            (
                "whatsapp",
                "whats app",
                "wa ",
                "message",
                "text ",
                "call me",
                "واٹس ایپ",
                "میسج",
                "کال",
            ),
        ),
        (
            "vision",
            (
                "on my screen",
                "see my screen",
                "read my screen",
                "analyze screen",
                "analyze my screen",
                "what's on my screen",
                "whats on my screen",
                "screenshot",
                "screen shot",
                "اسکرین",
            ),
        ),
        (
            "scheduler",
            (
                "remind",
                "reminder",
                "reminders",
                "timer",
                "alarm",
                "pomodoro",
                "focus session",
                "یاد دہانی",
            ),
        ),
        (
            "diagnostics",
            (
                "cpu",
                "ram",
                "memory usage",
                "disk space",
                "storage",
                "system health",
                "pc health",
                "performance",
                "top processes",
                "slow pc",
                "internet",
                "network",
                "ping",
                "latency",
                "uptime",
            ),
        ),
        (
            "windows_mcp",
            (
                "open ",
                "launch",
                "close ",
                "click",
                "tap",
                "type",
                "press",
                "hotkey",
                "shortcut",
                "scroll",
                "drag",
                "window",
                "windows",
                "screenshot",
                "snapshot",
                "screen",
                "desktop",
                "app",
                "program",
                "notepad",
                "calculator",
                "terminal",
                "cmd",
                "powershell",
                "explorer",
                "settings",
                "task manager",
                "process",
                "kill",
                "registry",
                "notification",
                "display",
                "monitor",
                "move",
                "resize",
                "minimize",
                "maximize",
                "scrape",
                "file",
                "folder",
                "run ",
                "create ",
                "delete ",
                "rename ",
                "write ",
                "kholo",
                "band karo",
                "کھولو",
                "بند کرو",
            ),
        ),
    )

    def select_schemas_for_query(
        self, query: str, has_history: bool = False
    ) -> list[dict[str, Any]]:
        """Return only relevant tool schemas for *query* to minimize prompt latency."""
        text = (query or "").strip().lower()
        if not text:
            return []

        words = re.findall(r"[a-z0-9']+", text)
        follow_up_tokens = {"it", "that", "this", "again", "undo", "stop", "retry", "same"}
        if has_history and len(words) <= 6 and any(w in follow_up_tokens for w in words):
            return self.export_schemas()

        matched_groups: set[str] = set()
        for group_name, kws in self._GROUP_KEYWORDS:
            for kw in kws:
                if kw in text:
                    matched_groups.add(group_name)
                    break

        extra_tool_names: set[str] = set()
        if not matched_groups:
            if any(ord(ch) > 127 for ch in text):
                # Non-English script fallback: keep compact custom tool groups + win_App.
                matched_groups.update(
                    {
                        "hardware",
                        "workspace",
                        "web",
                        "memory",
                        "phone",
                        "macros",
                        "whatsapp",
                        "vision",
                        "scheduler",
                        "diagnostics",
                    }
                )
                extra_tool_names.add("win_App")
            else:
                # Pure English Q&A / chat prompt needs zero tool declarations.
                return []

        allowed_names: set[str] = set(extra_tool_names)
        for grp in matched_groups:
            allowed_names.update(self._TOOL_GROUPS.get(grp, ()))

        selected: list[dict[str, Any]] = []
        for tool in self._tools.values():
            if tool.name in allowed_names or (
                "windows_mcp" in matched_groups and tool.source == "windows-mcp"
            ):
                selected.append(
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    }
                )
        return selected

    async def execute(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Execute a registered tool cleanly and return a string result."""
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: Unknown tool '{name}'."

        args = dict(arguments or {})
        try:
            if tool.is_async or inspect.iscoroutinefunction(tool.handler):
                result = await tool.handler(**args)
            else:
                result = await asyncio.to_thread(tool.handler, **args)
            return str(result) if result is not None else "Done."
        except TypeError as exc:
            logger.warning("Argument mismatch for tool %s (%s): %s", name, args, exc)
            return f"Error calling {name}: invalid arguments ({exc})."
        except Exception as exc:
            logger.exception("Execution failed for tool %s", name)
            return f"Error executing {name}: {exc}"
