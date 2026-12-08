"""Background Windows clipboard history monitor backed by SQLite."""

from __future__ import annotations

import logging
import threading
from typing import Callable

import pyperclip

from core.memory import MemoryStore

logger = logging.getLogger("nuvos.clipboard_history")


def _default_read_clipboard() -> str:
    try:
        return str(pyperclip.paste() or "")
    except Exception:
        return ""


class ClipboardHistoryMonitor:
    """Polls system clipboard safely in the background and saves unique text snippets."""

    def __init__(
        self,
        memory: MemoryStore,
        poll_interval: float = 1.2,
        read_fn: Callable[[], str] | None = None,
    ) -> None:
        self.memory = memory
        self.poll_interval = max(0.4, float(poll_interval))
        self._read_fn = read_fn or _default_read_clipboard
        self._last_seen: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="nuvos-clipboard-monitor",
            daemon=True,
        )
        self._thread.start()
        logger.info("ClipboardHistoryMonitor started (poll=%.1fs).", self.poll_interval)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                logger.debug("Clipboard monitor poll error: %s", exc)
            self._stop_event.wait(self.poll_interval)

    def poll_once(self) -> int | None:
        """Read current clipboard once and record it if changed."""
        text = str(self._read_fn() or "")
        if not text.strip() or text == self._last_seen:
            return None
        self._last_seen = text
        return self.memory.add_clipboard_entry(text)
