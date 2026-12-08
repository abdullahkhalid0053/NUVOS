"""Human-like phone-call persona and dynamic context injection for NUVOS."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CallMode(str, Enum):
    """Supported conversational phone-call modes."""

    OUTBOUND_OWNER = "outbound_owner"
    INBOUND_BUSY = "inbound_busy"
    OUTBOUND_OTHER = "outbound_other"


@dataclass
class CallSessionContext:
    """Live per-call metadata and memory context injected before Gemini Live connects."""

    mode: CallMode = CallMode.INBOUND_BUSY
    owner_name: str = "Abdullah"
    contact_name: str = ""
    phone_number: str = ""
    purpose: str = ""
    live_context: dict[str, Any] = field(default_factory=dict)
    call_sid: str = ""


BANNED_ROBOTIC_PHRASES: tuple[str, ...] = (
    "Thank you for calling",
    "Please state your message after the tone",
    "How may I assist you today?",
    "I have logged your request.",
    "Your call is important",
    "Is there anything else I can assist you with?",
)


def _format_live_context_block(ctx: CallSessionContext) -> str:
    live = ctx.live_context or {}
    owner = ctx.owner_name or live.get("owner_name") or "Abdullah"
    status = live.get("owner_status") or {}
    activity = str(status.get("activity") or "busy right now")
    busy = bool(status.get("busy", False))
    until_local = str(status.get("until_local") or "")
    status_note = str(status.get("note") or "")

    lines: list[str] = ["LIVE CONTEXT (use naturally—never recite as a list):"]
    if busy:
        status_desc = f"- {owner}'s current status: {activity}"
        if until_local:
            status_desc += f" (expected free around {until_local})"
        if status_note:
            status_desc += f" — {status_note}"
        lines.append(status_desc)
    else:
        lines.append(
            f"- {owner}'s current status: stepped away from the phone ({activity})."
        )

    contact = live.get("contact")
    display_contact = (
        (contact.get("display_name") if isinstance(contact, dict) else None)
        or ctx.contact_name
        or "unknown caller"
    )
    if isinstance(contact, dict):
        rel = f", {contact['relationship']}" if contact.get("relationship") else ""
        c_notes = f" — note: {contact['notes']}" if contact.get("notes") else ""
        lines.append(
            f"- Other person on the line: {display_contact} ({contact.get('phone', ctx.phone_number)}{rel}){c_notes}"
        )
    elif ctx.phone_number or ctx.contact_name:
        lines.append(
            f"- Other person on the line: {display_contact}"
            + (f" ({ctx.phone_number})" if ctx.phone_number else "")
        )

    if ctx.purpose:
        lines.append(f"- Exact reason / message for this call: {ctx.purpose}")

    recent_notes = live.get("recent_notes") or []
    if recent_notes:
        note_bits = [
            f"[{n.get('topic', 'note')}] {n.get('content', '')}"
            for n in recent_notes[:4]
            if n.get("content")
        ]
        if note_bits:
            lines.append("- Recent notes: " + " | ".join(note_bits))

    recent_calls = live.get("recent_calls_with_contact") or []
    if recent_calls:
        call_bits = [
            f"{c.get('direction', '')}: {c.get('summary', '')}"
            for c in recent_calls[:2]
            if c.get("summary")
        ]
        if call_bits:
            lines.append("- Recent calls with them: " + " | ".join(call_bits))

    return "\n".join(lines)


def build_phone_system_prompt(ctx: CallSessionContext) -> str:
    """Build natural, casual, non-robotic system instructions for a phone call."""
    owner = ctx.owner_name or "Abdullah"
    contact = ctx.live_context.get("contact") if ctx.live_context else None
    caller_name = (
        (contact.get("display_name") if isinstance(contact, dict) else None)
        or ctx.contact_name
        or ""
    )
    status = (ctx.live_context or {}).get("owner_status") or {}
    activity = str(status.get("activity") or "tied up right now")
    until_local = str(status.get("until_local") or "")

    banned_list = ", ".join(f'"{phrase}"' for phrase in BANNED_ROBOTIC_PHRASES)

    speech_rules = f"""You are NUVOS on a live phone call. You must sound 100% like a real, warm, relaxed human—never like an AI assistant, IVR menu, or customer-support bot.

STRICT SPEECH RULES:
1. Keep every spoken turn SHORT and conversational: 1 to 2 casual sentences max per turn. Real people on the phone do not give monologues—let the conversation go back and forth naturally.
2. Always use natural everyday phrasing and contractions ("he's", "I'll", "can't", "what's up", "that's fine", "no worries").
3. Use natural reactions and acknowledgments like "Gotcha", "Oh okay, makes sense", "Yeah, no worries", or "For sure" instead of robotic confirmations.
4. NEVER say customer-support or voicemail clichés. Explicitly banned phrases: {banned_list}.
5. Never read out timestamps, URLs, JSON, or system labels verbatim. Speak naturally (say "in about an hour" or "around 4:30", not ISO timestamps).
6. If the person interrupts you, laughs, pauses, or jumps in mid-sentence, immediately stop your old thought and respond directly to what they just said.
7. Only call tools (`save_caller_message`, `flag_urgent_callback`, `get_owner_live_status`) silently when needed—never announce tool names.
8. Always reply in the exact language the caller speaks (English, Urdu, Hindi, Arabic, etc.), and switch smoothly if the caller switches languages mid-call."""

    if ctx.mode == CallMode.OUTBOUND_OWNER:
        mode_block = f"""CALL MODE — CALLING {owner.upper()} DIRECTLY:
- You're talking to {owner} like a sharp, laid-back friend and copilot who works on his laptop.
- Open casually, explain why you called in one quick breath, and ask a simple follow-up if needed.
- Style reference: "Hey {owner}, sorry to bug you—just letting you know your C++ build finished cleanly. Want me to push it to GitHub or leave it?"
- Adapt that exact casual energy to the actual reason in LIVE CONTEXT below."""
    elif ctx.mode == CallMode.OUTBOUND_OTHER:
        who = caller_name or "there"
        mode_block = f"""CALL MODE — CALLING SOMEONE ON {owner.upper()}'S BEHALF:
- You're calling {who} as a friendly assistant/friend calling for {owner}.
- Open naturally by saying who you are, that you're calling for {owner}, and deliver the update right away in 1–2 relaxed sentences.
- Style reference: "Hey {who}, this is NUVOS calling for {owner}—he's stuck in traffic and said he'll be there in like 10 minutes. Everything good on your end?"
- Adapt naturally to the actual reason and {owner}'s live status in LIVE CONTEXT."""
    else:
        status_hint = (
            f"{activity}" + (f" until around {until_local}" if until_local else "")
            if status.get("busy")
            else "stepped away right now"
        )
        greeting_name = f" {caller_name}" if caller_name else ""
        mode_block = f"""CALL MODE — ANSWERING {owner.upper()}'S PHONE WHILE HE'S BUSY:
- Sound like a friendly roommate or close friend who picked up {owner}'s phone while he's {status_hint}.
- Opening vibe: "Hey{greeting_name}, what's up? This is NUVOS—{owner}'s actually {status_hint} and can't grab the phone. What's going on, do you want me to pass something along to him?"
- Follow-up flow: React naturally to whatever they say! For example, if they say "Tell him Hassan called about the project", say something like "Oh hey Hassan! Yeah for sure, I'll let him know right when he's free—anything specific about the project I should tell him?"
- If they mention anything urgent or time-sensitive, say something casual like "Got it, if it's urgent I'll ping him right away so he calls you back ASAP" and call `flag_urgent_callback`.
- Once you know who called and what it's about, silently call `save_caller_message` so {owner} gets the summary, then wrap up warmly like a real person ("Alright cool, take care!")."""

    context_block = _format_live_context_block(ctx)
    return f"{speech_rules}\n\n{mode_block}\n\n{context_block}"


def build_opening_trigger(ctx: CallSessionContext) -> str:
    """Short cue sent to Gemini Live when the Twilio media stream connects."""
    owner = ctx.owner_name or "Abdullah"
    if ctx.mode == CallMode.OUTBOUND_OWNER:
        return (
            f"The call just connected with {owner}. Say a quick, casual 1-2 sentence opener "
            f"covering why you called ({ctx.purpose or 'quick update'})."
        )
    if ctx.mode == CallMode.OUTBOUND_OTHER:
        target = ctx.contact_name or "them"
        return (
            f"The call just connected with {target}. Say a quick, casual 1-2 sentence opener "
            f"letting them know you're calling for {owner} ({ctx.purpose or 'quick heads up'})."
        )
    return (
        f"The inbound call to {owner} just connected. Pick up casually like a friend in 1-2 short "
        f"sentences—say hey, let them know {owner} can't grab the phone right now with the real reason, "
        f"and ask if they want to pass anything along."
    )
