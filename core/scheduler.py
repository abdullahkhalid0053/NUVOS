"""Background scheduler daemon for NUVOS reminders, timers, and Pomodoro sessions."""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from typing import Any, Callable

from core.events import ActivityEvent, EventBus
from core.memory import MemoryStore

logger = logging.getLogger("nuvos.scheduler")


def _play_alert_chime() -> None:
    """Play a gentle two-note chime without blocking."""
    try:
        import numpy as np
        import sounddevice as sd

        sr = 16000
        t = np.linspace(0.0, 0.14, int(sr * 0.14), endpoint=False, dtype=np.float32)
        env = np.sin(np.pi * t / 0.14)
        tone_a = 0.18 * env * np.sin(2.0 * np.pi * 784.0 * t)
        tone_b = 0.20 * env * np.sin(2.0 * np.pi * 1046.5 * t)
        chime = np.concatenate([tone_a, tone_b]).astype(np.float32)
        sd.play(chime, samplerate=sr, blocking=False)
    except Exception:
        pass


def _show_desktop_toast(title: str, body: str) -> None:
    """Show a non-blocking Windows toast notification unless suppressed for tests."""
    if os.getenv("NUVOS_DISABLE_TOASTS") == "1":
        return
    t_safe = title.replace("'", "''")
    b_safe = body.replace("'", "''")
    ps = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template='ToastText02'><text id='1'>{t_safe}</text><text id='2'>{b_safe}</text></binding></visual></toast>")
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('NUVOS').Show($toast)
"""
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


class ReminderScheduler:
    """Polls SQLite reminders in the background and fires UI, toast, and voice alerts."""

    def __init__(
        self,
        memory: MemoryStore,
        events: EventBus,
        tts: Any = None,
        is_busy_fn: Callable[[], bool] | None = None,
        poll_interval: float = 2.0,
        on_fire: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.memory = memory
        self.events = events
        self.tts = tts
        self.is_busy_fn = is_busy_fn
        self.poll_interval = max(0.5, float(poll_interval))
        self.on_fire = on_fire
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="nuvos-scheduler",
            daemon=True,
        )
        self._thread.start()
        logger.info("ReminderScheduler started (poll=%.1fs).", self.poll_interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception as exc:
                logger.debug("ReminderScheduler poll error: %s", exc)
            self._stop_event.wait(self.poll_interval)

    def check_once(self) -> list[dict[str, Any]]:
        """Check for any due reminders right now, mark them fired, and dispatch alerts."""
        due_items = self.memory.get_due_reminders()
        for item in due_items:
            rem_id = int(item["id"])
            self.memory.mark_reminder_fired(rem_id)
            kind = str(item.get("kind") or "reminder").lower()
            title = "Pomodoro Complete" if kind == "pomodoro" else "Reminder Due"
            body = str(item.get("message") or "Reminder")

            self.events.emit_activity(
                ActivityEvent(kind="system", title=title, body=body, status="ok")
            )
            _show_desktop_toast(f"NUVOS {title}", body)
            if os.getenv("NUVOS_DISABLE_TOASTS") != "1":
                _play_alert_chime()
                if self.tts is not None and (self.is_busy_fn is None or not self.is_busy_fn()):
                    spoken = (
                        f"Pomodoro finished: {body}"
                        if kind == "pomodoro"
                        else f"Reminder: {body}"
                    )
                    try:
                        threading.Thread(
                            target=self.tts.speak_blocking,
                            args=(spoken,),
                            name=f"nuvos-rem-tts-{rem_id}",
                            daemon=True,
                        ).start()
                    except Exception:
                        pass

            if self.on_fire is not None:
                try:
                    self.on_fire(item)
                except Exception as exc:
                    logger.debug("Reminder on_fire callback error: %s", exc)
        return due_items
