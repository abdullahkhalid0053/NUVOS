"""Floating dark translucent PyQt6 HUD overlay and system tray for NUVOS."""

from __future__ import annotations

import math
from typing import Callable

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QWidget,
)

from core.events import AgentState, EventBus, StateSnapshot

_STATE_COLORS: dict[AgentState, str] = {
    AgentState.IDLE: "#64748B",
    AgentState.LISTENING: "#22D3EE",
    AgentState.THINKING: "#A78BFA",
    AgentState.EXECUTING: "#F59E0B",
    AgentState.SPEAKING: "#34D399",
    AgentState.CONFIRMING: "#FB7185",
    AgentState.ERROR: "#EF4444",
}


class WaveformWidget(QWidget):
    """Animated 7-bar audio waveform / pulse indicator."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(46, 22)
        self._level = 0.0
        self._phase = 0.0
        self._state = AgentState.IDLE
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(45)

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def set_state(self, state: AgentState) -> None:
        self._state = state
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.35) % (math.pi * 2)
        # Smooth decay
        self._level *= 0.86
        self.update()

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        color_hex = _STATE_COLORS.get(self._state, "#64748B")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color_hex))

        bars = 7
        bar_w = 3.2
        gap = 3.0
        total_w = bars * bar_w + (bars - 1) * gap
        start_x = (self.width() - total_w) / 2.0
        mid_y = self.height() / 2.0

        for idx in range(bars):
            if self._state == AgentState.IDLE:
                amp = 0.16
            elif self._state in (AgentState.THINKING, AgentState.EXECUTING):
                amp = 0.35 + 0.35 * (0.5 + 0.5 * math.sin(self._phase + idx * 0.8))
            else:
                wave = 0.5 + 0.5 * math.sin(self._phase * 1.4 + idx * 0.9)
                amp = max(0.18, min(1.0, 0.22 + self._level * 0.85 * wave))

            h = max(3.5, amp * (self.height() - 4))
            x = start_x + idx * (bar_w + gap)
            y = mid_y - h / 2.0
            painter.drawRoundedRect(QRectF(x, y, bar_w, h), 1.6, 1.6)


def _create_tray_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#0F172A"))
    painter.setPen(QPen(QColor("#22D3EE"), 4))
    painter.drawEllipse(4, 4, 56, 56)
    painter.setPen(QColor("#F8FAFC"))
    painter.setFont(QFont("Segoe UI", 26, QFont.Weight.Bold))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "N")
    painter.end()
    return QIcon(pixmap)


class NuvosHUD(QWidget):
    """Sleek bottom-center floating pill overlay + Windows system tray menu."""

    state_signal = pyqtSignal(object)
    audio_signal = pyqtSignal(float)

    def __init__(
        self,
        events: EventBus,
        on_mic_click: Callable[[], None],
        on_stop_click: Callable[[], None],
        on_toggle_wake: Callable[[], bool],
        on_switch_llm: Callable[[str], None],
        on_submit_text: Callable[[str], None],
        on_quit: Callable[[], None],
        on_open_center: Callable[[], None] | None = None,
        is_center_visible: Callable[[], bool] | None = None,
        initial_provider: str = "gemini",
        wake_enabled: bool = True,
    ) -> None:
        super().__init__()
        self.events = events
        self._on_mic_click = on_mic_click
        self._on_stop_click = on_stop_click
        self._on_toggle_wake = on_toggle_wake
        self._on_switch_llm = on_switch_llm
        self._on_submit_text = on_submit_text
        self._on_quit = on_quit
        self._on_open_center = on_open_center
        self._is_center_visible = is_center_visible

        self._drag_offset: QPoint | None = None
        self._current_snapshot = StateSnapshot(state=AgentState.IDLE)
        self._auto_shown = False
        self._notified_tray_bg = False
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self._auto_hide_pill)

        self.setWindowTitle("NUVOS HUD")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedHeight(48)
        self.setMinimumWidth(380)
        self.setMaximumWidth(560)

        self._build_ui()
        self._build_tray(initial_provider, wake_enabled)
        self._position_floating()

        self.state_signal.connect(self._apply_state)
        self.audio_signal.connect(self._apply_audio_level)
        self.events.subscribe_state(self._emit_state_threadsafe)
        self.events.subscribe_audio_level(self._emit_audio_threadsafe)

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 10, 6)
        layout.setSpacing(10)

        self.brand_badge = QLabel("NUVOS")
        self.brand_badge.setStyleSheet(
            """
            QLabel {
                color: #38BDF8;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
                letter-spacing: 1px;
                background-color: rgba(56, 189, 248, 28);
                border: 1px solid rgba(56, 189, 248, 70);
                border-radius: 10px;
                padding: 3px 8px;
            }
            """
        )

        self.waveform = WaveformWidget(self)

        self.status_label = QLabel("NUVOS • Idle")
        self.status_label.setStyleSheet(
            """
            QLabel {
                color: #F1F5F9;
                font-family: 'Segoe UI';
                font-size: 12px;
                font-weight: 500;
            }
            """
        )
        self.status_label.setMinimumWidth(145)

        self.mic_btn = QPushButton("Mic")
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setToolTip("Toggle Listening (Ctrl+Space)")
        self.mic_btn.clicked.connect(self._on_mic_click)
        self.mic_btn.setStyleSheet(
            """
            QPushButton {
                background-color: rgba(34, 211, 238, 32);
                color: #E0F2FE;
                border: 1px solid rgba(34, 211, 238, 90);
                border-radius: 11px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(34, 211, 238, 60);
            }
            """
        )

        self.stop_btn = QPushButton("STOP")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setToolTip("Interrupt speech or action (Esc)")
        self.stop_btn.clicked.connect(self._on_stop_click)
        self.stop_btn.setStyleSheet(
            """
            QPushButton {
                background-color: rgba(239, 68, 68, 195);
                color: #FFFFFF;
                border: 1px solid rgba(254, 202, 202, 120);
                border-radius: 11px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover {
                background-color: rgba(220, 38, 38, 240);
            }
            """
        )

        layout.addWidget(self.brand_badge)
        layout.addWidget(self.waveform)
        layout.addWidget(self.status_label, 1)
        if self._on_open_center is not None:
            self.open_btn = QPushButton("Open")
            self.open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.open_btn.setToolTip("Open NUVOS Command Center")
            self.open_btn.clicked.connect(self._on_open_center)
            self.open_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: rgba(129, 140, 248, 40);
                    color: #E0E7FF;
                    border: 1px solid rgba(129, 140, 248, 110);
                    border-radius: 11px;
                    padding: 4px 10px;
                    font-family: 'Segoe UI';
                    font-size: 11px;
                    font-weight: 600;
                }
                QPushButton:hover { background-color: rgba(129, 140, 248, 75); }
                """
            )
            layout.addWidget(self.open_btn)
        layout.addWidget(self.mic_btn)
        layout.addWidget(self.stop_btn)

    def _build_tray(self, initial_provider: str, wake_enabled: bool) -> None:
        self.tray = QSystemTrayIcon(_create_tray_icon(), self)
        self.tray.setToolTip("NUVOS Voice Desktop Agent")

        menu = QMenu()
        if self._on_open_center is not None:
            act_open = QAction("Open Command Center", self)
            act_open.triggered.connect(self._on_open_center)
            menu.addAction(act_open)
            self.tray.activated.connect(self._on_tray_activated)

        act_listen = QAction("Toggle Listening (Ctrl+Space)", self)
        act_listen.triggered.connect(self._on_mic_click)
        menu.addAction(act_listen)

        act_type = QAction("Type Command...", self)
        act_type.triggered.connect(self._open_text_prompt)
        menu.addAction(act_type)

        self.act_wake = QAction(
            f"Wake Word ('NUVOS'): {'ON' if wake_enabled else 'OFF'}", self
        )
        self.act_wake.triggered.connect(self._handle_toggle_wake)
        menu.addAction(self.act_wake)

        menu.addSeparator()
        llm_menu = menu.addMenu("LLM Provider")
        self.act_gemini = QAction("Gemini (Primary)", self, checkable=True)
        self.act_ollama = QAction("Ollama (Local / Free)", self, checkable=True)
        self.act_gemini.setChecked(initial_provider == "gemini")
        self.act_ollama.setChecked(initial_provider == "ollama")
        self.act_gemini.triggered.connect(lambda: self._select_llm("gemini"))
        self.act_ollama.triggered.connect(lambda: self._select_llm("ollama"))
        llm_menu.addAction(self.act_gemini)
        llm_menu.addAction(self.act_ollama)

        menu.addSeparator()
        act_toggle_hud = QAction("Show / Hide HUD", self)
        act_toggle_hud.triggered.connect(self._toggle_visibility)
        menu.addAction(act_toggle_hud)

        act_quit = QAction("Quit NUVOS", self)
        act_quit.triggered.connect(self._on_quit)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _handle_toggle_wake(self) -> None:
        enabled = self._on_toggle_wake()
        self.act_wake.setText(f"Wake Word ('NUVOS'): {'ON' if enabled else 'OFF'}")

    def _select_llm(self, provider: str) -> None:
        self._on_switch_llm(provider)
        self.act_gemini.setChecked(provider == "gemini")
        self.act_ollama.setChecked(provider == "ollama")

    def _open_text_prompt(self) -> None:
        text, ok = QInputDialog.getText(self, "NUVOS Command", "Enter command:")
        if ok and text.strip():
            self._on_submit_text(text.strip())

    def _toggle_visibility(self) -> None:
        self._auto_shown = False
        self._auto_hide_timer.stop()
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()

    def _auto_hide_pill(self) -> None:
        if self._auto_shown and self._current_snapshot.state == AgentState.IDLE:
            self._auto_shown = False
            self.hide()

    def notify_background_listening(self) -> None:
        """Notify the user once when hiding to system tray that 'NUVOS' wake stays active."""
        if self._notified_tray_bg:
            return
        self._notified_tray_bg = True
        if QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible():
            self.tray.showMessage(
                "NUVOS is listening in background",
                "Say 'NUVOS' anytime (even with the window closed) or press Ctrl+Space.",
                QSystemTrayIcon.MessageIcon.Information,
                3500,
            )

    def _on_tray_activated(self, reason: object) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick and self._on_open_center is not None:
            self._on_open_center()

    def _position_floating(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.adjustSize()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + geo.height() - self.height() - 16
        self.move(x, y)

    def _emit_state_threadsafe(self, snapshot: StateSnapshot) -> None:
        self.state_signal.emit(snapshot)

    def _emit_audio_threadsafe(self, level: float) -> None:
        self.audio_signal.emit(level)

    def _apply_audio_level(self, level: float) -> None:
        self.waveform.set_level(level)

    def _apply_state(self, snapshot: StateSnapshot) -> None:
        self._current_snapshot = snapshot
        label = snapshot.hud_label()
        if len(label) > 36:
            label = label[:33] + "..."
        self.status_label.setText(label)
        self.waveform.set_state(snapshot.state)
        self.adjustSize()

        center_visible = bool(self._is_center_visible and self._is_center_visible())
        if snapshot.state != AgentState.IDLE:
            self._auto_hide_timer.stop()
            if not center_visible and not self.isVisible():
                self._auto_shown = True
                self.show()
                self.raise_()
        elif self._auto_shown:
            self._auto_hide_timer.start(2800)

        self.update()

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 22.0, 22.0)

        painter.fillPath(path, QColor(15, 23, 42, 225))
        accent = QColor(_STATE_COLORS.get(self._current_snapshot.state, "#475569"))
        accent.setAlpha(155)
        painter.setPen(QPen(accent, 1.4))
        painter.drawPath(path)

    def mousePressEvent(self, event: object) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: object) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: object) -> None:
        self._drag_offset = None
