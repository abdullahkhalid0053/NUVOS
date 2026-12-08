"""Futuristic dark glassmorphic AI Agent Command Center UI for NUVOS."""

from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path
from typing import Any, Callable
import webbrowser

import psutil
from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.events import ActivityEvent, AgentState, EventBus, StateSnapshot
from ui.hud import WaveformWidget

_STATE_PALETTE: dict[AgentState, tuple[str, str]] = {
    AgentState.IDLE: ("#38BDF8", "#818CF8"),
    AgentState.LISTENING: ("#22D3EE", "#06B6D4"),
    AgentState.THINKING: ("#A78BFA", "#6366F1"),
    AgentState.EXECUTING: ("#F59E0B", "#FB923C"),
    AgentState.SPEAKING: ("#34D399", "#10B981"),
    AgentState.CONFIRMING: ("#FB7185", "#F43F5E"),
    AgentState.ERROR: ("#EF4444", "#DC2626"),
}

_SCROLLBAR_QSS = """
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: rgba(15, 23, 42, 80);
    width: 7px;
    margin: 4px 2px 4px 2px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: rgba(100, 116, 139, 130);
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(56, 189, 248, 180);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
"""


class NeuralOrbWidget(QWidget):
    """Animated audio-reactive neural energy orb rendered with QPainter at 30 FPS."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self._state = AgentState.IDLE
        self._level = 0.0
        self._smooth_level = 0.0
        self._angle_a = 0.0
        self._angle_b = 0.0
        self._pulse = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def set_state(self, state: AgentState) -> None:
        self._state = state
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def _tick(self) -> None:
        speed = 1.0
        if self._state == AgentState.LISTENING:
            speed = 2.1
        elif self._state in (AgentState.THINKING, AgentState.EXECUTING):
            speed = 2.6
        elif self._state == AgentState.SPEAKING:
            speed = 1.8

        self._angle_a = (self._angle_a + 1.8 * speed) % 360.0
        self._angle_b = (self._angle_b - 1.3 * speed) % 360.0
        self._pulse = (self._pulse + 0.09 * speed) % (math.pi * 2)
        self._smooth_level = self._smooth_level * 0.72 + self._level * 0.28
        self._level *= 0.88
        self.update()

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        c1_hex, c2_hex = _STATE_PALETTE.get(self._state, ("#38BDF8", "#818CF8"))
        c1 = QColor(c1_hex)
        c2 = QColor(c2_hex)

        breathe = 0.5 + 0.5 * math.sin(self._pulse)
        audio_boost = self._smooth_level * 14.0

        # 1. Soft radial ambient glow halo
        halo_r = 64.0 + breathe * 4.0 + audio_boost * 0.5
        halo = QRadialGradient(cx, cy, halo_r)
        g_inner = QColor(c1)
        g_inner.setAlpha(75 + int(self._smooth_level * 70))
        g_mid = QColor(c2)
        g_mid.setAlpha(28)
        g_out = QColor(c2)
        g_out.setAlpha(0)
        halo.setColorAt(0.0, g_inner)
        halo.setColorAt(0.55, g_mid)
        halo.setColorAt(1.0, g_out)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(halo))
        painter.drawEllipse(QRectF(cx - halo_r, cy - halo_r, halo_r * 2, halo_r * 2))

        # 2. Audio-reactive outer pulse ring
        pulse_r = 49.0 + breathe * 2.5 + audio_boost * 0.65
        pulse_pen_col = QColor(c1)
        pulse_pen_col.setAlpha(55 + int(self._smooth_level * 140))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(pulse_pen_col, 1.5))
        painter.drawEllipse(QRectF(cx - pulse_r, cy - pulse_r, pulse_r * 2, pulse_r * 2))

        # 3. Counter-rotating segmented orbital arcs
        arc_r1 = 44.0
        pen1 = QPen(c1, 2.2)
        pen1.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen1)
        rect1 = QRectF(cx - arc_r1, cy - arc_r1, arc_r1 * 2, arc_r1 * 2)
        painter.drawArc(rect1, int(self._angle_a * 16), 95 * 16)
        painter.drawArc(rect1, int((self._angle_a + 180) * 16), 95 * 16)

        arc_r2 = 38.5
        c2_ring = QColor(c2)
        c2_ring.setAlpha(205)
        pen2 = QPen(c2_ring, 1.8)
        pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen2)
        rect2 = QRectF(cx - arc_r2, cy - arc_r2, arc_r2 * 2, arc_r2 * 2)
        painter.drawArc(rect2, int(self._angle_b * 16), 110 * 16)
        painter.drawArc(rect2, int((self._angle_b + 180) * 16), 75 * 16)

        # 4. Luminous inner sphere with specular highlight
        core_r = 30.0 + breathe * 1.4 + audio_boost * 0.25
        sphere = QRadialGradient(cx - core_r * 0.3, cy - core_r * 0.3, core_r * 1.35)
        hi = QColor("#E0F2FE")
        hi.setAlpha(210)
        mid = QColor(c1)
        mid.setAlpha(220)
        deep = QColor("#0B132B")
        deep.setAlpha(245)
        sphere.setColorAt(0.0, hi)
        sphere.setColorAt(0.35, mid)
        sphere.setColorAt(1.0, deep)

        painter.setBrush(QBrush(sphere))
        border_col = QColor(c1)
        border_col.setAlpha(200)
        painter.setPen(QPen(border_col, 1.3))
        painter.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

        # 5. Crisp centered N monogram
        painter.setPen(QColor("#F8FAFC"))
        painter.setFont(QFont("Segoe UI", 17, QFont.Weight.Bold))
        painter.drawText(
            QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2),
            Qt.AlignmentFlag.AlignCenter,
            "N",
        )


class ToolCardWidget(QFrame):
    """Inline live execution card displaying tool calls and their output status."""

    def __init__(
        self,
        tool_name: str,
        args_preview: str,
        status: str = "running",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("toolCard")
        self._build_ui(tool_name, args_preview, status)

    def _build_ui(self, tool_name: str, args_preview: str, status: str) -> None:
        self.setStyleSheet(
            """
            QFrame#toolCard {
                background-color: rgba(15, 23, 42, 220);
                border: 1px solid rgba(56, 189, 248, 65);
                border-radius: 12px;
            }
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 9, 12, 9)
        root.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)

        icon = QLabel("⚡")
        icon.setStyleSheet("color: #F59E0B; font-size: 13px; background: transparent;")

        self.name_label = QLabel(tool_name)
        self.name_label.setStyleSheet(
            "color: #E2E8F0; font-family: 'Segoe UI'; font-size: 12px; font-weight: 700; background: transparent;"
        )

        self.status_pill = QLabel()
        self.status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)

        top.addWidget(icon)
        top.addWidget(self.name_label, 1)
        top.addWidget(self.status_pill)

        self.detail_label = QLabel(args_preview or "{}")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detail_label.setStyleSheet(
            "color: #94A3B8; font-family: 'Consolas', 'Segoe UI'; font-size: 11px; background: transparent;"
        )

        root.addLayout(top)
        root.addWidget(self.detail_label)
        self.update_status(status, args_preview)

    def update_status(self, status: str, detail: str = "") -> None:
        st = (status or "running").lower()
        if st == "ok":
            pill_text = "Done"
            fg, bg, bd = "#34D399", "rgba(16, 185, 129, 32)", "rgba(52, 211, 153, 95)"
            card_bd = "rgba(52, 211, 153, 85)"
        elif st in ("error", "cancelled"):
            pill_text = "Cancelled" if st == "cancelled" else "Failed"
            fg, bg, bd = "#FB7185", "rgba(239, 68, 68, 35)", "rgba(248, 113, 113, 100)"
            card_bd = "rgba(248, 113, 113, 85)"
        else:
            pill_text = "Running..."
            fg, bg, bd = "#FBBF24", "rgba(245, 158, 11, 32)", "rgba(251, 191, 36, 95)"
            card_bd = "rgba(245, 158, 11, 95)"

        self.setStyleSheet(
            f"""
            QFrame#toolCard {{
                background-color: rgba(15, 23, 42, 225);
                border: 1px solid {card_bd};
                border-radius: 12px;
            }}
            """
        )
        self.status_pill.setText(pill_text)
        self.status_pill.setStyleSheet(
            f"""
            QLabel {{
                color: {fg};
                background-color: {bg};
                border: 1px solid {bd};
                border-radius: 9px;
                padding: 2px 8px;
                font-family: 'Segoe UI';
                font-size: 10px;
                font-weight: 700;
            }}
            """
        )
        if detail:
            self.detail_label.setText(detail)


class NuvosCommandCenter(QWidget):
    """Modern dark glassmorphic AI desktop agent window for NUVOS."""

    state_signal = pyqtSignal(object)
    audio_signal = pyqtSignal(float)
    activity_signal = pyqtSignal(object)

    def __init__(
        self,
        events: EventBus,
        on_mic_click: Callable[[], None],
        on_stop_click: Callable[[], None],
        on_submit_text: Callable[[str], None],
        on_toggle_wake: Callable[[], bool],
        on_switch_llm: Callable[[str], None],
        on_set_status: Callable[[str, int | None], dict[str, Any]],
        on_resolve_confirm: Callable[[bool], None],
        on_switch_to_pill: Callable[[], None],
        get_dashboard_info: Callable[[], dict[str, Any]],
        on_hide_to_tray: Callable[[], None] | None = None,
        on_update_gemini_config: Callable[[str, str], str] | None = None,
        owner_name: str = "Abdullah",
        initial_provider: str = "gemini",
        wake_enabled: bool = True,
    ) -> None:
        super().__init__()
        self.events = events
        self._on_mic_click = on_mic_click
        self._on_stop_click = on_stop_click
        self._on_submit_text = on_submit_text
        self._on_toggle_wake = on_toggle_wake
        self._on_switch_llm = on_switch_llm
        self._on_set_status = on_set_status
        self._on_resolve_confirm = on_resolve_confirm
        self._on_switch_to_pill = on_switch_to_pill
        self._get_dashboard_info = get_dashboard_info
        self._on_hide_to_tray = on_hide_to_tray
        self._on_update_gemini_config = on_update_gemini_config
        self._owner_name = owner_name or "Abdullah"
        self._provider = initial_provider
        self._wake_enabled = wake_enabled
        self._force_quit = False
        self._is_fullscreen = False
        self._normal_geometry: Any = None

        self._drag_offset: QPoint | None = None
        self._current_state = AgentState.IDLE
        self._tool_cards: dict[str, ToolCardWidget] = {}
        self._assistant_bubbles: dict[str, QLabel] = {}
        self._feed_entries: list[dict[str, Any]] = []
        self._status_buttons: dict[str, QPushButton] = {}
        self._has_activity = False

        self.setWindowTitle("NUVOS — Windows AI Agent")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(960, 660)
        self.setMinimumSize(820, 560)

        self._build_ui()
        self._center_on_screen()

        self.state_signal.connect(self._apply_state)
        self.audio_signal.connect(self._apply_audio_level)
        self.activity_signal.connect(self._apply_activity)

        self.events.subscribe_state(self._emit_state_threadsafe)
        self.events.subscribe_audio_level(self._emit_audio_threadsafe)
        self.events.subscribe_activity(self._emit_activity_threadsafe)

        # Periodic telemetry refresh (MCP status, active brain, battery)
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self._refresh_telemetry)
        self._telemetry_timer.start(3000)
        self._refresh_telemetry()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(0)
        self._outer_layout = outer

        # Left Sidebar (248px)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(248)
        self.sidebar.setStyleSheet(
            """
            QFrame#sidebar {
                background-color: rgba(11, 17, 32, 245);
                border-top-left-radius: 18px;
                border-bottom-left-radius: 18px;
                border-right: 1px solid rgba(51, 65, 85, 130);
            }
            """
        )
        sb = QVBoxLayout(self.sidebar)
        sb.setContentsMargins(16, 18, 16, 16)
        sb.setSpacing(10)

        brand_title = QLabel("NUVOS")
        brand_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_title.setStyleSheet(
            "color: #F8FAFC; font-family: 'Segoe UI'; font-size: 18px; font-weight: 800; letter-spacing: 3px; background: transparent;"
        )
        brand_sub = QLabel("WINDOWS AI AGENT")
        brand_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_sub.setStyleSheet(
            "color: #38BDF8; font-family: 'Segoe UI'; font-size: 9px; font-weight: 700; letter-spacing: 2px; background: transparent;"
        )
        sb.addWidget(brand_title)
        sb.addWidget(brand_sub)

        orb_wrap = QHBoxLayout()
        orb_wrap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.orb = NeuralOrbWidget(self)
        orb_wrap.addWidget(self.orb)
        sb.addLayout(orb_wrap)

        self.sidebar_state_pill = QLabel("NUVOS • Ready")
        self.sidebar_state_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sidebar_state_pill.setStyleSheet(
            """
            QLabel {
                color: #E0F2FE;
                background-color: rgba(30, 41, 59, 190);
                border: 1px solid rgba(56, 189, 248, 85);
                border-radius: 11px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            """
        )
        sb.addWidget(self.sidebar_state_pill)

        # Live Status section
        status_hdr = QLabel("LIVE STATUS (PHONE ENGINE)")
        status_hdr.setStyleSheet(
            "color: #64748B; font-family: 'Segoe UI'; font-size: 10px; font-weight: 700; letter-spacing: 1px; margin-top: 6px; background: transparent;"
        )
        sb.addWidget(status_hdr)

        status_grid = QGridLayout()
        status_grid.setSpacing(6)
        status_defs = [
            ("available", "Available", "I'm free now", None),
            ("in class", "In Class", "in class", 120),
            ("sleeping", "Sleeping", "sleeping", 480),
            ("busy", "Busy 2h", "busy", 120),
        ]
        for idx, (key, label, phrase, mins) in enumerate(status_defs):
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(
                lambda _chk=False, p=phrase, m=mins, k=key: self._handle_status_click(k, p, m)
            )
            self._status_buttons[key] = btn
            status_grid.addWidget(btn, idx // 2, idx % 2)
        sb.addLayout(status_grid)
        self._style_status_buttons("available")

        ring_btn = QPushButton("📞  Ring My Phone (Free)")
        ring_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ring_btn.clicked.connect(
            lambda: self._submit_prompt("Get a mobile call link and ring my phone")
        )
        ring_btn.setStyleSheet(
            """
            QPushButton {
                color: #A7F3D0;
                background-color: rgba(16, 185, 129, 32);
                border: 1px solid rgba(52, 211, 153, 120);
                border-radius: 10px;
                padding: 7px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
                margin-top: 2px;
            }
            QPushButton:hover {
                color: #ECFDF5;
                background-color: rgba(16, 185, 129, 65);
                border: 1px solid rgba(52, 211, 153, 210);
            }
            """
        )
        sb.addWidget(ring_btn)

        qa_row = QHBoxLayout()
        qa_row.setSpacing(6)
        screen_btn = QPushButton("Analyze Screen")
        screen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        screen_btn.clicked.connect(lambda: self._submit_prompt("What is on my screen?"))
        pomo_btn = QPushButton("Pomodoro 25m")
        pomo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        pomo_btn.clicked.connect(lambda: self._submit_prompt("Start pomodoro"))
        qa_qss = """
            QPushButton {
                color: #BAE6FD;
                background-color: rgba(14, 116, 144, 42);
                border: 1px solid rgba(56, 189, 248, 100);
                border-radius: 9px;
                padding: 5px 6px;
                font-family: 'Segoe UI';
                font-size: 10px;
                font-weight: 700;
            }
            QPushButton:hover {
                color: #F0F9FF;
                background-color: rgba(2, 132, 199, 95);
            }
        """
        screen_btn.setStyleSheet(qa_qss)
        pomo_btn.setStyleSheet(qa_qss)
        qa_row.addWidget(screen_btn)
        qa_row.addWidget(pomo_btn)
        sb.addLayout(qa_row)

        # Workflow Macros section
        macros_hdr = QLabel("WORKFLOW MACROS")
        macros_hdr.setStyleSheet(
            "color: #64748B; font-family: 'Segoe UI'; font-size: 10px; font-weight: 700; letter-spacing: 1px; margin-top: 6px; background: transparent;"
        )
        sb.addWidget(macros_hdr)

        macro_defs = [
            ("Coding Mode", "Start coding mode"),
            ("Study Mode", "Start study mode"),
            ("Meeting Mode", "Start meeting mode"),
            ("Chill Mode", "Start chill mode"),
        ]
        for label, prompt in macro_defs:
            mbtn = QPushButton(f"▸  {label}")
            mbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            mbtn.clicked.connect(lambda _chk=False, p=prompt: self._submit_prompt(p))
            mbtn.setStyleSheet(
                """
                QPushButton {
                    text-align: left;
                    color: #CBD5E1;
                    background-color: rgba(15, 23, 42, 180);
                    border: 1px solid rgba(51, 65, 85, 140);
                    border-radius: 10px;
                    padding: 7px 10px;
                    font-family: 'Segoe UI';
                    font-size: 11px;
                    font-weight: 600;
                }
                QPushButton:hover {
                    color: #F8FAFC;
                    background-color: rgba(30, 41, 59, 230);
                    border: 1px solid rgba(56, 189, 248, 130);
                }
                """
            )
            sb.addWidget(mbtn)

        sb.addStretch(1)

        # Bottom quick toggles
        self.wake_btn = QPushButton()
        self.wake_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wake_btn.clicked.connect(self._handle_toggle_wake)
        self._refresh_wake_btn()

        self.brain_btn = QPushButton()
        self.brain_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.brain_btn.clicked.connect(self._handle_toggle_brain)
        self._refresh_brain_btn()

        self.api_btn = QPushButton("Gemini API Key & Model")
        self.api_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.api_btn.clicked.connect(self._open_api_settings_dialog)
        self.api_btn.setStyleSheet(
            """
            QPushButton {
                color: #7DD3FC;
                background-color: rgba(15, 23, 42, 165);
                border: 1px solid rgba(56, 189, 248, 90);
                border-radius: 10px;
                padding: 6px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                color: #E0F2FE;
                border: 1px solid rgba(56, 189, 248, 175);
            }
            """
        )

        self.pill_btn = QPushButton("Mini Pill Mode")
        self.pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill_btn.clicked.connect(self._on_switch_to_pill)
        self.pill_btn.setStyleSheet(
            """
            QPushButton {
                color: #94A3B8;
                background-color: rgba(15, 23, 42, 150);
                border: 1px solid rgba(51, 65, 85, 130);
                border-radius: 10px;
                padding: 6px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                color: #E2E8F0;
                border: 1px solid rgba(129, 140, 248, 140);
            }
            """
        )

        util_row = QHBoxLayout()
        util_row.setSpacing(6)
        export_btn = QPushButton("Export Chat")
        export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        export_btn.clicked.connect(self._handle_export_click)
        clear_btn = QPushButton("Clear Feed")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self.clear_feed)
        util_qss = """
            QPushButton {
                color: #94A3B8;
                background-color: rgba(15, 23, 42, 160);
                border: 1px solid rgba(51, 65, 85, 130);
                border-radius: 9px;
                padding: 5px 8px;
                font-family: 'Segoe UI';
                font-size: 10px;
                font-weight: 600;
            }
            QPushButton:hover {
                color: #E2E8F0;
                border: 1px solid rgba(56, 189, 248, 130);
            }
        """
        export_btn.setStyleSheet(util_qss)
        clear_btn.setStyleSheet(util_qss)
        util_row.addWidget(export_btn)
        util_row.addWidget(clear_btn)

        sb.addWidget(self.wake_btn)
        sb.addWidget(self.brain_btn)
        sb.addWidget(self.api_btn)
        sb.addLayout(util_row)
        sb.addWidget(self.pill_btn)

        # Right Main Stage
        self.stage = QWidget()
        stage_layout = QVBoxLayout(self.stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        stage_layout.setSpacing(0)

        # Draggable Title Bar (48px)
        self.title_bar = QFrame()
        self.title_bar.setFixedHeight(48)
        self.title_bar.setStyleSheet(
            """
            QFrame {
                background-color: rgba(7, 11, 20, 215);
                border-top-right-radius: 18px;
                border-bottom: 1px solid rgba(51, 65, 85, 110);
            }
            """
        )
        tb = QHBoxLayout(self.title_bar)
        tb.setContentsMargins(16, 6, 12, 6)
        tb.setSpacing(8)

        self.mcp_chip = QLabel("● Windows-MCP: Connecting...")
        self.brain_chip = QLabel(f"● {self._provider.title()}")
        self.battery_chip = QLabel("● Battery: --")
        self.sys_chip = QLabel("● CPU -- · RAM --")
        for chip in (self.mcp_chip, self.brain_chip, self.battery_chip, self.sys_chip):
            chip.setStyleSheet(
                """
                QLabel {
                    color: #94A3B8;
                    background-color: rgba(15, 23, 42, 210);
                    border: 1px solid rgba(51, 65, 85, 140);
                    border-radius: 10px;
                    padding: 3px 9px;
                    font-family: 'Segoe UI';
                    font-size: 11px;
                    font-weight: 600;
                }
                """
            )
            tb.addWidget(chip)

        tb.addStretch(1)

        btn_mini = QPushButton("Mini Pill")
        btn_mini.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_mini.clicked.connect(self._on_switch_to_pill)
        btn_mini.setStyleSheet(
            """
            QPushButton {
                color: #BAE6FD;
                background-color: rgba(30, 41, 59, 170);
                border: 1px solid rgba(56, 189, 248, 80);
                border-radius: 9px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(56, 189, 248, 50);
            }
            """
        )

        btn_min = QPushButton("—")
        btn_min.setFixedSize(28, 26)
        btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_min.setToolTip("Minimize")
        btn_min.clicked.connect(self.showMinimized)

        self.btn_fullscreen = QPushButton("⛶")
        self.btn_fullscreen.setFixedSize(28, 26)
        self.btn_fullscreen.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fullscreen.setToolTip("Toggle Full Screen (F11)")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)

        btn_close = QPushButton("✕")
        btn_close.setFixedSize(28, 26)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip("Hide to System Tray (keeps listening for wake words)")
        btn_close.clicked.connect(self._hide_to_tray)

        win_btn_qss = """
            QPushButton {
                color: #94A3B8;
                background-color: rgba(15, 23, 42, 180);
                border: 1px solid rgba(51, 65, 85, 120);
                border-radius: 8px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover {
                color: #F8FAFC;
                background-color: rgba(51, 65, 85, 220);
            }
        """
        btn_min.setStyleSheet(win_btn_qss)
        self.btn_fullscreen.setStyleSheet(win_btn_qss)
        btn_close.setStyleSheet(
            win_btn_qss
            + "QPushButton:hover { color: #FFFFFF; background-color: rgba(239, 68, 68, 200); }"
        )

        tb.addWidget(btn_mini)
        tb.addWidget(btn_min)
        tb.addWidget(self.btn_fullscreen)
        tb.addWidget(btn_close)
        stage_layout.addWidget(self.title_bar)

        # Collapsible Ctrl+F Transcript Search Bar
        self.search_bar = QFrame()
        self.search_bar.setVisible(False)
        self.search_bar.setStyleSheet(
            """
            QFrame {
                background-color: rgba(15, 23, 42, 225);
                border-bottom: 1px solid rgba(56, 189, 248, 80);
            }
            """
        )
        sbl = QHBoxLayout(self.search_bar)
        sbl.setContentsMargins(16, 6, 16, 6)
        sbl.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter messages & tool outputs (Ctrl+F)...")
        self.search_input.textChanged.connect(self.filter_feed)
        self.search_input.setStyleSheet(
            """
            QLineEdit {
                background-color: rgba(7, 11, 20, 210);
                color: #F8FAFC;
                border: 1px solid rgba(56, 189, 248, 110);
                border-radius: 8px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 12px;
            }
            """
        )
        search_close = QPushButton("✕")
        search_close.setFixedSize(24, 24)
        search_close.setCursor(Qt.CursorShape.PointingHandCursor)
        search_close.setStyleSheet(win_btn_qss)
        search_close.clicked.connect(self._close_search_bar)
        sbl.addWidget(self.search_input, 1)
        sbl.addWidget(search_close)
        stage_layout.addWidget(self.search_bar)

        # Scrollable Timeline + Hero Welcome
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(_SCROLLBAR_QSS)

        self.feed_container = QWidget()
        self.feed_container.setStyleSheet("background: transparent;")
        self.feed_layout = QVBoxLayout(self.feed_container)
        self.feed_layout.setContentsMargins(20, 16, 20, 16)
        self.feed_layout.setSpacing(10)

        self.hero_frame = self._build_hero_widget()
        self.feed_layout.addWidget(self.hero_frame)
        self.feed_layout.addStretch(1)

        self.scroll.setWidget(self.feed_container)
        stage_layout.addWidget(self.scroll, 1)

        # Interactive Safety Confirmation Bar
        self.confirm_bar = QFrame()
        self.confirm_bar.setVisible(False)
        self.confirm_bar.setStyleSheet(
            """
            QFrame {
                background-color: rgba(127, 29, 29, 90);
                border: 1px solid rgba(251, 113, 133, 175);
                border-radius: 12px;
                margin: 0px 18px 8px 18px;
            }
            """
        )
        cb = QHBoxLayout(self.confirm_bar)
        cb.setContentsMargins(14, 8, 12, 8)
        cb.setSpacing(10)

        self.confirm_label = QLabel("Confirmation required.")
        self.confirm_label.setWordWrap(True)
        self.confirm_label.setStyleSheet(
            "color: #FFE4E6; font-family: 'Segoe UI'; font-size: 12px; font-weight: 600; border: none; background: transparent;"
        )

        btn_confirm = QPushButton("Confirm")
        btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_confirm.clicked.connect(lambda: self._handle_confirm_btn(True))
        btn_confirm.setStyleSheet(
            """
            QPushButton {
                background-color: #10B981;
                color: #FFFFFF;
                border: none;
                border-radius: 9px;
                padding: 5px 14px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #059669; }
            """
        )

        btn_cancel = QPushButton("Cancel")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(lambda: self._handle_confirm_btn(False))
        btn_cancel.setStyleSheet(
            """
            QPushButton {
                background-color: #EF4444;
                color: #FFFFFF;
                border: none;
                border-radius: 9px;
                padding: 5px 14px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #DC2626; }
            """
        )

        cb.addWidget(self.confirm_label, 1)
        cb.addWidget(btn_confirm)
        cb.addWidget(btn_cancel)
        stage_layout.addWidget(self.confirm_bar)

        # Bottom Command Dock
        dock_wrap = QWidget()
        dock_wrap.setStyleSheet("background: transparent;")
        dw = QVBoxLayout(dock_wrap)
        dw.setContentsMargins(18, 4, 18, 16)
        dw.setSpacing(0)

        self.dock = QFrame()
        self.dock.setObjectName("commandDock")
        self.dock.setStyleSheet(
            """
            QFrame#commandDock {
                background-color: rgba(15, 23, 42, 235);
                border: 1px solid rgba(56, 189, 248, 100);
                border-radius: 16px;
            }
            """
        )
        dl = QHBoxLayout(self.dock)
        dl.setContentsMargins(12, 8, 10, 8)
        dl.setSpacing(8)

        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(
            "Ask NUVOS to run anything, or press Ctrl+Space to speak..."
        )
        self.input_edit.returnPressed.connect(self._handle_send_input)
        self.input_edit.setStyleSheet(
            """
            QLineEdit {
                background: transparent;
                border: none;
                color: #F8FAFC;
                font-family: 'Segoe UI';
                font-size: 13px;
                padding: 4px 4px;
            }
            """
        )

        self.dock_wave = WaveformWidget(self)

        self.dock_mic_btn = QPushButton("Mic")
        self.dock_mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dock_mic_btn.setToolTip("Toggle Voice Capture (Ctrl+Space)")
        self.dock_mic_btn.clicked.connect(self._on_mic_click)
        self._style_mic_btn(listening=False)

        self.dock_run_btn = QPushButton("Run")
        self.dock_run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dock_run_btn.clicked.connect(self._handle_send_input)
        self.dock_run_btn.setStyleSheet(
            """
            QPushButton {
                background-color: #0284C7;
                color: #FFFFFF;
                border: 1px solid rgba(56, 189, 248, 150);
                border-radius: 10px;
                padding: 6px 14px;
                font-family: 'Segoe UI';
                font-size: 12px;
                font-weight: 700;
            }
            QPushButton:hover { background-color: #0369A1; }
            """
        )

        self.dock_stop_btn = QPushButton("STOP")
        self.dock_stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dock_stop_btn.setToolTip("Interrupt speech or execution (Esc)")
        self.dock_stop_btn.clicked.connect(self._on_stop_click)
        self.dock_stop_btn.setStyleSheet(
            """
            QPushButton {
                background-color: rgba(239, 68, 68, 220);
                color: #FFFFFF;
                border: 1px solid rgba(254, 202, 202, 130);
                border-radius: 10px;
                padding: 6px 12px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 800;
            }
            QPushButton:hover { background-color: #DC2626; }
            """
        )

        dl.addWidget(self.input_edit, 1)
        dl.addWidget(self.dock_wave)
        dl.addWidget(self.dock_mic_btn)
        dl.addWidget(self.dock_run_btn)
        dl.addWidget(self.dock_stop_btn)
        dw.addWidget(self.dock)
        stage_layout.addWidget(dock_wrap)

        outer.addWidget(self.sidebar)
        outer.addWidget(self.stage, 1)

    def _build_hero_widget(self) -> QFrame:
        hero = QFrame()
        hero.setStyleSheet("background: transparent; border: none;")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(6, 16, 6, 8)
        hl.setSpacing(10)

        title = QLabel(f"Hey {self._owner_name}, what should I run?")
        title.setStyleSheet(
            "color: #F8FAFC; font-family: 'Segoe UI'; font-size: 22px; font-weight: 700;"
        )
        sub = QLabel(
            "Press Ctrl + Space to talk or type any task below. "
            "NUVOS executes apps, files, browser, hardware, and calls live."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(
            "color: #94A3B8; font-family: 'Segoe UI'; font-size: 13px; margin-bottom: 8px;"
        )

        hl.addWidget(title)
        hl.addWidget(sub)

        grid = QGridLayout()
        grid.setSpacing(10)
        starters = [
            ("Hardware Check", "Check my battery, volume, and brightness"),
            ("YouTube Quick Play", "Play lofi hip hop on YouTube"),
            ("Clipboard Digest", "Summarize what's on my clipboard"),
            ("Clean Downloads", "Preview organizing my Downloads folder"),
            ("Coding Mode", "Start coding mode"),
            ("Phone Persona", "Preview my busy phone call persona"),
        ]
        for idx, (card_title, prompt) in enumerate(starters):
            btn = QPushButton(f"{card_title}\n{prompt}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setMinimumHeight(64)
            btn.clicked.connect(lambda _chk=False, p=prompt: self._submit_prompt(p))
            btn.setStyleSheet(
                """
                QPushButton {
                    text-align: left;
                    color: #E2E8F0;
                    background-color: rgba(19, 29, 51, 210);
                    border: 1px solid rgba(56, 189, 248, 65);
                    border-radius: 13px;
                    padding: 10px 14px;
                    font-family: 'Segoe UI';
                    font-size: 12px;
                    font-weight: 600;
                }
                QPushButton:hover {
                    background-color: rgba(30, 41, 59, 245);
                    border: 1px solid rgba(34, 211, 238, 175);
                }
                """
            )
            grid.addWidget(btn, idx // 2, idx % 2)

        hl.addLayout(grid)
        return hero

    def _style_status_buttons(self, active_key: str) -> None:
        for key, btn in self._status_buttons.items():
            if key == active_key:
                btn.setStyleSheet(
                    """
                    QPushButton {
                        color: #ECFEFF;
                        background-color: rgba(34, 211, 238, 55);
                        border: 1px solid rgba(34, 211, 238, 180);
                        border-radius: 9px;
                        padding: 6px 8px;
                        font-family: 'Segoe UI';
                        font-size: 11px;
                        font-weight: 700;
                    }
                    """
                )
            else:
                btn.setStyleSheet(
                    """
                    QPushButton {
                        color: #94A3B8;
                        background-color: rgba(15, 23, 42, 180);
                        border: 1px solid rgba(51, 65, 85, 130);
                        border-radius: 9px;
                        padding: 6px 8px;
                        font-family: 'Segoe UI';
                        font-size: 11px;
                        font-weight: 600;
                    }
                    QPushButton:hover {
                        color: #E2E8F0;
                        border: 1px solid rgba(56, 189, 248, 120);
                    }
                    """
                )

    def _style_mic_btn(self, listening: bool) -> None:
        if listening:
            self.dock_mic_btn.setText("● Listening")
            self.dock_mic_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: rgba(34, 211, 238, 225);
                    color: #042F2E;
                    border: 1px solid #A5F3FC;
                    border-radius: 10px;
                    padding: 6px 12px;
                    font-family: 'Segoe UI';
                    font-size: 12px;
                    font-weight: 800;
                }
                """
            )
        else:
            self.dock_mic_btn.setText("Mic")
            self.dock_mic_btn.setStyleSheet(
                """
                QPushButton {
                    background-color: rgba(34, 211, 238, 35);
                    color: #E0F2FE;
                    border: 1px solid rgba(34, 211, 238, 110);
                    border-radius: 10px;
                    padding: 6px 12px;
                    font-family: 'Segoe UI';
                    font-size: 12px;
                    font-weight: 700;
                }
                QPushButton:hover { background-color: rgba(34, 211, 238, 70); }
                """
            )

    def _refresh_wake_btn(self) -> None:
        state_txt = "ON" if self._wake_enabled else "OFF"
        accent = "rgba(52, 211, 153, 130)" if self._wake_enabled else "rgba(51, 65, 85, 130)"
        color = "#6EE7B7" if self._wake_enabled else "#94A3B8"
        self.wake_btn.setText(f"Wake Word (NUVOS / Penguin): {state_txt}")
        self.wake_btn.setStyleSheet(
            f"""
            QPushButton {{
                color: {color};
                background-color: rgba(15, 23, 42, 180);
                border: 1px solid {accent};
                border-radius: 10px;
                padding: 6px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }}
            QPushButton:hover {{ border: 1px solid rgba(56, 189, 248, 140); }}
            """
        )

    def _refresh_brain_btn(self) -> None:
        label = "Gemini" if self._provider == "gemini" else "Ollama (Local)"
        self.brain_btn.setText(f"Brain: {label}")
        self.brain_btn.setStyleSheet(
            """
            QPushButton {
                color: #C4B5FD;
                background-color: rgba(15, 23, 42, 180);
                border: 1px solid rgba(129, 140, 248, 110);
                border-radius: 10px;
                padding: 6px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { border: 1px solid rgba(167, 139, 250, 180); }
            """
        )

    def _handle_status_click(self, key: str, phrase: str, mins: int | None) -> None:
        self._style_status_buttons(key)
        self._on_set_status(phrase, mins)

    def _handle_toggle_wake(self) -> None:
        self._wake_enabled = bool(self._on_toggle_wake())
        self._refresh_wake_btn()

    def _handle_toggle_brain(self) -> None:
        self._provider = "ollama" if self._provider == "gemini" else "gemini"
        self._on_switch_llm(self._provider)
        self._refresh_brain_btn()
        self._refresh_telemetry()

    def _open_api_settings_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Gemini API Key & Model")
        dlg.setModal(True)
        dlg.setMinimumWidth(460)
        dlg.setStyleSheet(
            """
            QDialog {
                background-color: #0B1120;
                color: #E2E8F0;
                font-family: 'Segoe UI';
            }
            QLabel {
                color: #CBD5E1;
                font-size: 12px;
            }
            QLineEdit, QComboBox {
                background-color: #131D33;
                color: #F8FAFC;
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: 8px;
                padding: 7px 10px;
                font-size: 12px;
            }
            QPushButton {
                background-color: #1E293B;
                color: #E0F2FE;
                border: 1px solid rgba(56, 189, 248, 110);
                border-radius: 8px;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #0284C7;
                color: #FFFFFF;
            }
            """
        )
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        info_lbl = QLabel(
            "Note: Google AI Studio API keys are billed separately from consumer "
            "Gemini Pro / Antigravity accounts.\n"
            "Open Google AI Studio under your Google account to create an API key "
            "(or link Cloud billing/credits to unlock Neon/Carbon models), then paste it below."
        )
        info_lbl.setWordWrap(True)
        layout.addWidget(info_lbl)

        open_studio_btn = QPushButton("Open Google AI Studio (aistudio.google.com/apikey)")
        open_studio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_studio_btn.clicked.connect(
            lambda: webbrowser.open("https://aistudio.google.com/apikey")
        )
        layout.addWidget(open_studio_btn)

        key_lbl = QLabel("Gemini API Key (leave blank to keep current key):")
        key_edit = QLineEdit()
        key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        key_edit.setPlaceholderText("Paste AIza... key from Google AI Studio")
        layout.addWidget(key_lbl)
        layout.addWidget(key_edit)

        model_lbl = QLabel("Primary Gemini Model:")
        model_combo = QComboBox()
        model_combo.setEditable(True)
        model_combo.addItems(
            [
                "gemini-3.5-flash",
                "gemini-4-neon",
                "gemini-4-carbon",
                "gemini-4-hydrogen",
                "gemini-3.6-flash",
                "gemini-3.5-flash-lite",
                "gemini-3.8-flash",
                "gemini-3.7-flash",
                "gemini-3.1-flash-lite",
            ]
        )
        try:
            cur_model = str(self._get_dashboard_info().get("model") or "").strip()
        except Exception:
            cur_model = ""
        if cur_model:
            idx = model_combo.findText(cur_model)
            if idx >= 0:
                model_combo.setCurrentIndex(idx)
            else:
                model_combo.setCurrentText(cur_model)
        layout.addWidget(model_lbl)
        layout.addWidget(model_combo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        if dlg.exec() == QDialog.DialogCode.Accepted and self._on_update_gemini_config is not None:
            new_key = key_edit.text().strip()
            new_model = model_combo.currentText().strip()
            if new_key or new_model:
                self._on_update_gemini_config(new_key, new_model)
                self._refresh_telemetry()

    def _handle_confirm_btn(self, approved: bool) -> None:
        self.confirm_bar.setVisible(False)
        self._on_resolve_confirm(approved)

    def _handle_send_input(self) -> None:
        text = self.input_edit.text().strip()
        if not text:
            return
        self.input_edit.clear()
        self._submit_prompt(text)

    def _submit_prompt(self, text: str) -> None:
        self._on_submit_text(text)

    def _refresh_telemetry(self) -> None:
        try:
            info = self._get_dashboard_info()
        except Exception:
            info = {}

        if info.get("mcp_connected"):
            n = info.get("mcp_tool_count", 0)
            self.mcp_chip.setText(f"● Windows-MCP ({n} tools)")
            self.mcp_chip.setStyleSheet(
                "QLabel { color: #34D399; background-color: rgba(16, 185, 129, 24); "
                "border: 1px solid rgba(52, 211, 153, 85); border-radius: 10px; "
                "padding: 3px 9px; font-family: 'Segoe UI'; font-size: 11px; font-weight: 600; }"
            )
        else:
            self.mcp_chip.setText("● Windows-MCP: Connecting...")

        prov = str(info.get("provider") or self._provider)
        self._provider = prov
        model = str(info.get("model") or "")
        brain_txt = f"● {prov.title()}" + (f" ({model})" if model else "")
        self.brain_chip.setText(brain_txt)
        self._refresh_brain_btn()
        if "wake_enabled" in info:
            self._wake_enabled = bool(info["wake_enabled"])
            self._refresh_wake_btn()

        batt = psutil.sensors_battery()
        if batt is not None:
            pct = round(batt.percent)
            chg = " ⚡" if batt.power_plugged else ""
            self.battery_chip.setText(f"● Battery {pct}%{chg}")
        else:
            self.battery_chip.setText("● AC Power")

        try:
            cpu_pct = round(psutil.cpu_percent(interval=None))
            ram_pct = round(psutil.virtual_memory().percent)
            self.sys_chip.setText(f"● CPU {cpu_pct}% · RAM {ram_pct}%")
        except Exception:
            pass

        owner_st = info.get("owner_status") or {}
        if not owner_st.get("busy"):
            self._style_status_buttons("available")
        else:
            act = str(owner_st.get("activity") or "").lower()
            if "class" in act:
                self._style_status_buttons("in class")
            elif "sleep" in act:
                self._style_status_buttons("sleeping")
            else:
                self._style_status_buttons("busy")

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (geo.height() - self.height()) // 2
        self.move(x, y)

    def _emit_state_threadsafe(self, snapshot: StateSnapshot) -> None:
        self.state_signal.emit(snapshot)

    def _emit_audio_threadsafe(self, level: float) -> None:
        self.audio_signal.emit(level)

    def _emit_activity_threadsafe(self, event: ActivityEvent) -> None:
        self.activity_signal.emit(event)

    def _apply_audio_level(self, level: float) -> None:
        self.orb.set_audio_level(level)
        self.dock_wave.set_level(level)

    def _apply_state(self, snapshot: StateSnapshot) -> None:
        self._current_state = snapshot.state
        self.orb.set_state(snapshot.state)
        self.dock_wave.set_state(snapshot.state)
        self._style_mic_btn(snapshot.state == AgentState.LISTENING)

        label = "NUVOS • Ready" if snapshot.state == AgentState.IDLE else snapshot.hud_label()
        if len(label) > 30:
            label = label[:27] + "..."
        self.sidebar_state_pill.setText(label)

        c1_hex, _ = _STATE_PALETTE.get(snapshot.state, ("#38BDF8", "#818CF8"))
        self.sidebar_state_pill.setStyleSheet(
            f"""
            QLabel {{
                color: #F8FAFC;
                background-color: rgba(30, 41, 59, 210);
                border: 1px solid {c1_hex};
                border-radius: 11px;
                padding: 4px 10px;
                font-family: 'Segoe UI';
                font-size: 11px;
                font-weight: 600;
            }}
            """
        )

        if snapshot.state == AgentState.CONFIRMING:
            self.confirm_label.setText(snapshot.detail or "Confirm this action?")
            self.confirm_bar.setVisible(True)
        else:
            self.confirm_bar.setVisible(False)

        self.update()

    def _insert_feed_widget(
        self,
        widget: QWidget,
        kind: str = "system",
        title: str = "",
        body: str = "",
        event_id: str = "",
    ) -> None:
        if not self._has_activity:
            self._has_activity = True
            self.hero_frame.setVisible(False)
        self._feed_entries.append(
            {
                "widget": widget,
                "kind": kind,
                "title": title,
                "body": body,
                "event_id": event_id,
            }
        )
        # Insert just above the trailing stretch
        idx = max(0, self.feed_layout.count() - 1)
        self.feed_layout.insertWidget(idx, widget)
        if hasattr(self, "search_bar") and self.search_bar.isVisible():
            self.filter_feed(self.search_input.text())
        QTimer.singleShot(30, self._scroll_to_bottom)

    def filter_feed(self, query: str) -> int:
        """Show only feed entries matching *query* case-insensitively and return visible count."""
        q = (query or "").strip().lower()
        visible_count = 0
        for entry in self._feed_entries:
            w = entry["widget"]
            hay = f"{entry.get('title', '')} {entry.get('body', '')}".lower()
            matched = (not q) or (q in hay)
            w.setVisible(matched)
            if matched:
                visible_count += 1
        return visible_count

    def _close_search_bar(self) -> None:
        self.search_input.clear()
        self.search_bar.setVisible(False)
        self.filter_feed("")

    def clear_feed(self) -> None:
        """Clear all conversation bubbles and tool cards from the Command Center feed."""
        for entry in self._feed_entries:
            w = entry["widget"]
            self.feed_layout.removeWidget(w)
            w.deleteLater()
        self._feed_entries.clear()
        self._tool_cards.clear()
        self._assistant_bubbles.clear()
        self._has_activity = False
        self.hero_frame.setVisible(True)
        if hasattr(self, "search_bar") and self.search_bar.isVisible():
            self._close_search_bar()

    def export_transcript_markdown(self, output_dir: Path | None = None) -> Path:
        """Save the current feed session as a Markdown transcript and return its file path."""
        target_dir = (
            Path(output_dir)
            if output_dir is not None
            else Path(__file__).resolve().parent.parent / "data" / "transcripts"
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = target_dir / f"nuvos_chat_{stamp}.md"

        lines = [
            "# NUVOS Session Transcript",
            f"- Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "",
        ]
        for entry in self._feed_entries:
            kind = entry.get("kind", "")
            title = str(entry.get("title", "")).strip()
            body = str(entry.get("body", "")).strip()
            if kind == "user":
                lines.append(f"### You\n{body}\n")
            elif kind == "assistant":
                lines.append(f"### NUVOS\n{body}\n")
            elif kind in {"tool_start", "tool_done"}:
                lines.append(f"- **Tool `{title}`:** `{body}`")
            elif kind == "system":
                lines.append(f"- *{title}:* {body}" if body else f"- *{title}*")

        out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
        return out_path

    def _handle_export_click(self) -> None:
        out_path = self.export_transcript_markdown()
        self.events.emit_activity(
            ActivityEvent(
                kind="system",
                title="Transcript Exported",
                body=f"Saved to {out_path}",
                status="ok",
            )
        )

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _apply_activity(self, event: ActivityEvent) -> None:
        kind = event.kind
        if kind == "user":
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(60, 2, 0, 2)
            rl.addStretch(1)
            bubble = QLabel(event.body)
            bubble.setWordWrap(True)
            bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            bubble.setStyleSheet(
                """
                QLabel {
                    color: #ECFEFF;
                    background-color: rgba(14, 116, 144, 140);
                    border: 1px solid rgba(34, 211, 238, 120);
                    border-radius: 14px;
                    padding: 9px 14px;
                    font-family: 'Segoe UI';
                    font-size: 13px;
                }
                """
            )
            rl.addWidget(bubble)
            self._insert_feed_widget(row, kind="user", title=event.title or "You", body=event.body)
            return

        if kind == "tool_start":
            card = ToolCardWidget(event.title, event.body, status="running", parent=self.feed_container)
            if event.event_id:
                self._tool_cards[event.event_id] = card
            self._insert_feed_widget(
                card,
                kind="tool_start",
                title=event.title,
                body=event.body,
                event_id=event.event_id or "",
            )
            return

        if kind == "tool_done":
            existing = self._tool_cards.get(event.event_id) if event.event_id else None
            if existing is not None:
                existing.update_status(event.status or "ok", event.body)
                for entry in self._feed_entries:
                    if entry.get("event_id") == event.event_id and entry.get("kind") == "tool_start":
                        entry["kind"] = "tool_done"
                        entry["body"] = event.body
                        break
                QTimer.singleShot(30, self._scroll_to_bottom)
            else:
                card = ToolCardWidget(
                    event.title,
                    event.body,
                    status=event.status or "ok",
                    parent=self.feed_container,
                )
                self._insert_feed_widget(
                    card,
                    kind="tool_done",
                    title=event.title,
                    body=event.body,
                    event_id=event.event_id or "",
                )
            return

        if kind == "assistant":
            if event.event_id and event.event_id in self._assistant_bubbles:
                lbl = self._assistant_bubbles[event.event_id]
                lbl.setText(event.body)
                for entry in self._feed_entries:
                    if entry.get("event_id") == event.event_id and entry.get("kind") == "assistant":
                        entry["body"] = event.body
                        break
                QTimer.singleShot(15, self._scroll_to_bottom)
                return

            row = QFrame()
            row.setStyleSheet(
                """
                QFrame {
                    background-color: rgba(15, 23, 42, 225);
                    border: 1px solid rgba(129, 140, 248, 85);
                    border-radius: 14px;
                }
                """
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 10, 14, 10)
            rl.setSpacing(10)

            avatar = QLabel("N")
            avatar.setFixedSize(26, 26)
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar.setStyleSheet(
                """
                QLabel {
                    color: #F8FAFC;
                    background-color: rgba(56, 189, 248, 80);
                    border: 1px solid rgba(56, 189, 248, 170);
                    border-radius: 13px;
                    font-family: 'Segoe UI';
                    font-size: 12px;
                    font-weight: 800;
                }
                """
            )
            text = QLabel(event.body)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            text.setStyleSheet(
                "color: #F1F5F9; font-family: 'Segoe UI'; font-size: 13px; border: none; background: transparent;"
            )
            if event.event_id:
                self._assistant_bubbles[event.event_id] = text
            rl.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
            rl.addWidget(text, 1)
            self._insert_feed_widget(
                row,
                kind="assistant",
                title=event.title or "NUVOS",
                body=event.body,
                event_id=event.event_id or "",
            )
            return

        if kind == "system":
            pill = QLabel(f"• {event.title}: {event.body}" if event.body else f"• {event.title}")
            pill.setWordWrap(True)
            color = "#FCA5A5" if event.status == "error" else "#94A3B8"
            pill.setStyleSheet(
                f"color: {color}; font-family: 'Segoe UI'; font-size: 11px; padding: 2px 6px;"
            )
            self._insert_feed_widget(
                pill,
                kind="system",
                title=event.title,
                body=event.body,
            )
            self._refresh_telemetry()

    def _sync_feed_width(self) -> None:
        vp_w = self.scroll.viewport().width()
        if vp_w > 120:
            self.feed_container.setFixedWidth(vp_w - 2)

    def allow_close(self) -> None:
        """Allow the window to truly close during application shutdown."""
        self._force_quit = True

    def _apply_fullscreen_chrome(self, is_full: bool) -> None:
        if is_full:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            self.sidebar.setStyleSheet(
                """
                QFrame#sidebar {
                    background-color: rgba(11, 17, 32, 245);
                    border-top-left-radius: 0px;
                    border-bottom-left-radius: 0px;
                    border-right: 1px solid rgba(51, 65, 85, 130);
                }
                """
            )
            self.title_bar.setStyleSheet(
                """
                QFrame {
                    background-color: rgba(7, 11, 20, 215);
                    border-top-right-radius: 0px;
                    border-bottom: 1px solid rgba(51, 65, 85, 110);
                }
                """
            )
            self.btn_fullscreen.setText("❐")
            self.btn_fullscreen.setToolTip("Exit Full Screen (F11)")
        else:
            self._outer_layout.setContentsMargins(6, 6, 6, 6)
            self.sidebar.setStyleSheet(
                """
                QFrame#sidebar {
                    background-color: rgba(11, 17, 32, 245);
                    border-top-left-radius: 18px;
                    border-bottom-left-radius: 18px;
                    border-right: 1px solid rgba(51, 65, 85, 130);
                }
                """
            )
            self.title_bar.setStyleSheet(
                """
                QFrame {
                    background-color: rgba(7, 11, 20, 215);
                    border-top-right-radius: 18px;
                    border-bottom: 1px solid rgba(51, 65, 85, 110);
                }
                """
            )
            self.btn_fullscreen.setText("⛶")
            self.btn_fullscreen.setToolTip("Toggle Full Screen (F11)")
        self.update()

    def enter_fullscreen(self) -> None:
        """Switch to full-screen mode across the active monitor (idempotent)."""
        if not self._is_fullscreen:
            self._normal_geometry = self.geometry()
            self._is_fullscreen = True
            self._apply_fullscreen_chrome(True)
        self.showFullScreen()
        QTimer.singleShot(0, self._sync_feed_width)

    def toggle_fullscreen(self) -> bool:
        """Toggle between normal windowed mode and full screen (also bound to F11)."""
        if not self._is_fullscreen:
            self.enter_fullscreen()
        else:
            self._is_fullscreen = False
            self.showNormal()
            self._apply_fullscreen_chrome(False)
            if self._normal_geometry is not None:
                self.setGeometry(self._normal_geometry)
            QTimer.singleShot(0, self._sync_feed_width)
        return self._is_fullscreen

    def _hide_to_tray(self) -> None:
        self.hide()
        if self._on_hide_to_tray is not None:
            self._on_hide_to_tray()

    def closeEvent(self, event: object) -> None:
        if self._force_quit:
            super().closeEvent(event)  # type: ignore[arg-type]
            return
        # Keep NUVOS running in the background tray when the window is closed (e.g. Alt+F4 or X)
        event.ignore()  # type: ignore[attr-defined]
        self._hide_to_tray()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        QTimer.singleShot(0, self._sync_feed_width)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._sync_feed_width()

    def keyPressEvent(self, event: object) -> None:
        if event.key() == Qt.Key.Key_F11:  # type: ignore[attr-defined]
            self.toggle_fullscreen()
            event.accept()  # type: ignore[attr-defined]
            return
        if (
            event.key() == Qt.Key.Key_F  # type: ignore[attr-defined]
            and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)  # type: ignore[attr-defined]
        ):
            if self.search_bar.isVisible():
                self._close_search_bar()
            else:
                self.search_bar.setVisible(True)
                self.search_input.setFocus()
            event.accept()  # type: ignore[attr-defined]
            return
        super().keyPressEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: object) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        is_full = self._is_fullscreen or self.isFullScreen()
        if is_full:
            rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
            radius = 0.0
        else:
            rect = QRectF(6.0, 6.0, self.width() - 12.0, self.height() - 12.0)
            radius = 18.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        painter.fillPath(path, QColor(7, 11, 20, 246))
        c1_hex, _ = _STATE_PALETTE.get(self._current_state, ("#38BDF8", "#818CF8"))
        border_col = QColor(c1_hex)
        border_col.setAlpha(135)
        painter.setPen(QPen(border_col, 1.2))
        painter.drawPath(path)

    def mouseDoubleClickEvent(self, event: object) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if pos.y() <= 60:
                self._drag_offset = None
                self.toggle_fullscreen()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: object) -> None:
        if self._is_fullscreen or self.isFullScreen():
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if pos.y() <= 60:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()

    def mouseMoveEvent(self, event: object) -> None:
        if self._is_fullscreen or self.isFullScreen():
            return
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: object) -> None:
        self._drag_offset = None
