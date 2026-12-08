"""Thread-safe agent state machine and event bus for NUVOS."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class AgentState(str, Enum):
    """Visual and logical states displayed in the NUVOS HUD."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"
    CONFIRMING = "CONFIRMING"
    ERROR = "ERROR"


@dataclass(frozen=True)
class StateSnapshot:
    """Payload emitted whenever NUVOS changes state."""

    state: AgentState
    detail: str = ""
    tool_name: str = ""
    transcript: str = ""
    response: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def hud_label(self) -> str:
        if self.state == AgentState.IDLE:
            return "NUVOS • Idle"
        if self.state == AgentState.LISTENING:
            return self.detail or "Listening..."
        if self.state == AgentState.THINKING:
            return self.detail or "Thinking..."
        if self.state == AgentState.EXECUTING:
            name = self.tool_name or self.detail or "Action"
            return f"Executing: {name}"
        if self.state == AgentState.SPEAKING:
            return self.detail or "Speaking..."
        if self.state == AgentState.CONFIRMING:
            return self.detail or "Confirm? Say Yes or No"
        return self.detail or "Error"


@dataclass(frozen=True)
class ActivityEvent:
    """Structured timeline event rendered in the NUVOS Command Center UI."""

    kind: str  # "user" | "tool_start" | "tool_done" | "confirm" | "assistant" | "system"
    title: str
    body: str = ""
    status: str = ""  # "running" | "ok" | "error" | "cancelled" | "pending"
    event_id: str = ""


class EventBus:
    """Thread-safe pub/sub bus bridging background workers and UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = StateSnapshot(state=AgentState.IDLE)
        self._state_listeners: list[Callable[[StateSnapshot], None]] = []
        self._audio_listeners: list[Callable[[float], None]] = []
        self._log_listeners: list[Callable[[str], None]] = []
        self._activity_listeners: list[Callable[[ActivityEvent], None]] = []

    @property
    def current_state(self) -> StateSnapshot:
        with self._lock:
            return self._state

    def subscribe_state(self, callback: Callable[[StateSnapshot], None]) -> None:
        with self._lock:
            self._state_listeners.append(callback)
        try:
            callback(self.current_state)
        except Exception:
            pass

    def subscribe_audio_level(self, callback: Callable[[float], None]) -> None:
        with self._lock:
            self._audio_listeners.append(callback)

    def subscribe_log(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            self._log_listeners.append(callback)

    def subscribe_activity(self, callback: Callable[[ActivityEvent], None]) -> None:
        with self._lock:
            self._activity_listeners.append(callback)

    def set_state(
        self,
        state: AgentState,
        detail: str = "",
        tool_name: str = "",
        transcript: str = "",
        response: str = "",
        **extra: Any,
    ) -> None:
        snapshot = StateSnapshot(
            state=state,
            detail=detail,
            tool_name=tool_name,
            transcript=transcript,
            response=response,
            extra=extra,
        )
        with self._lock:
            self._state = snapshot
            listeners = list(self._state_listeners)
        for cb in listeners:
            try:
                cb(snapshot)
            except Exception:
                pass

    def emit_audio_level(self, rms: float) -> None:
        level = max(0.0, min(1.0, float(rms)))
        with self._lock:
            listeners = list(self._audio_listeners)
        for cb in listeners:
            try:
                cb(level)
            except Exception:
                pass

    def emit_log(self, message: str) -> None:
        with self._lock:
            listeners = list(self._log_listeners)
        for cb in listeners:
            try:
                cb(message)
            except Exception:
                pass

    def emit_activity(self, event: ActivityEvent) -> None:
        with self._lock:
            listeners = list(self._activity_listeners)
        for cb in listeners:
            try:
                cb(event)
            except Exception:
                pass
