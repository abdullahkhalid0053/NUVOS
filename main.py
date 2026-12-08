"""Entrypoint for NUVOS voice-controlled Windows desktop agent."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import logging
import os
import socket
import sys
import threading
import time

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from config.settings import get_settings
from core.events import EventBus
from core.logging_setup import setup_logging
from core.orchestrator import NuvosOrchestrator
from core.wake_word import HotkeyManager
from ui.command_center import NuvosCommandCenter
from ui.hud import NuvosHUD


def run_text_cli(orchestrator: NuvosOrchestrator) -> int:
    """Interactive text CLI mode for testing without voice or GUI."""
    print("NUVOS Text CLI ready. Type a command (or 'exit' to quit).")
    while True:
        try:
            line = input("\nYou > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.lower() in {"exit", "quit", "q"}:
            break
        reply = orchestrator.process_text_sync(line, speak_reply=False)
        print(f"NUVOS > {reply}")
    return 0


_IPC_HOST = "127.0.0.1"
_IPC_PORT = 47831
_INSTANCE_MUTEX_HANDLE: object = None


def _try_acquire_instance_mutex() -> bool:
    """Acquire a per-user Windows named mutex to prevent concurrent startup races."""
    global _INSTANCE_MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Local\\NUVOS_SingleInstance_Mutex")
        err = ctypes.get_last_error()
        if not handle:
            return True
        if err == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _INSTANCE_MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


class _IpcSignalBridge(QObject):
    """Marshals single-instance IPC wake commands safely onto the Qt GUI thread."""

    show_requested = pyqtSignal()
    wake_show_requested = pyqtSignal()
    quit_requested = pyqtSignal()


def _signal_existing_instance(command: str) -> bool:
    """Return True if another NUVOS GUI instance is running and received *command*."""
    try:
        with socket.create_connection((_IPC_HOST, _IPC_PORT), timeout=0.4) as conn:
            conn.sendall(f"{command.strip().upper()}\n".encode("utf-8"))
        return True
    except OSError:
        return False


def _is_instance_running() -> bool:
    try:
        with socket.create_connection((_IPC_HOST, _IPC_PORT), timeout=0.2):
            return True
    except OSError:
        return False


def _terminate_stale_nuvos_processes(logger: logging.Logger) -> None:
    """Terminate legacy/stale NUVOS processes when IPC QUIT does not close them."""
    try:
        import psutil
    except ImportError:
        return

    my_pid = os.getpid()
    parent_pid = os.getppid()
    targets: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or 0)
            if pid <= 0 or pid in (my_pid, parent_pid):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "nuvos" in cmd and ("main.py" in cmd or "windows_mcp" in cmd or "windows-mcp" in cmd or "cloudflared" in cmd):
                targets.append(proc)
                for child in proc.children(recursive=True):
                    if child.pid not in (my_pid, parent_pid):
                        targets.append(child)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not targets:
        return
    logger.warning("Terminating %d stale NUVOS process(es)...", len(targets))
    for proc in targets:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    _gone, alive = psutil.wait_procs(targets, timeout=2.0)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def _start_ipc_server(bridge: _IpcSignalBridge) -> socket.socket | None:
    """Bind localhost IPC socket to enforce single instance and handle SHOW commands."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if exclusive is not None:
        try:
            srv.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        except OSError:
            pass
    try:
        srv.bind((_IPC_HOST, _IPC_PORT))
        srv.listen(4)
    except OSError:
        try:
            srv.close()
        except OSError:
            pass
        return None

    def _accept_loop() -> None:
        while True:
            try:
                conn, _addr = srv.accept()
            except OSError:
                break
            try:
                data = conn.recv(64).decode("utf-8", errors="ignore").strip().upper()
                if data == "SHOW":
                    bridge.show_requested.emit()
                elif data == "QUIT":
                    bridge.quit_requested.emit()
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    threading.Thread(target=_accept_loop, name="nuvos-ipc", daemon=True).start()
    return srv


def run_gui(
    orchestrator: NuvosOrchestrator,
    events: EventBus,
    connect_mcp: bool = True,
    pill_only: bool = False,
    background: bool = False,
) -> int:
    """Launch the NUVOS Command Center desktop app, Mini Pill HUD, and global hotkeys."""
    settings = orchestrator.settings
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    ico_path = settings.root_dir / "assets" / "nuvos.ico"
    if ico_path.exists():
        app.setWindowIcon(QIcon(str(ico_path)))

    hotkeys = HotkeyManager(
        on_toggle_listen=orchestrator.toggle_listening,
        on_interrupt=orchestrator.stop_all,
    )

    center_holder: dict[str, NuvosCommandCenter] = {}
    hud_holder: dict[str, NuvosHUD] = {}
    ipc_holder: dict[str, socket.socket | None] = {"sock": None}

    def _close_ipc() -> None:
        sock = ipc_holder.get("sock")
        ipc_holder["sock"] = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _quit() -> None:
        if "center" in center_holder:
            center_holder["center"].allow_close()
        _close_ipc()
        hotkeys.stop()
        orchestrator.shutdown()
        app.quit()

    def _show_center(fullscreen: bool = False) -> None:
        if "hud" in hud_holder:
            hud_holder["hud"].hide()
        if "center" in center_holder:
            win = center_holder["center"]
            win.setWindowState(
                (win.windowState() & ~Qt.WindowState.WindowMinimized)
                | Qt.WindowState.WindowActive
            )
            if fullscreen or win.isFullScreen():
                win.enter_fullscreen()
            else:
                win.showNormal()
            try:
                hwnd = int(win.winId())
                flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
                ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
                ctypes.windll.user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
            except Exception:
                pass
            win.raise_()
            win.activateWindow()

    def _switch_to_pill() -> None:
        if "center" in center_holder:
            center_holder["center"].hide()
        if "hud" in hud_holder:
            pill = hud_holder["hud"]
            pill._auto_shown = False
            pill._auto_hide_timer.stop()
            pill.show()
            pill.raise_()

    ipc_bridge = _IpcSignalBridge()
    ipc_bridge.show_requested.connect(_show_center)
    ipc_bridge.wake_show_requested.connect(lambda: _show_center(fullscreen=True))
    ipc_bridge.quit_requested.connect(_quit)
    ipc_holder["sock"] = _start_ipc_server(ipc_bridge)
    orchestrator.set_on_wake_popup(ipc_bridge.wake_show_requested.emit)

    hud = NuvosHUD(
        events=events,
        on_mic_click=orchestrator.toggle_listening,
        on_stop_click=orchestrator.stop_all,
        on_toggle_wake=orchestrator.toggle_wake_word,
        on_switch_llm=orchestrator.set_llm_provider,  # type: ignore[arg-type]
        on_submit_text=lambda text: orchestrator.handle_user_text(text, speak_reply=True),
        on_quit=_quit,
        on_open_center=_show_center,
        is_center_visible=lambda: bool("center" in center_holder and center_holder["center"].isVisible()),
        initial_provider=settings.llm_provider,
        wake_enabled=settings.wake_word_enabled,
    )
    hud_holder["hud"] = hud

    center = NuvosCommandCenter(
        events=events,
        on_mic_click=orchestrator.toggle_listening,
        on_stop_click=orchestrator.stop_all,
        on_submit_text=lambda text: orchestrator.handle_user_text(text, speak_reply=True),
        on_toggle_wake=orchestrator.toggle_wake_word,
        on_switch_llm=orchestrator.set_llm_provider,  # type: ignore[arg-type]
        on_set_status=orchestrator.set_live_status,
        on_resolve_confirm=orchestrator.resolve_confirmation,
        on_switch_to_pill=_switch_to_pill,
        get_dashboard_info=orchestrator.get_dashboard_info,
        on_hide_to_tray=hud.notify_background_listening,
        on_update_gemini_config=orchestrator.update_gemini_config,
        owner_name=settings.owner_name,
        initial_provider=settings.llm_provider,
        wake_enabled=settings.wake_word_enabled,
    )
    center_holder["center"] = center

    app.aboutToQuit.connect(_close_ipc)
    app.aboutToQuit.connect(hotkeys.stop)
    app.aboutToQuit.connect(orchestrator.shutdown)
    hotkeys.start()

    if background:
        # Silent system-tray mode: wake word 'NUVOS' and hotkeys stay active.
        pass
    elif pill_only:
        hud.show()
    else:
        center.show()
        center.raise_()

    # Start orchestrator without blocking UI startup (Windows-MCP connects in background)
    orchestrator.start(
        connect_mcp=connect_mcp,
        preload_stt=True,
        wait_for_mcp=False,
    )

    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NUVOS Voice-Controlled Windows Agent")
    parser.add_argument(
        "--text-cli",
        action="store_true",
        help="Run in interactive text CLI mode without the GUI.",
    )
    parser.add_argument(
        "--pill-only",
        action="store_true",
        help="Start minimized to the floating Mini Pill HUD.",
    )
    parser.add_argument(
        "--background",
        action="store_true",
        help="Start silently in the Windows system tray with 'NUVOS' wake listening active.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Gracefully close any running NUVOS instance and launch a fresh one.",
    )
    parser.add_argument(
        "--no-mcp",
        action="store_true",
        help="Start without connecting to Windows-MCP (for offline tool testing).",
    )
    args = parser.parse_args(argv)

    # Under pythonw.exe on Windows, sys.stdout/sys.stderr are None.
    # Redirect them to os.devnull so libraries checking .isatty() never crash.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    settings = get_settings()
    logger = setup_logging(settings.logs_dir, settings.log_level)

    if not args.text_cli:
        if args.restart:
            if _signal_existing_instance("QUIT"):
                logger.info("Sent QUIT to existing NUVOS instance; waiting to restart...")
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and _is_instance_running():
                    time.sleep(0.1)
            if _is_instance_running():
                _terminate_stale_nuvos_processes(logger)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and _is_instance_running():
                    time.sleep(0.1)
            for _ in range(30):
                if _try_acquire_instance_mutex():
                    break
                time.sleep(0.1)
        elif not _try_acquire_instance_mutex():
            cmd_sig = "PING" if args.background else "SHOW"
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                if _signal_existing_instance(cmd_sig):
                    logger.info("NUVOS is already starting/running; signalled existing instance.")
                    return 0
                time.sleep(0.15)
            logger.info("Another NUVOS instance already holds startup mutex; exiting.")
            return 0
        elif _signal_existing_instance("PING" if args.background else "SHOW"):
            logger.info("NUVOS is already running; signalled existing instance.")
            return 0

    logger.info(
        "Starting NUVOS (provider=%s, transport=%s, background=%s)",
        settings.llm_provider,
        settings.windows_mcp_transport,
        args.background,
    )

    events = EventBus()
    orchestrator = NuvosOrchestrator(settings=settings, events=events)
    atexit.register(orchestrator.shutdown)

    if args.text_cli:
        orchestrator.start(connect_mcp=not args.no_mcp, preload_stt=False, wait_for_mcp=True)
        return run_text_cli(orchestrator)
    return run_gui(
        orchestrator,
        events,
        connect_mcp=not args.no_mcp,
        pill_only=args.pill_only,
        background=args.background,
    )


if __name__ == "__main__":
    raise SystemExit(main())
