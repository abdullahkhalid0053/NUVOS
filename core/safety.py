"""Two-tier voice safety gate for NUVOS."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Any

from core.events import ActivityEvent, AgentState, EventBus

logger = logging.getLogger("nuvos.safety")


class SafetyTier(str, Enum):
    SAFE = "SAFE"
    DESTRUCTIVE = "DESTRUCTIVE"


@dataclass(frozen=True)
class SafetyDecision:
    tier: SafetyTier
    reason: str
    spoken_prompt: str = ""


_READONLY_PS_PREFIXES = (
    "get-",
    "ls",
    "dir",
    "pwd",
    "whoami",
    "hostname",
    "echo",
    "write-output",
    "ipconfig",
    "test-path",
    "select-string",
    "measure-object",
    "where-object",
    "sort-object",
    "select-object",
    "format-table",
    "format-list",
)

_DESTRUCTIVE_PS_PATTERN = re.compile(
    r"(?i)\b("
    r"remove-item|rm|del|erase|rmdir|rd|ri|"
    r"stop-process|kill|taskkill|"
    r"stop-computer|restart-computer|shutdown|"
    r"format-|clear-content|clear-item|clear-recyclebin|"
    r"reg(\.exe)?\s+(add|delete|import|restore)|"
    r"set-itemproperty|new-itemproperty|remove-itemproperty|remove-itemproperty|"
    r"invoke-expression|iex|net\s+user|bcdedit|diskpart|sfc|dism|"
    r"set-executionpolicy|uninstall-|disable-"
    r")\b"
)

_SENSITIVE_UI_PATTERN = re.compile(
    r"(?i)\b(send\s+email|send\s+message|delete|permanently|empty\s+trash|submit\s+order|checkout)\b"
)

_AFFIRMATIVE_RE = re.compile(
    r"(?i)(?:^|[\W_])("
    r"confirm|confirmed|yes|yeah|yep|yup|proceed|do it|go ahead|affirmative|sure|"
    r"haan|han|ji|jee|theek|karo|kar do|ہاں|جی|ٹھیک|کرو|کر دو"
    r")(?=$|[\W_])"
)
_NEGATIVE_RE = re.compile(
    r"(?i)(?:^|[\W_])("
    r"no|nope|cancel|stop|abort|don't|do not|negative|never mind|"
    r"nahi|nahin|mat|ruko|نہیں|مت|رکو"
    r")(?=$|[\W_])"
)


def is_affirmative_reply(transcript: str) -> bool:
    """Return True if user clearly confirmed and did not include negative keywords."""
    text = (transcript or "").strip()
    if not text:
        return False
    if _NEGATIVE_RE.search(text):
        return False
    return bool(_AFFIRMATIVE_RE.search(text))


class SafetyGate:
    """Classifies tool calls into SAFE vs DESTRUCTIVE and asks voice or UI confirmation."""

    def __init__(self) -> None:
        self._ui_confirm_event = threading.Event()
        self._ui_confirm_value: bool | None = None

    def resolve_ui_confirmation(self, approved: bool) -> None:
        """Allow the Command Center UI Confirm/Cancel buttons to resolve a pending prompt."""
        self._ui_confirm_value = bool(approved)
        self._ui_confirm_event.set()

    @staticmethod
    def _classify_powershell(command: str) -> SafetyDecision:
        cmd = (command or "").strip()
        if not cmd:
            return SafetyDecision(SafetyTier.SAFE, "Empty PowerShell command.")

        if _DESTRUCTIVE_PS_PATTERN.search(cmd):
            return SafetyDecision(
                SafetyTier.DESTRUCTIVE,
                "PowerShell command contains mutating or destructive operations.",
                "This PowerShell command modifies or deletes system items. Say confirm or yes to run it.",
            )

        # Split pipeline/semicolon segments and check if every segment starts with read-only verbs
        segments = [s.strip() for s in re.split(r"[;|&\n]+", cmd) if s.strip()]
        all_readonly = bool(segments) and all(
            seg.lower().startswith(_READONLY_PS_PREFIXES) for seg in segments
        )
        # Also block output redirection (> or >>) in read-only classification
        has_redirect = bool(re.search(r"(^|[^>])>{1,2}", cmd))
        if all_readonly and not has_redirect:
            return SafetyDecision(SafetyTier.SAFE, "Read-only PowerShell inspection.")

        return SafetyDecision(
            SafetyTier.DESTRUCTIVE,
            "Unrecognized non-read-only PowerShell command.",
            "I am about to run a PowerShell command that may change system state. Say confirm or yes to proceed.",
        )

    def classify(self, tool_name: str, args: dict[str, Any] | None = None) -> SafetyDecision:
        args = args or {}

        # Windows-MCP destructive checks
        if tool_name == "win_FileSystem":
            mode = str(args.get("mode", "")).strip().lower()
            if mode == "delete":
                target = args.get("path") or args.get("target") or "the selected path"
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"File deletion requested ({target}).",
                    f"I am about to delete {target}. Say confirm or yes to continue.",
                )

        if tool_name == "win_Process":
            mode = str(args.get("mode", "")).strip().lower()
            if mode == "kill":
                target = args.get("name") or args.get("pid") or "the process"
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Process termination requested ({target}).",
                    f"I am about to terminate process {target}. Say confirm or yes to proceed.",
                )

        if tool_name == "win_Registry":
            mode = str(args.get("mode", "")).strip().lower()
            if mode in {"set", "delete"}:
                path = args.get("path") or "Windows Registry"
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Registry {mode} requested on {path}.",
                    f"I am about to {mode} a Windows Registry value. Say confirm or yes to proceed.",
                )

        if tool_name == "win_PowerShell":
            command = str(args.get("command") or args.get("script") or "")
            return self._classify_powershell(command)

        if tool_name in {"win_Click", "win_Type", "win_Shortcut"}:
            combined = " ".join(
                str(args.get(k, ""))
                for k in ("label", "text", "shortcut", "keys")
                if args.get(k) is not None
            )
            if _SENSITIVE_UI_PATTERN.search(combined):
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Sensitive UI action detected: {combined}",
                    "This action looks like it sends or deletes something. Say confirm or yes to continue.",
                )

        # Custom tools destructive checks
        if tool_name == "system_power":
            action = str(args.get("action", "")).strip().lower()
            if action in {"shutdown", "restart", "sleep", "hibernate"}:
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Power action requested: {action}.",
                    f"I am about to {action} your laptop. Say confirm or yes within 8 seconds.",
                )

        if tool_name == "organize_folder":
            dry_run = bool(args.get("dry_run", False))
            if not dry_run:
                folder = args.get("folder", "Downloads")
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Moving files in {folder}.",
                    f"I am about to organize loose files in {folder} into subfolders. Say confirm or yes to proceed.",
                )

        if tool_name == "call_owner":
            msg = str(args.get("message") or "").strip()
            return SafetyDecision(
                SafetyTier.DESTRUCTIVE,
                f"Outbound call to owner ({msg[:60]}).",
                "I'm about to call your phone. Say confirm or yes to place the call.",
            )

        if tool_name == "call_person":
            recipient = str(args.get("recipient") or args.get("phone_number") or "that contact").strip()
            msg = str(args.get("message") or "").strip()
            return SafetyDecision(
                SafetyTier.DESTRUCTIVE,
                f"Outbound call to {recipient} ({msg[:60]}).",
                f"I'm about to call {recipient} on your behalf. Say confirm or yes to dial.",
            )

        if tool_name == "whatsapp_send_message":
            rec = str(args.get("recipient") or "").strip()
            if rec.lower() not in {"", "me", "myself", "my phone", "my whatsapp", "self"}:
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Send WhatsApp message to {rec}.",
                    f"I'm about to send a WhatsApp message to {rec}. Say confirm or yes to send.",
                )

        if tool_name == "whatsapp_call":
            rec = str(args.get("recipient") or "").strip()
            if rec.lower() not in {"", "me", "myself", "my phone", "my whatsapp", "self"}:
                return SafetyDecision(
                    SafetyTier.DESTRUCTIVE,
                    f"Place WhatsApp call to {rec}.",
                    f"I'm about to call {rec} on WhatsApp. Say confirm or yes to call.",
                )

        return SafetyDecision(SafetyTier.SAFE, "Safe action.")

    def request_confirmation(
        self,
        decision: SafetyDecision,
        tts: Any,
        stt: Any,
        events: EventBus,
        timeout: float = 8.0,
        cancel_event: Any = None,
    ) -> bool:
        """Speak the confirmation prompt and listen for 'Confirm'/'Yes' or UI button click."""
        logger.warning("SafetyGate triggered: %s", decision.reason)
        self._ui_confirm_value = None
        self._ui_confirm_event.clear()

        events.set_state(
            AgentState.CONFIRMING,
            detail=f"Confirm? {decision.reason}",
        )
        events.emit_activity(
            ActivityEvent(
                kind="confirm",
                title="Confirmation Required",
                body=decision.reason,
                status="pending",
            )
        )

        # Bridge UI confirmation button directly to TTS/STT cancellation
        bridge_stop = threading.Event()
        stt_cancel_event = threading.Event()

        def _watch_ui_or_cancel() -> None:
            while not bridge_stop.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    stt_cancel_event.set()
                    if tts is not None:
                        tts.stop()
                    return
                if self._ui_confirm_event.is_set():
                    stt_cancel_event.set()
                    if tts is not None:
                        tts.stop()
                    if stt is not None:
                        stt.stop_recording()
                    return
                bridge_stop.wait(0.05)

        watcher = threading.Thread(
            target=_watch_ui_or_cancel,
            name="nuvos-safety-ui-watch",
            daemon=True,
        )
        watcher.start()

        try:
            if tts is not None and not self._ui_confirm_event.is_set():
                tts.speak_blocking(decision.spoken_prompt, cancel_event=stt_cancel_event)

            if self._ui_confirm_event.is_set() and self._ui_confirm_value is not None:
                return bool(self._ui_confirm_value)

            if cancel_event is not None and cancel_event.is_set():
                return False

            if stt is None:
                if self._ui_confirm_event.wait(timeout=timeout) and self._ui_confirm_value is not None:
                    return bool(self._ui_confirm_value)
                logger.warning("No STT engine available for voice confirmation; denying.")
                return False

            transcript = stt.record_and_transcribe(
                max_seconds=timeout,
                silence_timeout=1.4,
                cancel_event=stt_cancel_event,
                emit_listening_state=False,
            )
            if self._ui_confirm_event.is_set() and self._ui_confirm_value is not None:
                return bool(self._ui_confirm_value)

            approved = is_affirmative_reply(transcript)
            logger.info(
                "Safety confirmation reply=%r -> approved=%s",
                transcript,
                approved,
            )
            return approved
        finally:
            bridge_stop.set()
            watcher.join(timeout=0.3)
