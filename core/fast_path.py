"""Instant local fast-path router for zero-latency responses and direct safe commands."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any

from tools.macros import MacroEngine
from tools.registry import ToolRegistry


@dataclass
class FastPathPlan:
    """Resolved zero-LLM action plan (direct text reply or immediate tool calls)."""

    direct_reply: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


_GREETINGS = {
    "hi",
    "hello",
    "hey",
    "hey nuvos",
    "nuvos",
    "yo",
    "sup",
    "good morning",
    "good afternoon",
    "good evening",
}

_IDENTITY_QUERIES = {
    "what is your name",
    "what's your name",
    "whats your name",
    "who are you",
}

_HOW_ARE_YOU = {
    "how are you",
    "how are you doing",
    "how's it going",
    "hows it going",
}

_TIME_QUERIES = {
    "what time is it",
    "what's the time",
    "whats the time",
    "what time is it now",
    "current time",
    "time",
}

_DATE_QUERIES = {
    "what is the date",
    "what's the date",
    "whats today's date",
    "whats todays date",
    "what day is today",
    "today's date",
    "todays date",
    "date",
}

_BATTERY_QUERIES = {
    "check battery",
    "battery",
    "battery status",
    "check my battery",
    "how much battery",
    "check battery status",
}

_VOLUME_QUERIES = {
    "check volume",
    "get volume",
    "what is my volume",
    "whats my volume",
    "volume",
}

_MUTE_QUERIES = {"mute", "mute audio", "mute sound", "mute volume"}
_UNMUTE_QUERIES = {"unmute", "unmute audio", "unmute sound", "unmute volume"}

_BRIGHTNESS_QUERIES = {
    "check brightness",
    "get brightness",
    "what is my brightness",
    "brightness",
}

_LOCK_QUERIES = {
    "lock screen",
    "lock my pc",
    "lock computer",
    "lock laptop",
    "lock the screen",
}

_STATUS_QUERIES = {
    "i'm free",
    "i'm free now",
    "im free",
    "im free now",
    "i am free",
    "set status available",
    "going to class",
    "in class",
    "going to sleep",
    "i'm sleeping",
    "im sleeping",
    "busy",
}

_PHONE_RING_QUERIES = {
    "ring my phone",
    "call my phone",
    "get mobile call link",
    "mobile call link",
}

_WHATSAPP_CALL_ME_QUERIES = {
    "call me",
    "call me on whatsapp",
    "whatsapp call me",
    "call me whatsapp",
    "ring me on whatsapp",
}
_WHATSAPP_OPEN_QUERIES = {"open whatsapp", "whatsapp", "launch whatsapp"}
_WHATSAPP_READ_QUERIES = {
    "check my whatsapp",
    "check whatsapp",
    "read my whatsapp",
    "read whatsapp messages",
}
_ANALYZE_SCREEN_QUERIES = {
    "analyze screen",
    "analyze my screen",
    "what's on my screen",
    "whats on my screen",
    "what is on my screen",
    "read my screen",
}
_SCREENSHOT_QUERIES = {
    "take a screenshot",
    "take screenshot",
    "capture screenshot",
    "screenshot",
}
_POMODORO_QUERIES = {
    "start pomodoro",
    "pomodoro",
    "start a pomodoro",
    "start focus session",
}
_LIST_REMINDERS_QUERIES = {
    "list reminders",
    "my reminders",
    "show reminders",
    "check reminders",
}
_SYSTEM_HEALTH_QUERIES = {
    "system health",
    "pc health",
    "check system health",
    "check pc health",
    "computer health",
}
_TOP_PROCESSES_QUERIES = {
    "top processes",
    "what is using ram",
    "whats using ram",
    "what is using cpu",
    "whats using cpu",
}
_NETWORK_STATUS_QUERIES = {
    "check internet",
    "check network",
    "network status",
    "internet status",
    "check ping",
}


def match_fast_path(
    user_text: str,
    owner_name: str,
    registry: ToolRegistry,
    macros: MacroEngine,
) -> FastPathPlan | None:
    """Return an instant local plan for common unambiguous requests, or None for LLM."""
    raw = (user_text or "").strip()
    if not raw or len(raw) > 90:
        return None

    low = re.sub(r"[?!.,]+$", "", raw.lower()).strip()
    low = re.sub(r"\s+", " ", low)
    name = (owner_name or "there").strip()

    def _has(tool_name: str) -> bool:
        return registry.get(tool_name) is not None

    if low in _GREETINGS:
        return FastPathPlan(direct_reply=f"Hey {name}! What can I do for you?")
    if low in _IDENTITY_QUERIES:
        return FastPathPlan(
            direct_reply="I'm NUVOS, your Windows AI agent. Tell me anything to run on your PC or phone."
        )
    if low in _HOW_ARE_YOU:
        return FastPathPlan(direct_reply=f"Doing great, {name}—all systems online and ready.")
    if low in _TIME_QUERIES:
        now_str = datetime.now().strftime("%I:%M %p").lstrip("0")
        return FastPathPlan(direct_reply=f"It's {now_str}.")
    if low in _DATE_QUERIES:
        return FastPathPlan(
            direct_reply=datetime.now().strftime("Today is %A, %B %d, %Y.")
        )

    if (
        "battery" in low
        and "volume" in low
        and "brightness" in low
        and _has("get_battery_status")
        and _has("get_volume")
        and _has("get_brightness")
    ):
        return FastPathPlan(
            tool_calls=[
                ("get_battery_status", {}),
                ("get_volume", {}),
                ("get_brightness", {}),
            ]
        )

    if low in _BATTERY_QUERIES and _has("get_battery_status"):
        return FastPathPlan(tool_calls=[("get_battery_status", {})])

    m_vol = re.match(r"^(?:set\s+|change\s+)?volume(?:\s+to)?\s+(\d{1,3})\s*%?$", low)
    if m_vol and _has("set_volume"):
        level = max(0, min(100, int(m_vol.group(1))))
        return FastPathPlan(tool_calls=[("set_volume", {"level": level})])

    if low in _VOLUME_QUERIES and _has("get_volume"):
        return FastPathPlan(tool_calls=[("get_volume", {})])

    if low in _MUTE_QUERIES and _has("toggle_mute"):
        return FastPathPlan(tool_calls=[("toggle_mute", {"mute": True})])

    if low in _UNMUTE_QUERIES and _has("toggle_mute"):
        return FastPathPlan(tool_calls=[("toggle_mute", {"mute": False})])

    m_br = re.match(
        r"^(?:set\s+|change\s+)?brightness(?:\s+to)?\s+(\d{1,3})\s*%?$", low
    )
    if m_br and _has("set_brightness"):
        level = max(0, min(100, int(m_br.group(1))))
        return FastPathPlan(tool_calls=[("set_brightness", {"level": level})])

    if low in _BRIGHTNESS_QUERIES and _has("get_brightness"):
        return FastPathPlan(tool_calls=[("get_brightness", {})])

    if low in _LOCK_QUERIES and _has("lock_screen"):
        return FastPathPlan(tool_calls=[("lock_screen", {})])

    m_macro = re.match(
        r"^(?:(?:start|run|launch|activate|enable)\s+)?(coding|study|meeting|chill)\s+mode$",
        low,
    )
    if m_macro and _has("run_macro"):
        macro = macros.find_macro(f"{m_macro.group(1)} mode")
        if macro:
            return FastPathPlan(tool_calls=[("run_macro", {"name": macro["name"]})])

    if low in _STATUS_QUERIES and _has("set_my_status"):
        return FastPathPlan(tool_calls=[("set_my_status", {"activity": raw})])

    if low in _PHONE_RING_QUERIES and _has("get_mobile_call_link"):
        return FastPathPlan(
            tool_calls=[("get_mobile_call_link", {"mode": "outbound_owner"})]
        )

    if low in _WHATSAPP_CALL_ME_QUERIES and _has("whatsapp_call"):
        return FastPathPlan(tool_calls=[("whatsapp_call", {"recipient": "me"})])

    if low in _WHATSAPP_OPEN_QUERIES and _has("whatsapp_open_chat"):
        return FastPathPlan(tool_calls=[("whatsapp_open_chat", {})])

    if low in _WHATSAPP_READ_QUERIES and _has("whatsapp_read_recent"):
        return FastPathPlan(tool_calls=[("whatsapp_read_recent", {})])

    if low in _ANALYZE_SCREEN_QUERIES and _has("analyze_screen"):
        return FastPathPlan(tool_calls=[("analyze_screen", {})])

    if low in _SCREENSHOT_QUERIES and _has("capture_screenshot"):
        return FastPathPlan(tool_calls=[("capture_screenshot", {})])

    if low in _POMODORO_QUERIES and _has("start_pomodoro"):
        return FastPathPlan(tool_calls=[("start_pomodoro", {})])

    if low in _LIST_REMINDERS_QUERIES and _has("list_reminders"):
        return FastPathPlan(tool_calls=[("list_reminders", {})])

    if low in _SYSTEM_HEALTH_QUERIES and _has("get_system_health"):
        return FastPathPlan(tool_calls=[("get_system_health", {})])

    if low in _TOP_PROCESSES_QUERIES and _has("get_top_processes"):
        return FastPathPlan(tool_calls=[("get_top_processes", {})])

    if low in _NETWORK_STATUS_QUERIES and _has("check_network_status"):
        return FastPathPlan(tool_calls=[("check_network_status", {})])

    return None
