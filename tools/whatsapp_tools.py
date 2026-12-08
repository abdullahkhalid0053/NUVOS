"""WhatsApp Desktop automation tools (open chat, send message, voice/video call, read recent)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
from typing import Any, Callable
import urllib.parse

from config.settings import NuvosSettings
from core.memory import MemoryStore
from tools.registry import ToolDefinition

logger = logging.getLogger("nuvos.tools.whatsapp")

WHATSAPP_AUMID = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"

_SELF_ALIASES = {"", "me", "myself", "my phone", "my whatsapp", "self", "own"}
_COORD_LINE_RE = re.compile(r"\((\d+)\s*,\s*(\d+)\)\s+([a-zA-Z _-]+?)\s+\"([^\"]*)\"")
_URL_RE = re.compile(r"(https?://\S+)")


def normalize_whatsapp_digits(phone: str) -> str:
    """Normalize a phone number into digits without '+' suitable for whatsapp://send."""
    digits = re.sub(r"\D+", "", (phone or "").strip())
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    # Pakistani local mobile format (e.g. 03001234567 -> 923001234567)
    if len(digits) == 11 and digits.startswith("0"):
        digits = "92" + digits[1:]
    return digits


def build_whatsapp_uri(phone_digits: str, message: str = "") -> str:
    """Build a ``whatsapp://send`` deep-link URI for WhatsApp Desktop."""
    base = f"whatsapp://send?phone={phone_digits}"
    if message:
        base += f"&text={urllib.parse.quote(message)}"
    return base


def _extract_whatsapp_window_section(snapshot_text: str) -> str:
    """Return lines inside ``window "...WhatsApp..."`` if present, else full snapshot."""
    lines = (snapshot_text or "").splitlines()
    captured: list[str] = []
    in_wa = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("window "):
            in_wa = "whatsapp" in stripped.lower()
            if in_wa:
                captured.append(line)
            continue
        if in_wa:
            captured.append(line)
    return "\n".join(captured) if captured else (snapshot_text or "")


def find_whatsapp_element(
    snapshot_text: str, labels: tuple[str, ...]
) -> tuple[int, int] | None:
    """Parse Windows-MCP Snapshot output to locate a matching WhatsApp UI element."""
    section = _extract_whatsapp_window_section(snapshot_text)
    lowered_targets = [lbl.strip().lower() for lbl in labels if lbl.strip()]
    want_voice = any("voice" in lbl or "audio" in lbl or lbl == "call" for lbl in lowered_targets)

    candidates: list[tuple[int, int, int, int]] = []
    for line in section.splitlines():
        m = _COORD_LINE_RE.search(line)
        if not m:
            continue
        x, y = int(m.group(1)), int(m.group(2))
        ctrl = m.group(3).strip().lower()
        name = m.group(4).strip().lower()
        if not name:
            continue
        if want_voice and "video" in name:
            continue
        for idx, target in enumerate(lowered_targets):
            if name == target or target in name:
                # Prefer button controls cleanly over generic labels
                ctrl_rank = 0 if "button" in ctrl or "menuitem" in ctrl else 1
                candidates.append((ctrl_rank, idx, x, y))
                break

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, best_x, best_y = candidates[0]
    return (best_x, best_y)


def is_self_recipient(recipient: str, settings: NuvosSettings) -> bool:
    """Return True if *recipient* refers to the owner themselves."""
    norm = (recipient or "").strip().lower()
    owner_norm = (settings.owner_name or "").strip().lower()
    return norm in _SELF_ALIASES or (bool(owner_norm) and norm == owner_norm)


def _resolve_target(
    recipient: str,
    phone_number: str,
    settings: NuvosSettings,
    memory: MemoryStore,
) -> tuple[str, str, bool]:
    owner_digits = normalize_whatsapp_digits(settings.owner_phone_number)
    explicit_digits = normalize_whatsapp_digits(phone_number)
    rec = (recipient or "").strip()

    if explicit_digits:
        is_self = bool(owner_digits and explicit_digits == owner_digits)
        return (rec or phone_number.strip(), explicit_digits, is_self)

    if is_self_recipient(rec, settings):
        label = settings.owner_name or "Me"
        return (label, owner_digits, True)

    contact = memory.get_contact_by_name(rec)
    if contact:
        c_digits = normalize_whatsapp_digits(str(contact.get("phone") or ""))
        c_name = str(contact.get("display_name") or rec)
        is_self = bool(owner_digits and c_digits == owner_digits)
        return (c_name, c_digits, is_self)

    return (rec, "", False)


def _open_uri_or_app(uri: str | None) -> None:
    if uri:
        os.startfile(uri)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{WHATSAPP_AUMID}"])


async def _snapshot_whatsapp(mcp_bridge: Any) -> str:
    return await mcp_bridge.call_tool(
        "win_Snapshot",
        {"use_vision": False, "use_ui_tree": True},
    )


async def _send_prefilled_chat(mcp_bridge: Any) -> bool:
    """Click WhatsApp Send button or press Enter via Windows-MCP."""
    if mcp_bridge is None or not getattr(mcp_bridge, "is_connected", False):
        return False
    await asyncio.sleep(1.5)
    snap = await _snapshot_whatsapp(mcp_bridge)
    send_loc = find_whatsapp_element(snap, ("send",))
    if send_loc is not None:
        await mcp_bridge.call_tool(
            "win_Click",
            {"loc": [send_loc[0], send_loc[1]], "button": "left", "clicks": 1},
        )
        return True
    await mcp_bridge.call_tool("win_Shortcut", {"shortcut": "enter"})
    return True


def build_whatsapp_tools(
    settings: NuvosSettings,
    memory: MemoryStore,
    mcp_bridge: Any = None,
    phone_bridge: Any = None,
    uri_launcher: Callable[[str | None], None] | None = None,
) -> list[ToolDefinition]:
    """Build unified ToolDefinitions for WhatsApp Desktop messaging and calling."""
    launch = uri_launcher or _open_uri_or_app

    def whatsapp_open_chat(
        recipient: str = "",
        phone_number: str = "",
        message: str = "",
    ) -> str:
        if not (recipient or "").strip() and not (phone_number or "").strip():
            launch(None)
            return "Opened WhatsApp Desktop."
        label, digits, _ = _resolve_target(recipient, phone_number, settings, memory)
        if not digits:
            launch(None)
            return (
                f"Opened WhatsApp Desktop, but I don't have a saved phone number for '{label}'. "
                "Tell me their number or say 'save contact' so I can jump straight to their chat."
            )
        uri = build_whatsapp_uri(digits, message.strip())
        launch(uri)
        return f"Opened WhatsApp chat with {label}."

    async def whatsapp_send_message(
        recipient: str,
        message: str,
        phone_number: str = "",
    ) -> str:
        text = (message or "").strip()
        if not text:
            return "Please specify the message text to send on WhatsApp."
        label, digits, _ = _resolve_target(recipient, phone_number, settings, memory)
        if not digits:
            return (
                f"I don't have a phone number for {label}. "
                "Provide phone_number or save the contact first."
            )
        launch(build_whatsapp_uri(digits, text))
        sent = await _send_prefilled_chat(mcp_bridge)
        if sent:
            return f"Sent WhatsApp message to {label}."
        return (
            f"Opened WhatsApp chat with {label} and pre-filled your message "
            "(Windows-MCP UI click is offline—press Enter in WhatsApp to send)."
        )

    async def whatsapp_call(
        recipient: str = "me",
        phone_number: str = "",
        video: bool = False,
        reason: str = "",
    ) -> str:
        label, digits, is_self = _resolve_target(recipient, phone_number, settings, memory)
        if not digits:
            return (
                f"I don't have a phone number for {label}. "
                "Set OWNER_PHONE_NUMBER or save the contact first."
            )

        launch(build_whatsapp_uri(digits))
        mcp_ready = mcp_bridge is not None and getattr(mcp_bridge, "is_connected", False)
        if mcp_ready:
            await asyncio.sleep(1.7)
            snap = await _snapshot_whatsapp(mcp_bridge)
            target_labels = (
                ("video call",) if video else ("voice call", "audio call", "call")
            )
            call_loc = find_whatsapp_element(snap, target_labels)
            if call_loc is not None:
                await mcp_bridge.call_tool(
                    "win_Click",
                    {"loc": [call_loc[0], call_loc[1]], "button": "left", "clicks": 1},
                )
                kind = "video" if video else "voice"
                return f"Calling {label} on WhatsApp ({kind}) now."

        if is_self and phone_bridge is not None and settings.gemini_api_key:
            ring_msg = await phone_bridge.ring_owner_mobile(
                message=reason or "Live call requested from WhatsApp",
                send_push=True,
            )
            url_match = _URL_RE.search(ring_msg)
            call_url = url_match.group(1) if url_match else ""
            if call_url:
                launch(
                    build_whatsapp_uri(
                        digits,
                        f"NUVOS Live Call — tap to talk: {call_url}",
                    )
                )
                await _send_prefilled_chat(mcp_bridge)
                return (
                    "WhatsApp hides the native Call button when messaging your own number on the "
                    "same account, so I sent a one-tap live voice call link directly to your "
                    f"WhatsApp and pinged your phone ({call_url}). To place a native WhatsApp voice "
                    "call to your phone, sign WhatsApp Desktop into a second number (calling any "
                    "other contact works natively right now)."
                )
            return ring_msg

        return (
            f"Opened WhatsApp chat for {label}, but the Call button wasn't visible yet. "
            "Make sure WhatsApp Desktop is signed in and the chat header finished loading."
        )

    async def whatsapp_read_recent() -> str:
        launch(None)
        if mcp_bridge is None or not getattr(mcp_bridge, "is_connected", False):
            return "Opened WhatsApp Desktop, but Windows-MCP is offline so I cannot read the screen yet."
        await asyncio.sleep(1.2)
        snap = await _snapshot_whatsapp(mcp_bridge)
        section = _extract_whatsapp_window_section(snap).strip()
        if not section:
            return "Opened WhatsApp Desktop, but no readable UI tree was returned."
        return section[:2500]

    return [
        ToolDefinition(
            name="whatsapp_open_chat",
            description=(
                "Open WhatsApp Desktop or jump straight to a contact's WhatsApp chat "
                "(optionally pre-filling a message)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": "Contact name (looked up in memory) or 'me'. Leave empty to open WhatsApp.",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "Optional phone number if contact is not saved.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Optional draft text to pre-fill without sending.",
                    },
                },
            },
            handler=whatsapp_open_chat,
        ),
        ToolDefinition(
            name="whatsapp_send_message",
            description="Send a message to a contact (or yourself) using WhatsApp Desktop.",
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": "Contact name or 'me'.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Exact message text to send.",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "Optional phone number if contact is not saved yet.",
                    },
                },
                "required": ["recipient", "message"],
            },
            handler=whatsapp_send_message,
            is_async=True,
        ),
        ToolDefinition(
            name="whatsapp_call",
            description=(
                "Call the owner ('me') or a contact on WhatsApp Desktop (voice or video). "
                "If WhatsApp blocks calling your own number on the same account, automatically "
                "delivers a one-tap live voice call link directly to your WhatsApp chat and phone."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "recipient": {
                        "type": "string",
                        "description": "Contact name or 'me' (defaults to 'me').",
                    },
                    "phone_number": {
                        "type": "string",
                        "description": "Optional phone number if contact is not saved.",
                    },
                    "video": {
                        "type": "boolean",
                        "description": "True for a video call, False for a voice call (default False).",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Optional reason for the call.",
                    },
                },
            },
            handler=whatsapp_call,
            is_async=True,
        ),
        ToolDefinition(
            name="whatsapp_read_recent",
            description="Open WhatsApp Desktop and read recent visible chats/messages from its UI tree.",
            parameters={"type": "object", "properties": {}},
            handler=whatsapp_read_recent,
            is_async=True,
        ),
    ]
