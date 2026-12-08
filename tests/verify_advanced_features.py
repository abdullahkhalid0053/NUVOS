"""Verification suite for NUVOS advanced capabilities (vision, scheduler, diagnostics, clipboard history, UI telemetry/search/export)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["NUVOS_DISABLE_TOASTS"] = "1"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from config.settings import NuvosSettings
from core.clipboard_history import ClipboardHistoryMonitor
from core.events import ActivityEvent, EventBus
from core.llm_router import LLMRouter
from core.memory import MemoryStore
from core.scheduler import ReminderScheduler
from tools.clipboard_tools import build_clipboard_tools
from tools.diagnostics_tools import (
    check_network_status,
    get_system_health,
    get_top_processes,
)
from tools.scheduler_tools import build_scheduler_tools, parse_reminder_due
from tools.vision_tools import build_vision_tools


async def verify_advanced_async() -> None:
    events = EventBus()

    print("=== 1. Multimodal Screen Vision & Screenshot Capture ===")
    class _MockVisionModels:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def generate_content(self, *, model: str, contents: object, config: object) -> object:
            self.calls.append(model)
            return SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        content=SimpleNamespace(
                            parts=[
                                SimpleNamespace(
                                    text="VS Code is open showing main.py with zero syntax errors.",
                                    function_call=None,
                                )
                            ]
                        )
                    )
                ]
            )

    router = LLMRouter(NuvosSettings(gemini_api_key="test-key", gemini_model="gemini-3.5-flash"))
    mock_vision = _MockVisionModels()
    router._gemini_client = SimpleNamespace(aio=SimpleNamespace(models=mock_vision))  # type: ignore[assignment]

    fake_png = b"\x89PNG\r\n\x1a\nFAKEPNGDATA"
    with tempfile.TemporaryDirectory() as tmpdir:
        vision_tools = {
            t.name: t
            for t in build_vision_tools(
                router,
                screenshots_dir=Path(tmpdir),
                capture_fn=lambda: fake_png,
            )
        }
        shot_res = vision_tools["capture_screenshot"].handler(filename="demo_cap")
        saved_file = Path(tmpdir) / "demo_cap.png"
        assert saved_file.exists() and saved_file.read_bytes() == fake_png, shot_res

        vision_res = await vision_tools["analyze_screen"].handler(
            question="What IDE is open?"
        )
        assert "VS Code" in vision_res and len(mock_vision.calls) == 1
    print("OK: Screen vision & screenshot tools verified.")

    print("\n=== 2. Persistent Reminders, Pomodoro & Background Scheduler ===")
    due_rel = parse_reminder_due(delay_minutes=15)
    assert due_rel > datetime.now().astimezone() + timedelta(minutes=14)
    due_phrase = parse_reminder_due(at_time="in 20 minutes")
    assert due_phrase > datetime.now().astimezone() + timedelta(minutes=19)
    due_clock = parse_reminder_due(at_time="5:45 pm")
    assert due_clock.hour == 17 and due_clock.minute == 45

    with tempfile.TemporaryDirectory() as tmpdir:
        mem = MemoryStore(Path(tmpdir) / "adv_mem.db")
        sched_tools = {t.name: t for t in build_scheduler_tools(mem)}
        r1 = sched_tools["set_reminder"].handler(message="Review PR", delay_minutes=30)
        p1 = sched_tools["start_pomodoro"].handler(focus_minutes=25, label="Deep work")
        listed = sched_tools["list_reminders"].handler()
        assert "Review PR" in r1 and "Pomodoro" in p1 and "Review PR" in listed and "Deep work" in listed

        # Insert an already-due reminder and confirm ReminderScheduler.check_once fires it once
        past_due = datetime.now(timezone.utc) - timedelta(seconds=5)
        due_rec = mem.add_reminder(message="Stand up & stretch", due_at=past_due, kind="pomodoro")
        fired_items: list[dict] = []
        scheduler = ReminderScheduler(
            memory=mem,
            events=events,
            on_fire=fired_items.append,
        )
        fired_now = scheduler.check_once()
        assert len(fired_now) == 1 and int(fired_now[0]["id"]) == due_rec["id"]
        assert len(fired_items) == 1
        assert scheduler.check_once() == []

        cancel_res = sched_tools["cancel_reminder"].handler(reminder_id=1)
        assert "Cancelled reminder #1" in cancel_res
    print("OK: Reminders, Pomodoro timer parsing, and scheduler firing verified.")

    print("\n=== 3. System Health, Top Processes & Network Latency Diagnostics ===")
    health_txt = get_system_health()
    procs_txt = get_top_processes(limit=4)
    net_txt = check_network_status()
    assert "CPU " in health_txt and "RAM " in health_txt and "uptime " in health_txt, health_txt
    assert "Top " in procs_txt and "MB RAM" in procs_txt, procs_txt
    assert "local IP " in net_txt, net_txt
    print(f"OK: {health_txt} | {net_txt}")

    print("\n=== 4. Persistent Clipboard History Monitor & Restore ===")
    with tempfile.TemporaryDirectory() as tmpdir:
        mem = MemoryStore(Path(tmpdir) / "clip_mem.db")
        clip_values = ["First copied command", "First copied command", "git push origin main"]
        restored_buf: list[str] = []

        idx_holder = {"i": 0}

        def _fake_read() -> str:
            val = clip_values[idx_holder["i"]]
            return val

        monitor = ClipboardHistoryMonitor(mem, read_fn=_fake_read)
        assert monitor.poll_once() is not None
        idx_holder["i"] = 1
        assert monitor.poll_once() is None  # duplicate skipped cleanly
        idx_holder["i"] = 2
        assert monitor.poll_once() is not None

        clip_tools = {t.name: t for t in build_clipboard_tools(mem, write_fn=restored_buf.append)}
        hist = clip_tools["get_clipboard_history"].handler(limit=5)
        found = clip_tools["search_clipboard_history"].handler(query="origin main")
        restored = clip_tools["restore_clipboard_item"].handler(item_id=1)
        assert "git push origin main" in hist and "#2" in found
        assert "First copied command" in restored and restored_buf == ["First copied command"]
    print("OK: Clipboard history polling, deduplication, search, and restore verified.")

    print("\n=== 5. Command Center Live CPU/RAM Telemetry, Search, Export & Clear ===")
    from PyQt6.QtWidgets import QApplication
    from ui.command_center import NuvosCommandCenter

    app = QApplication.instance() or QApplication(sys.argv)
    center = NuvosCommandCenter(
        events=events,
        on_mic_click=lambda: None,
        on_stop_click=lambda: None,
        on_submit_text=lambda t: None,
        on_toggle_wake=lambda: False,
        on_switch_llm=lambda p: None,
        on_set_status=lambda a, m: {"activity": a, "busy": False},
        on_resolve_confirm=lambda ok: None,
        on_switch_to_pill=lambda: None,
        get_dashboard_info=lambda: {"mcp_connected": True, "mcp_tool_count": 21, "provider": "gemini", "model": "gemini-3.5-flash"},
    )
    center.show()
    app.processEvents()
    assert "CPU " in center.sys_chip.text() and "RAM " in center.sys_chip.text(), center.sys_chip.text()

    events.emit_activity(ActivityEvent(kind="user", title="You", body="Check CPU health", status="ok"))
    events.emit_activity(ActivityEvent(kind="assistant", title="NUVOS", body="CPU is healthy at 20%.", status="ok"))
    events.emit_activity(ActivityEvent(kind="user", title="You", body="Play lofi music", status="ok"))
    app.processEvents()

    assert center.filter_feed("lofi") == 1
    assert center.filter_feed("") == 3

    with tempfile.TemporaryDirectory() as tmpdir:
        md_path = center.export_transcript_markdown(output_dir=Path(tmpdir))
        md_text = md_path.read_text(encoding="utf-8")
        assert "# NUVOS Session Transcript" in md_text and "Check CPU health" in md_text

    center.clear_feed()
    app.processEvents()
    assert len(center._feed_entries) == 0 and center.hero_frame.isVisible() is True

    center.allow_close()
    center.close()
    print("OK: UI live CPU/RAM chip, Ctrl+F feed filter, Markdown export, and clear feed verified.")
    print("\nALL 5 ADVANCED FEATURE CHECKS PASSED.")


if __name__ == "__main__":
    asyncio.run(verify_advanced_async())
