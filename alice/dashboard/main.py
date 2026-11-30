#!/usr/bin/env python3
"""ALICE's PySide6 desktop dashboard (premium redesign).

The functional behaviour of the original dashboard is preserved: the same
RuntimeWorker connection, the same single VoicePipeline, the same voice
start/stop/transcribe flow, settings save logic, tray behaviour and permission
confirmation dialog.  Only the presentation layer and a few UI-only signals
were added.
"""
from __future__ import annotations

import logging
import queue
import re
import shutil
import subprocess
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QPropertyAnimation, QSettings, QSize, Qt, QTimer, QThread, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFormLayout, QFrame, QGraphicsOpacityEffect, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea,
    QSlider, QSpinBox, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from alice.dashboard import theme
from alice.dashboard.components.icons import make_icon
from alice.dashboard.components.widgets import (
    AnimatedStack, Card, ChatView, Composer, InfoCard, MetricCard, NavButton, StatusChip,
    ThinkingIndicator, fade_in, muted_label,
)
from alice.dashboard.model_lifecycle import PowerState, match_shutdown_command
from alice.dashboard.orb_state import LABELS, OrbState
from alice.dashboard.runtime_worker import RuntimeWorker
from alice.dashboard.ui_controller import UIController
from alice.dashboard.widgets.animated_background import AnimatedBackground
from alice.dashboard.widgets.orb_overlay import OrbOverlay, OrbPreferences
from alice.voice.pipeline import VoicePipeline

logger = logging.getLogger(__name__)

PAGES = [("chat", "Chat", "chat"), ("computer", "Computer", "computer"),
         ("system", "System", "system"), ("settings", "Settings", "settings")]


class TranscriptionWorker(QThread):
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, pipeline: VoicePipeline, parent=None):
        super().__init__(parent)
        self.pipeline = pipeline

    def run(self) -> None:
        try:
            self.completed.emit(self.pipeline.recognize())
        except Exception as exc:
            self.failed.emit(str(exc))


class APIProbeWorker(QThread):
    """Test an OpenAI-compatible endpoint without blocking the dashboard."""

    result_ready = Signal(bool, str)

    def __init__(self, base_url: str, model: str, api_key: str, parent=None):
        super().__init__(parent)
        self.base_url = base_url
        self.model = model
        self.api_key = api_key

    def run(self) -> None:
        try:
            from alice.ai.openai_compatible_adapter import OpenAICompatibleAdapter
            models = OpenAICompatibleAdapter.probe_connection(
                self.base_url, self.model, self.api_key, timeout=30
            )
            self.result_ready.emit(
                True, f"Connected. Model '{self.model}' is available ({len(models)} model(s) listed)."
            )
        except Exception as exc:
            self.result_ready.emit(False, str(exc))
        finally:
            self.api_key = ""


class AudioAPIProbeWorker(QThread):
    """Probe the independent audio gateway without blocking the dashboard."""

    result_ready = Signal(bool, str)

    def __init__(self, base_url: str, api_key: str, timeout: int, parent=None):
        super().__init__(parent)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = max(5, min(30, int(timeout)))

    def run(self) -> None:
        try:
            import requests
            headers = {"Accept": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            response = requests.get(
                f"{self.base_url}/models", headers=headers, timeout=self.timeout
            )
            if not response.ok:
                detail = response.text[:250] or response.reason
                raise RuntimeError(f"HTTP {response.status_code}: {detail}")
            payload = response.json()
            models = payload.get("data", []) if isinstance(payload, dict) else []
            self.result_ready.emit(
                True, f"Audio gateway reachable; {len(models)} model(s) listed."
            )
        except Exception as exc:
            self.result_ready.emit(False, str(exc))
        finally:
            self.api_key = ""


class GpuSampler(QObject):
    """Real GPU numbers via nvidia-smi when present; otherwise honestly unavailable."""

    sampled = Signal(object)   # dict | None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._exe = shutil.which("nvidia-smi")
        self.available = self._exe is not None
        self._busy = False

    def request(self) -> None:
        if not self.available or self._busy:
            if not self.available:
                self.sampled.emit(None)
            return
        self._busy = True
        threading.Thread(target=self._run, daemon=True, name="ALICE-gpu").start()

    def _run(self) -> None:
        result = None
        try:
            out = subprocess.run(
                [self._exe, "--query-gpu=utilization.gpu,memory.used,memory.total,name",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if out.returncode == 0 and out.stdout.strip():
                util, used, total, name = [x.strip() for x in out.stdout.splitlines()[0].split(",", 3)]
                result = {"util": float(util), "mem_used": float(used), "mem_total": float(total), "name": name}
        except Exception as exc:
            logger.debug("GPU sample failed: %s", exc)
        finally:
            self._busy = False
        self.sampled.emit(result)


class Dashboard(QMainWindow):
    """Main desktop window. All long-running AI/audio work stays off the UI thread."""

    # UI-only signals consumed by UIController (real events, no polling)
    voice_recording_changed = Signal(bool)
    transcribing_changed = Signal(bool)
    speaking_changed = Signal(bool)
    partial_transcript = Signal(str)
    voice_interrupted = Signal()
    shutdown_command = Signal(bool)     # True = explicit model eject requested
    power_action = Signal(str)          # dashboard power buttons -> UIController.handle_action
    _speech_done = Signal()

    def __init__(self, config: Any, orb: Any = None,
                 runtime_worker: RuntimeWorker | None = None):
        super().__init__()
        self.config = config
        self.orb = orb                      # legacy Orb state object (kept for compatibility)
        self.runtime_worker = runtime_worker
        self.voice_pipeline = VoicePipeline(config)   # the ONE pipeline; the Orb reuses it
        self.voice_pipeline.set_partial_transcript_callback(self.partial_transcript.emit)
        self.voice_pipeline.set_interrupt_callback(self.voice_interrupted.emit)
        self._streaming_bubble = None
        self._streaming_answer = ""
        self._stream_tts_queue = None
        self._stream_tts_cancel = None
        self._stream_tts_thread = None
        self._stream_tts_buffer = ""
        self._stream_tts_active = False
        self._transcription_worker: TranscriptionWorker | None = None
        self._voice_recording = False
        self._auto_stop_timer = QTimer(self)
        self._auto_stop_timer.setInterval(100)
        self._auto_stop_timer.timeout.connect(self._check_voice_silence)
        self._really_exit = False
        self._lm_connected: bool | None = None
        self.voice_gate: Callable[[], bool] = lambda: True
        self.ui_settings = QSettings("ALICE", "UI")
        self.orb_prefs = OrbPreferences(defaults=getattr(config, "orb", None))
        self.setWindowIcon(make_icon("alice", theme.CYAN, 64))
        self.setWindowTitle("ALICE — Local Windows AI Assistant")
        self.resize(1180, 780)
        self.setMinimumSize(900, 620)
        self.gpu = GpuSampler(self)
        self.gpu.sampled.connect(self._on_gpu)
        self._setup_ui()
        self._create_tray()
        self._setup_orb()
        self._connect_runtime()
        self._fade_in()

    # ------------------------------------------------------------------ UI
    def _setup_ui(self) -> None:
        root = QWidget(); root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())

        main = QWidget()
        main_lay = QVBoxLayout(main); main_lay.setContentsMargins(0, 0, 0, 0); main_lay.setSpacing(0)
        self.background = AnimatedBackground(main)
        self.background.lower()
        main_lay.addWidget(self._build_topbar())
        self.stack = AnimatedStack()
        self.stack.addWidget(self._build_chat_page())
        self.stack.addWidget(self._build_computer_page())
        self.stack.addWidget(self._build_system_page())
        self.stack.addWidget(self._build_settings_page())
        main_lay.addWidget(self.stack, 1)
        outer.addWidget(main, 1)
        self._main = main
        main.installEventFilter(self)

        # Ctrl+Enter sends (the original placeholder promised this shortcut)
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self.chat_input, activated=self._send_message)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.show_page("chat"))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.show_page("computer"))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.show_page("system"))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.show_page("settings"))

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._update_status)
        self.timer.start(2500)

        self.setStyleSheet(theme.stylesheet())
        compact = self.ui_settings.value("sidebar_compact", False, type=bool)
        self._set_sidebar_compact(bool(compact))
        self.show_page("chat")
        self.chat_view.add_message(
            "alice", "Ready when you are. Choose an offline model or API provider in Settings, then send a request.")

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "_main", None) and ev.type() == ev.Type.Resize:
            self.background.setGeometry(self._main.rect())
        return super().eventFilter(obj, ev)

    # -- sidebar --
    def _build_sidebar(self) -> QFrame:
        self.sidebar = QFrame(); self.sidebar.setObjectName("sidebar")
        lay = QVBoxLayout(self.sidebar); lay.setContentsMargins(14, 20, 14, 16); lay.setSpacing(6)
        head = QHBoxLayout()
        self.brand = QLabel("ALICE"); self.brand.setObjectName("brand")
        self.brand_small = QLabel("A"); self.brand_small.setObjectName("brandSmall")
        self.brand_small.setAlignment(Qt.AlignCenter)
        head.addWidget(self.brand); head.addWidget(self.brand_small)
        lay.addLayout(head)
        self.tagline = QLabel("LOCAL INTELLIGENCE"); self.tagline.setObjectName("tagline")
        lay.addWidget(self.tagline); lay.addSpacing(18)

        self.nav_buttons: dict[str, NavButton] = {}
        for key, label, icon in PAGES:
            b = NavButton(icon, label)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            self.nav_buttons[key] = b; lay.addWidget(b)
        lay.addStretch(1)

        self.side_voice = StatusChip("Voice: idle", "muted")
        self.side_ai = StatusChip("AI: starting", "busy")
        lay.addWidget(self.side_voice); lay.addWidget(self.side_ai); lay.addSpacing(6)
        self.orb_toggle = QPushButton("  Show Orb"); self.orb_toggle.setIcon(make_icon("orb", theme.CYAN, 18))
        self.orb_toggle.setToolTip("Show or hide the floating ALICE Orb")
        self.orb_toggle.clicked.connect(self._toggle_orb_visibility)
        lay.addWidget(self.orb_toggle)
        self.collapse_button = QPushButton(); self.collapse_button.setObjectName("iconButton")
        self.collapse_button.setIcon(make_icon("chevron_left", theme.TEXT_MUTED, 18))
        self.collapse_button.setToolTip("Collapse sidebar")
        self.collapse_button.clicked.connect(lambda: self._set_sidebar_compact(not self._compact))
        lay.addWidget(self.collapse_button, 0, Qt.AlignHCenter)
        return self.sidebar

    def _set_sidebar_compact(self, compact: bool) -> None:
        self._compact = compact
        self.ui_settings.setValue("sidebar_compact", compact)
        width = 72 if compact else 220
        anim = QPropertyAnimation(self.sidebar, b"minimumWidth", self)
        anim2 = QPropertyAnimation(self.sidebar, b"maximumWidth", self)
        for a in (anim, anim2):
            a.setDuration(180); a.setEndValue(width)
            a.start(QPropertyAnimation.DeleteWhenStopped)
        self.brand.setVisible(not compact); self.tagline.setVisible(not compact)
        self.brand_small.setVisible(compact)
        for b in self.nav_buttons.values():
            b.set_compact(compact)
        self.side_voice.setVisible(not compact); self.side_ai.setVisible(not compact)
        self.orb_toggle.setText("" if compact else ("  Hide Orb" if self.orb_prefs.enabled else "  Show Orb"))
        self.collapse_button.setIcon(make_icon("chevron_right" if compact else "chevron_left", theme.TEXT_MUTED, 18))
        self.collapse_button.setToolTip("Expand sidebar" if compact else "Collapse sidebar")

    # -- top bar --
    def _build_topbar(self) -> QFrame:
        bar = QFrame(); bar.setObjectName("topbar")
        lay = QHBoxLayout(bar); lay.setContentsMargins(28, 14, 28, 14); lay.setSpacing(8)
        self.page_title = QLabel("Chat"); self.page_title.setObjectName("pageTitle")
        lay.addWidget(self.page_title); lay.addStretch(1)
        self.chip_alice = StatusChip("ALICE: Off", "muted")
        self.chip_lm = StatusChip("LM Studio: …", "busy", )
        self.chip_model = StatusChip(f"Model: {self.config.ai.model_name}", "muted")
        self.chip_mic = StatusChip("Mic: ready", "ok")
        for c in (self.chip_alice, self.chip_lm, self.chip_model, self.chip_mic):
            lay.addWidget(c)
        # original runtime text label retained (driven by RuntimeWorker.state_changed)
        self.status_label = QLabel("Starting local runtime…"); self.status_label.setObjectName("status")
        lay.addWidget(self.status_label)
        return bar

    # -- chat page --
    def _build_chat_page(self) -> QWidget:
        page = QWidget(); lay = QVBoxLayout(page); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        self.chat_view = ChatView()
        lay.addWidget(self.chat_view, 1)
        self.thinking = ThinkingIndicator()
        wrap = QHBoxLayout(); wrap.setContentsMargins(34, 0, 34, 0); wrap.addWidget(self.thinking)
        lay.addLayout(wrap)
        self.composer = Composer()
        self.chat_input = self.composer.input
        self.voice_button = self.composer.voice_button
        self.send_button = self.composer.send_button
        self.composer.voice_clicked.connect(self._toggle_voice)
        self.composer.send_requested.connect(self._send_message)
        crow = QVBoxLayout(); crow.setContentsMargins(28, 6, 28, 8)
        crow.addWidget(self.composer)
        opts = QHBoxLayout(); opts.setContentsMargins(6, 0, 6, 0)
        self.speak_replies = QCheckBox("Speak replies"); self.speak_replies.setChecked(False)
        opts.addWidget(self.speak_replies); opts.addStretch(1)
        crow.addLayout(opts)
        lay.addLayout(crow)
        return page

    # -- computer page --
    def _build_computer_page(self) -> QWidget:
        scroll, body = self._scroll_page()
        intro = muted_label(
            "ALICE controls your PC through chat or voice. These are the capabilities that exist today. "
            "Example buttons only fill the message box — nothing runs until you send it, and protected "
            "file changes always ask for your approval.")
        body.addWidget(intro)
        grid = QGridLayout(); grid.setSpacing(16); body.addLayout(grid)
        sections = [
            ("Application control", "Open, close and focus Windows apps; list what ALICE opened.",
             [("Open Notepad", "Open Notepad"), ("List running apps", "List the apps that are running")]),
            ("File operations", "Search enabled drives, read text files, create folders, write and move files. "
             "Overwrite, move and delete always require approval.",
             [("Search files", "Search my files for "), ("Create folder", "Create a folder called ")]),
            ("Browser automation", "Open a browser or search, extract page text, take screenshots, download files.",
             [("Web search", "Search the web for "), ("Page screenshot", "Take a screenshot of ")]),
            ("Keyboard and mouse", "Type text, keyboard shortcuts, mouse move/click/scroll, clipboard. "
             "An emergency stop halts all automation.",
             [("Copy selection", "Copy the selected text"), ("Emergency stop", "Emergency stop")]),
        ]
        for i, (title, desc, examples) in enumerate(sections):
            card = Card(title, desc)
            row = QHBoxLayout()
            for label, prompt in examples:
                b = QPushButton(label); b.setObjectName("secondaryButton")
                b.setToolTip("Fills the chat box; you still press Send")
                b.clicked.connect(lambda _=False, p=prompt: self._prefill_chat(p))
                row.addWidget(b)
            row.addStretch(1); card.body.addLayout(row)
            grid.addWidget(card, i // 2, i % 2)
        self.permissions_card = Card("Permissions and approval status",
                                     "Live from the Computer Access Manager. Change them in Settings.")
        self.permissions_grid = QGridLayout(); self.permissions_grid.setSpacing(8)
        self.permissions_card.body.addLayout(self.permissions_grid)
        self.drive_list_label = muted_label("Drive discovery is available on Windows.")
        self.permissions_card.add(self.drive_list_label)
        self.permissions_card.add(muted_label(
            "Safety: overwriting, moving, and deleting files always require explicit confirmation. "
            "Drive roots and critical Windows folders are protected. ALICE never elevates privileges."))
        body.addWidget(self.permissions_card)
        # retained attribute from the original dashboard
        from PySide6.QtWidgets import QListWidget
        self.app_list = QListWidget(); self.app_list.hide()
        body.addStretch(1)
        self._refresh_permissions()
        return scroll

    def _refresh_permissions(self) -> None:
        try:
            from alice.core.access_manager import ComputerAccessManager
            status = ComputerAccessManager(self.config).status()
        except Exception as exc:
            logger.info("Permission status unavailable: %s", exc)
            return
        while self.permissions_grid.count():
            item = self.permissions_grid.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        names = {"read_files": "Read files", "create_files_folders": "Create files/folders",
                 "edit_files": "Edit files", "move_and_organize": "Move/organize",
                 "control_applications": "Control apps", "delete_files": "Delete files",
                 "confirm_destructive_actions": "Confirm destructive actions"}
        for i, (key, on) in enumerate(status["permissions"].items()):
            destructive = key in ("delete_files", "move_and_organize", "edit_files")
            level = ("warn" if destructive else "ok") if on else "muted"
            chip = StatusChip(f"{names.get(key, key)}: {'Allowed' if on else 'Off'}", level)
            if key == "delete_files" and on:
                chip.set("Delete files: Allowed — always asks first", "error")
            self.permissions_grid.addWidget(chip, i // 2, i % 2)
        self.drive_list_label.setText(
            "Accessible drives: " + (", ".join(status["discovered_drives"]) or "none found"))

    def _prefill_chat(self, text: str) -> None:
        self.show_page("chat")
        self.chat_input.setPlainText(text)
        self.chat_input.setFocus()
        cursor = self.chat_input.textCursor(); cursor.movePosition(cursor.MoveOperation.End)
        self.chat_input.setTextCursor(cursor)

    # -- system page --
    def _build_system_page(self) -> QWidget:
        scroll, body = self._scroll_page()
        power = Card("ALICE power", "Load or unload the local model. Power Off never affects Windows.")
        prow = QHBoxLayout(); prow.setSpacing(8)
        self.power_buttons: dict[str, QPushButton] = {}
        for action, label, style in (("start", "Start ALICE", "primaryButton"),
                                     ("load_model", "Load Model", "secondaryButton"),
                                     ("stop_voice", "Stop Listening", ""),
                                     ("unload_model", "Unload Model", ""),
                                     ("power_off", "Power Off ALICE", "dangerButton"),
                                     ("exit", "Exit Application", "dangerButton")):
            b = QPushButton(label)
            if style: b.setObjectName(style)
            b.clicked.connect(lambda _=False, a=action: self.power_action.emit(a))
            self.power_buttons[action] = b; prow.addWidget(b)
        prow.addStretch(1)
        power.body.addLayout(prow)
        self.power_status = muted_label("")
        power.add(self.power_status)
        body.addWidget(power)
        grid = QGridLayout(); grid.setSpacing(16); body.addLayout(grid)
        self.cpu_card = MetricCard("CPU usage", theme.BLUE, spark=True)
        self.ram_card = MetricCard("Memory usage", theme.CYAN, spark=True)
        self.gpu_card = MetricCard("GPU usage", theme.VIOLET)
        self.vram_card = MetricCard("GPU memory", theme.VIOLET)
        self.model_card = InfoCard("Current AI model")
        self.runtime_card = InfoCard("AI runtime connection")
        self.mic_card = InfoCard("Microphone")
        self.voice_card = InfoCard("Voice engine")
        cards = [self.cpu_card, self.ram_card, self.gpu_card, self.vram_card,
                 self.model_card, self.runtime_card, self.mic_card, self.voice_card]
        for i, c in enumerate(cards):
            grid.addWidget(c, i // 2, i % 2)
        # original attribute names retained for compatibility
        self.cpu_label, self.ram_label = self.cpu_card.value_label, self.ram_card.value_label
        self.vram_label, self.monitor_bar = self.vram_card.value_label, self.ram_card.bar
        body.addStretch(1)
        return scroll

    # -- settings page --
    def _scroll_page(self):
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget(); host.setStyleSheet("background:transparent;")
        body = QVBoxLayout(host); body.setContentsMargins(28, 20, 28, 28); body.setSpacing(16)
        scroll.setWidget(host); scroll.viewport().setStyleSheet("background:transparent;")
        return scroll, body

    def _form_card(self, title: str, subtitle: str = "") -> tuple[Card, QFormLayout]:
        card = Card(title, subtitle)
        form = QFormLayout(); form.setSpacing(10); form.setLabelAlignment(Qt.AlignLeft)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        card.body.addLayout(form)
        return card, form

    def _build_settings_page(self) -> QWidget:
        scroll, body = self._scroll_page()
        body.addWidget(muted_label(
            "ALICE operates as your signed-in Windows user. It does not elevate privileges "
            "or bypass Windows security."))

        # LLM provider selection. The computer-control tool layer always runs locally.
        card, form = self._form_card(
            "AI Provider",
            "Choose where ALICE gets language-model responses. Windows actions still run locally in both modes."
        )
        self.ai_mode_combo = QComboBox()
        self.ai_mode_combo.addItem("Offline model · LM Studio", "offline")
        self.ai_mode_combo.addItem("API provider · OpenAI-compatible", "api")
        current_mode = str(getattr(self.config.ai, "provider_mode", "offline") or "offline").lower()
        self.ai_mode_combo.setCurrentIndex(max(0, self.ai_mode_combo.findData(current_mode)))
        form.addRow("Provider mode", self.ai_mode_combo)

        self.ai_url_edit = QLineEdit(str(self.config.ai.base_url))
        self.model_name_edit = QLineEdit(str(self.config.ai.model_name))
        self.model_name_edit.setPlaceholderText("Local LM Studio model key or display name")
        form.addRow("Local LM Studio URL", self.ai_url_edit)
        form.addRow("Local model", self.model_name_edit)

        self.api_preset_combo = QComboBox()
        self.api_preset_combo.addItem("FreeLLMAPI (local gateway)", "http://localhost:3001/v1")
        self.api_preset_combo.addItem("Custom OpenAI-compatible endpoint", "")
        self.api_preset_combo.addItem("Groq", "https://api.groq.com/openai/v1")
        self.api_preset_combo.addItem("Cerebras", "https://api.cerebras.ai/v1")
        self.api_preset_combo.addItem("Together AI", "https://api.together.xyz/v1")
        self.api_preset_combo.addItem("Fireworks AI", "https://api.fireworks.ai/inference/v1")
        self.api_base_url_edit = QLineEdit(str(getattr(self.config.ai, "api_base_url", "")))
        self.api_base_url_edit.setPlaceholderText("https://provider.example/v1")
        self.api_model_edit = QLineEdit(str(getattr(self.config.ai, "api_model", "")))
        self.api_model_edit.setPlaceholderText("auto or an exact model ID from FreeLLMAPI /v1/models")
        self.api_model_edit.setToolTip(
            "Enter the exact model ID returned by FreeLLMAPI's /v1/models endpoint."
        )
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText("Paste API key · leave blank to keep the saved key")
        self.api_clear_key_checkbox = QCheckBox("Clear the saved API key")
        self.api_tool_calls_checkbox = QCheckBox("Provider supports function/tool calling")
        self.api_tool_calls_checkbox.setChecked(bool(getattr(self.config.ai, "api_supports_tools", True)))
        self.api_timeout_spin = QSpinBox()
        self.api_timeout_spin.setRange(10, 300)
        self.api_timeout_spin.setValue(int(getattr(self.config.ai, "api_timeout", 45) or 45))
        self.api_test_button = QPushButton("Test API connection")
        self.api_test_button.setObjectName("secondaryButton")
        self.api_test_status = muted_label("Not tested yet.")
        self.api_preset_combo.currentIndexChanged.connect(self._apply_api_preset)
        self.api_test_button.clicked.connect(self._test_api_connection)
        form.addRow("API preset", self.api_preset_combo)
        form.addRow("API base URL", self.api_base_url_edit)
        form.addRow("API model ID", self.api_model_edit)
        form.addRow("API key", self.api_key_edit)
        form.addRow(self.api_clear_key_checkbox)
        form.addRow(self.api_tool_calls_checkbox)
        form.addRow("Request timeout (seconds)", self.api_timeout_spin)
        form.addRow(self.api_test_button)
        form.addRow(self.api_test_status)
        form.addRow(muted_label(
            "FreeLLMAPI runs locally at http://localhost:3001/v1 by default. Use its exact model ID. Free-tier models, quotas, "
            "and tool-calling support vary by provider and can change. The API key is encrypted with "
            "Windows DPAPI before it is saved. API mode sends conversation context and tool metadata/results "
            "to that provider; desktop actions themselves remain on this PC."
        ))
        body.addWidget(card)

        # Voice recognition + Silero VAD + microphone + wake word share the original widgets
        self.mute_checkbox = QCheckBox("Microphone muted")
        self.mute_checkbox.setChecked(bool(self.config.voice.mute))
        self.wakeword_checkbox = QCheckBox("Enable wake-word monitoring")
        self.wakeword_checkbox.setChecked(bool(self.config.voice.wake_word_enabled))
        self.wakeword_edit = QLineEdit(str(self.config.voice.wake_word))
        self.mic_device_combo = QComboBox()
        self.mic_device_combo.addItem("System default microphone", None)
        try:
            import sounddevice as sd
            for device_index, device in enumerate(sd.query_devices()):
                if int(device.get("max_input_channels", 0)) > 0:
                    self.mic_device_combo.addItem(str(device.get("name", device_index)), device_index)
        except Exception as exc:
            logger.info("Could not enumerate microphone devices: %s", exc)
        configured_device = self.config.voice.microphone_device
        selected_device = self.mic_device_combo.findData(configured_device)
        self.mic_device_combo.setCurrentIndex(max(0, selected_device))
        self.stt_model_combo = QComboBox()
        self.stt_model_combo.addItems(["tiny", "base", "small", "medium"])
        stt_index = self.stt_model_combo.findText(str(self.config.voice.stt_model))
        self.stt_model_combo.setCurrentIndex(stt_index if stt_index >= 0 else 2)

        self.vad_checkbox = QCheckBox("Use Silero VAD to detect speech and trim silence")
        self.vad_checkbox.setChecked(bool(getattr(self.config.voice, "voice_activity_detection", True)))
        self.vad_checkbox.setToolTip(
            "Silero VAD runs locally and sends speech-only chunks to Faster-Whisper. "
            "If the VAD model cannot load, ALICE falls back to Whisper's built-in VAD."
        )

        self.tts_language_combo = QComboBox()
        self.tts_language_combo.addItem("English (US)", "en-us")
        self.tts_language_combo.addItem("English (UK)", "en-gb")
        self.tts_language_combo.addItem("Hindi", "hi")
        language_index = self.tts_language_combo.findData(
            str(getattr(self.config.voice, "tts_language", "en-us"))
        )
        self.tts_language_combo.setCurrentIndex(language_index if language_index >= 0 else 0)

        self.tts_voice_combo = QComboBox()
        self._refresh_voice_choices()
        self.tts_language_combo.currentIndexChanged.connect(self._refresh_voice_choices)

        self.tts_rate_spin = QSpinBox()
        self.tts_rate_spin.setRange(80, 260)
        self.tts_rate_spin.setValue(int(self.config.voice.tts_rate))
        self.preview_voice_button = QPushButton("Preview selected voice")
        self.preview_voice_button.setObjectName("secondaryButton")
        self.preview_voice_button.clicked.connect(self._preview_selected_voice)
        self.voice_model_note = muted_label(
            "Kokoro neural voices are downloaded locally on first use (about 300 MB). "
            "Piper is the fallback when a Piper voice pack is installed; Windows SAPI is the final fallback."
        )
        self.wakeword_checkbox.setToolTip(
            "Wake-word monitoring requires a compatible local openWakeWord model. "
            "The OMEN key opens ALICE. The configured keyboard shortcut starts voice capture."
        )
        self.shortcut_edit = QLineEdit(str(self.config.omen.fallback_shortcut))

        card, form = self._form_card(
            "Voice Recognition",
            "Faster-Whisper is loaded only when the dedicated audio API is disabled, unconfigured, or unavailable."
        )
        form.addRow("Local speech recognition model", self.stt_model_combo)
        body.addWidget(card)
        card, form = self._form_card("Silero VAD")
        form.addRow(self.vad_checkbox); body.addWidget(card)
        card, form = self._form_card("Kokoro Voice")
        form.addRow("Spoken language", self.tts_language_combo)
        form.addRow("Kokoro voice", self.tts_voice_combo)
        form.addRow("Speech rate", self.tts_rate_spin)
        form.addRow(self.preview_voice_button)
        form.addRow(self.voice_model_note); body.addWidget(card)

        # Dedicated audio API configuration. This is deliberately independent
        # of the AI Provider card above (which configures chat/tool reasoning).
        card, form = self._form_card(
            "Audio API · Speech Recognition & Generation",
            "Separate from the main AI model. Configure an OpenAI-compatible audio gateway. "
            "If the gateway, model, network, or quota fails, ALICE uses local speech engines."
        )
        self.audio_api_enabled_checkbox = QCheckBox(
            "Use online audio APIs first; automatically fall back to local"
        )
        self.audio_api_enabled_checkbox.setChecked(
            bool(getattr(self.config.voice, "audio_api_enabled", True))
        )
        self.audio_api_base_url_edit = QLineEdit(
            str(getattr(self.config.voice, "audio_api_base_url", "http://localhost:3001/v1"))
        )
        self.audio_api_base_url_edit.setPlaceholderText("https://audio-provider.example/v1")
        self.audio_stt_model_edit = QLineEdit(
            str(getattr(self.config.voice, "audio_stt_model", ""))
        )
        self.audio_stt_model_edit.setPlaceholderText("Exact speech-to-text model ID")
        self.audio_stt_model_edit.setToolTip(
            "Must be supported by the provider's POST /audio/transcriptions route."
        )
        self.audio_tts_model_edit = QLineEdit(
            str(getattr(self.config.voice, "audio_tts_model", ""))
        )
        self.audio_tts_model_edit.setPlaceholderText("Exact text-to-speech model ID")
        self.audio_tts_model_edit.setToolTip(
            "Must be supported by the provider's POST /audio/speech route with WAV output."
        )
        self.audio_tts_voice_edit = QLineEdit(
            str(getattr(self.config.voice, "audio_tts_voice", ""))
        )
        self.audio_tts_voice_edit.setPlaceholderText("Provider voice ID (optional)")
        self.audio_api_key_edit = QLineEdit()
        self.audio_api_key_edit.setEchoMode(QLineEdit.Password)
        self.audio_api_key_edit.setPlaceholderText(
            "Audio API key · leave blank to keep the saved key"
        )
        self.audio_api_clear_key_checkbox = QCheckBox("Clear the saved audio API key")
        self.audio_api_timeout_spin = QSpinBox()
        self.audio_api_timeout_spin.setRange(5, 300)
        self.audio_api_timeout_spin.setValue(
            int(getattr(self.config.voice, "audio_api_timeout", 45) or 45)
        )
        self.audio_api_test_button = QPushButton("Test audio API gateway")
        self.audio_api_test_button.setObjectName("secondaryButton")
        self.audio_api_test_status = muted_label("Not tested yet.")
        self.audio_api_test_button.clicked.connect(self._test_audio_api_connection)
        form.addRow(self.audio_api_enabled_checkbox)
        form.addRow("Audio API base URL", self.audio_api_base_url_edit)
        form.addRow("STT model ID", self.audio_stt_model_edit)
        form.addRow("TTS model ID", self.audio_tts_model_edit)
        form.addRow("TTS voice ID", self.audio_tts_voice_edit)
        form.addRow("Audio API key", self.audio_api_key_edit)
        form.addRow(self.audio_api_clear_key_checkbox)
        form.addRow("Audio request timeout (seconds)", self.audio_api_timeout_spin)
        form.addRow(self.audio_api_test_button)
        form.addRow(self.audio_api_test_status)
        form.addRow(muted_label(
            "This adapter expects OpenAI-compatible /audio/transcriptions and /audio/speech endpoints. "
            "A model merely appearing in a model list does not guarantee these audio routes are supported. "
            "Gemini Live uses a stateful WebSocket session and needs a dedicated Live adapter or a gateway "
            "that translates it; it is not a drop-in file-transcription/TTS endpoint."
        ))
        body.addWidget(card)

        card, form = self._form_card("Microphone")
        form.addRow(self.mute_checkbox)
        form.addRow("Microphone", self.mic_device_combo); body.addWidget(card)
        card, form = self._form_card("Wake Word")
        form.addRow(self.wakeword_checkbox)
        form.addRow("Wake phrase", self.wakeword_edit)
        form.addRow("Voice activation shortcut", self.shortcut_edit); body.addWidget(card)

        # Local agent memory is explicit opt-in and can be disabled independently.
        card, form = self._form_card(
            "Agent Memory",
            "Save only facts or preferences you explicitly ask ALICE to remember. Stored locally under ALICE_HOME."
        )
        self.save_memory_checkbox = QCheckBox("Allow ALICE to save explicit, non-sensitive memories")
        self.save_memory_checkbox.setChecked(bool(getattr(self.config.privacy, "save_memory", True)))
        form.addRow(self.save_memory_checkbox)
        form.addRow(muted_label(
            "Passwords, API keys, tokens, one-time codes, and sensitive personal or financial details are rejected."
        ))
        body.addWidget(card)

        # Orb appearance
        card, form = self._form_card("Orb Appearance", "The floating ALICE Orb. Saved on this PC, applied instantly.")
        self.orb_enable_checkbox = QCheckBox("Enable Orb"); self.orb_enable_checkbox.setChecked(self.orb_prefs.enabled)
        self.orb_start_checkbox = QCheckBox("Show Orb when ALICE starts")
        self.orb_start_checkbox.setChecked(self.orb_prefs.start_with_alice)
        self.orb_unload_checkbox = QCheckBox("Unload the model when the Orb is hidden")
        self.orb_unload_checkbox.setChecked(self.ui_settings.value("unload_on_hide_v2", False, type=bool))
        self.orb_size_slider = self._slider(64, 240, self.orb_prefs.size)
        self.orb_opacity_slider = self._slider(30, 100, int(self.orb_prefs.opacity * 100))
        self.orb_intensity_slider = self._slider(0, 100, int(self.orb_prefs.intensity * 100))
        form.addRow(self.orb_enable_checkbox); form.addRow(self.orb_start_checkbox)
        form.addRow(self.orb_unload_checkbox)
        form.addRow("Orb size", self.orb_size_slider)
        form.addRow("Orb opacity", self.orb_opacity_slider)
        form.addRow("Animation intensity", self.orb_intensity_slider)
        self.bg_checkbox = QCheckBox("Animated background")
        self.bg_checkbox.setChecked(self.ui_settings.value("animated_bg", True, type=bool))
        self.bg_checkbox.toggled.connect(self.background.set_enabled)
        form.addRow(self.bg_checkbox)
        self.orb_size_slider.valueChanged.connect(self._apply_orb_prefs_live)
        self.orb_opacity_slider.valueChanged.connect(self._apply_orb_prefs_live)
        self.orb_intensity_slider.valueChanged.connect(self._apply_orb_prefs_live)
        self.orb_enable_checkbox.toggled.connect(self._on_orb_enabled_toggled)
        body.addWidget(card)

        # Startup / tray
        card, form = self._form_card("Windows Startup")
        self.startup_checkbox = QCheckBox("Start ALICE when I sign in")
        self.startup_checkbox.setChecked(bool(self.config.startup.start_with_windows))
        form.addRow(self.startup_checkbox)
        form.addRow(muted_label("Starting Windows or ALICE never loads the AI model by itself."))
        body.addWidget(card)
        card, form = self._form_card("System Tray")
        self.tray_checkbox = QCheckBox("Keep ALICE running in the system tray when the window is closed")
        self.tray_checkbox.setChecked(bool(self.config.startup.minimize_to_tray))
        form.addRow(self.tray_checkbox); body.addWidget(card)

        # Permissions
        card, form = self._form_card("Computer Permissions", "Computer Access Manager")
        access_fields = [
            ("search_all_drives", "Search all mounted drives"),
            ("allow_read_files", "Read accessible text files"),
            ("allow_create_files_folders", "Create files and folders"),
            ("allow_edit_files", "Edit existing files"),
            ("allow_move_files", "Move and organize files/folders"),
            ("allow_app_control", "Control applications and windows"),
            ("allow_delete_files", "Delete files and folders"),
        ]
        self.access_checkboxes = {}
        for field, label in access_fields:
            checkbox = QCheckBox(label)
            checkbox.setChecked(bool(getattr(self.config.automation, field, True)))
            self.access_checkboxes[field] = checkbox
            form.addRow(checkbox)
        form.addRow(muted_label(
            "Safety: overwriting, moving, and deleting files always require explicit confirmation. "
            "Drive roots and critical Windows folders are protected."))
        body.addWidget(card)

        # Developer-only voice diagnostics are opt-in and hidden by default.
        debug_toggle_card, debug_toggle_form = self._form_card(
            "Developer tools", "Optional troubleshooting for voice application commands."
        )
        self.voice_debug_toggle = QCheckBox("Show developer voice-command diagnostics")
        self.voice_debug_toggle.setChecked(
            self.ui_settings.value("voice_debug_enabled", False, type=bool)
        )
        self.voice_debug_toggle.toggled.connect(self._set_voice_debug_enabled)
        debug_toggle_form.addRow(self.voice_debug_toggle)
        body.addWidget(debug_toggle_card)

        self.voice_debug_card, debug_form = self._form_card(
            "Latest voice command trace",
            "Original and corrected speech, intent, matched app, confidence, and result."
        )
        self.voice_debug_output = QLabel("No voice command has been processed yet.")
        self.voice_debug_output.setWordWrap(True)
        self.voice_debug_output.setTextInteractionFlags(Qt.TextSelectableByMouse)
        debug_form.addRow(self.voice_debug_output)
        body.addWidget(self.voice_debug_card)
        self.voice_debug_card.setVisible(self.voice_debug_toggle.isChecked())

        save_button = QPushButton("Save settings"); save_button.setObjectName("primaryButton")
        save_button.setFixedHeight(42)
        save_button.clicked.connect(self._save_settings)
        body.addWidget(save_button)
        body.addStretch(1)
        return scroll

    def _apply_api_preset(self, index: int = -1) -> None:
        endpoint = str(self.api_preset_combo.currentData() or "").strip()
        if endpoint:
            self.api_base_url_edit.setText(endpoint)
            if "localhost:3001/v1" in endpoint and not self.api_model_edit.text().strip():
                self.api_model_edit.setText("auto")

    def _test_api_connection(self) -> None:
        base_url = self.api_base_url_edit.text().strip().rstrip("/")
        model = self.api_model_edit.text().strip()
        if not base_url or not model:
            self.api_test_status.setText("Enter an API base URL and exact model ID first.")
            return
        try:
            from alice.ai.secret_store import unprotect_secret
            if self.api_clear_key_checkbox.isChecked():
                api_key = ""
            elif self.api_key_edit.text().strip():
                api_key = self.api_key_edit.text().strip()
            else:
                api_key = unprotect_secret(getattr(self.config.ai, "api_key_protected", "") or "")
        except Exception as exc:
            self.api_test_status.setText(str(exc))
            return
        self.api_test_button.setEnabled(False)
        self.api_test_status.setText("Testing API connection…")
        self._api_probe_worker = APIProbeWorker(base_url, model, api_key, self)
        self._api_probe_worker.result_ready.connect(self._on_api_probe_result)
        self._api_probe_worker.finished.connect(lambda: self.api_test_button.setEnabled(True))
        self._api_probe_worker.start()

    def _on_api_probe_result(self, success: bool, detail: str) -> None:
        self.api_test_status.setText(("✓ " if success else "Connection failed: ") + detail)

    def _test_audio_api_connection(self) -> None:
        base_url = self.audio_api_base_url_edit.text().strip().rstrip("/")
        if not base_url:
            self.audio_api_test_status.setText("Enter an audio API base URL first.")
            return
        try:
            from alice.ai.secret_store import unprotect_secret
            if self.audio_api_clear_key_checkbox.isChecked():
                api_key = ""
            elif self.audio_api_key_edit.text().strip():
                api_key = self.audio_api_key_edit.text().strip()
            else:
                api_key = unprotect_secret(
                    getattr(self.config.voice, "audio_api_key_protected", "") or ""
                )
        except Exception as exc:
            self.audio_api_test_status.setText(str(exc))
            return
        self.audio_api_test_button.setEnabled(False)
        self.audio_api_test_status.setText("Testing audio API gateway…")
        self._audio_api_probe_worker = AudioAPIProbeWorker(
            base_url, api_key, self.audio_api_timeout_spin.value(), self
        )
        self._audio_api_probe_worker.result_ready.connect(
            lambda success, detail: self.audio_api_test_status.setText(
                ("✓ " if success else "Connection failed: ") + detail
            )
        )
        self._audio_api_probe_worker.finished.connect(
            lambda: self.audio_api_test_button.setEnabled(True)
        )
        self._audio_api_probe_worker.start()

    def _set_voice_debug_enabled(self, enabled: bool) -> None:
        """Persist the opt-in developer trace visibility preference."""
        self.ui_settings.setValue("voice_debug_enabled", bool(enabled))
        if hasattr(self, "voice_debug_card"):
            self.voice_debug_card.setVisible(bool(enabled))

    def _on_voice_diagnostics(self, payload: object) -> None:
        """Display the latest voice-interpretation trace only when opted in."""
        if not isinstance(payload, dict) or not hasattr(self, "voice_debug_output"):
            return
        fields = (
            ("Original transcript", "original_transcript"),
            ("Corrected transcript", "corrected_transcript"),
            ("Detected intent", "intent"),
            ("Extracted application", "extracted_application"),
            ("Matched installed application", "matched_application"),
            ("Match method", "match_method"),
            ("Confidence", "confidence"),
            ("Execution result", "execution_result"),
        )
        lines = []
        for label, key in fields:
            value = payload.get(key, "")
            if value is None:
                value = ""
            lines.append(f"{label}: {value}")
        self.voice_debug_output.setText("\n".join(lines))

    @staticmethod
    def _slider(lo: int, hi: int, value: int) -> QSlider:
        s = QSlider(Qt.Horizontal); s.setRange(lo, hi); s.setValue(value); s.setMinimumWidth(180)
        return s

    # ------------------------------------------------------------ orb glue
    def _setup_orb(self) -> None:
        self.orb_overlay = OrbOverlay(self.orb_prefs)
        self.orb_overlay.open_dashboard.connect(self.show_dashboard)
        self.ui_controller = UIController(
            self, self.orb_overlay, self.runtime_worker, self.voice_pipeline, self.config, parent=self)
        self.ui_controller.state_changed.connect(self._on_orb_state)
        self.ui_controller.power_changed.connect(self._on_power_for_ui)
        self.orb_overlay.hidden.connect(self.ui_controller.on_orb_hidden)

    def start_orb_if_enabled(self) -> None:
        """Launch the Orb at startup and load the model only when that Orb launches."""
        if self.orb_prefs.enabled and self.orb_prefs.start_with_alice:
            self.orb_overlay.show_orb()
            self._sync_orb_button()
            self.ui_controller.start_alice()

    def _toggle_orb_visibility(self) -> None:
        if self.orb_overlay.isVisible():
            self.orb_overlay.hide_orb()
        else:
            self.orb_overlay.show_orb()
            self.ui_controller.start_alice()
        self._sync_orb_button()

    def _sync_orb_button(self) -> None:
        if not getattr(self, "_compact", False):
            self.orb_toggle.setText("  Hide Orb" if self.orb_overlay.isVisible() else "  Show Orb")

    def _on_orb_enabled_toggled(self, on: bool) -> None:
        if on:
            self.orb_overlay.show_orb()
            self.ui_controller.start_alice()
        else:
            self.orb_overlay.hide_orb()
        self._sync_orb_button()

    def _apply_orb_prefs_live(self, *_a) -> None:
        self.orb_prefs.size = self.orb_size_slider.value()
        self.orb_prefs.opacity = self.orb_opacity_slider.value() / 100
        self.orb_prefs.intensity = self.orb_intensity_slider.value() / 100
        self.orb_overlay.apply_preferences()

    def unload_on_orb_hide(self) -> bool:
        return self.orb_unload_checkbox.isChecked()

    def _on_orb_state(self, state: OrbState) -> None:
        busy = state in (OrbState.STARTING, OrbState.LOADING_MODEL, OrbState.THINKING,
                         OrbState.STOPPING, OrbState.EJECTING)
        level = {OrbState.ERROR: "error", OrbState.OFF: "muted", OrbState.READY: "ok",
                 OrbState.SUCCESS: "ok", OrbState.LISTENING: "busy", OrbState.SPEAKING: "busy"}.get(state, "busy")
        self.chip_alice.set(f"ALICE: {LABELS[state]}", level, pulse=busy)
        self.side_ai.set(f"AI: {LABELS[state]}", level, pulse=busy)
        self.side_voice.set("Voice: listening" if state == OrbState.LISTENING else
                            ("Voice: speaking" if state == OrbState.SPEAKING else "Voice: idle"),
                            "busy" if state in (OrbState.LISTENING, OrbState.SPEAKING) else "muted")
        if state == OrbState.THINKING:
            self.thinking.start("ALICE is thinking…")
        elif state in (OrbState.STARTING, OrbState.LOADING_MODEL):
            self.thinking.start("Loading the model…" if state == OrbState.LOADING_MODEL else "Connecting to LM Studio…")
        elif state == OrbState.EJECTING:
            self.thinking.start("Unloading the model…")
        else:
            self.thinking.stop()
        self._update_mic_chip()

    def _on_power_for_ui(self, power: PowerState, detail: str) -> None:
        self.power_status.setText(f"{power.value.replace('_', ' ').title()}" + (f" — {detail}" if detail else ""))
        busy = power in (PowerState.STARTING, PowerState.LOADING_MODEL, PowerState.STOPPING, PowerState.EJECTING)
        on = power == PowerState.READY
        self.power_buttons["start"].setEnabled(not busy and not on)
        self.power_buttons["load_model"].setEnabled(not busy and not on)
        self.power_buttons["unload_model"].setEnabled(not busy and on)
        self.power_buttons["power_off"].setEnabled(not busy and on)
        lifecycle = self.ui_controller.lifecycle
        if power == PowerState.READY and lifecycle and lifecycle.model_id:
            self.chip_model.set(f"Model: {lifecycle.model_id}", "ok")
        elif power == PowerState.OFF:
            provider_mode = str(getattr(self.config.ai, "provider_mode", "offline")).lower()
            configured_model = getattr(self.config.ai, "api_model", "") if provider_mode == "api" else self.config.ai.model_name
            self.chip_model.set(f"Model: {configured_model or 'not configured'} (not loaded)", "muted")
        elif power == PowerState.ERROR:
            self._append_chat("error", detail)

    def _update_mic_chip(self) -> None:
        if self.mute_checkbox.isChecked():
            self.chip_mic.set("Mic: muted", "warn")
        elif self._voice_recording:
            self.chip_mic.set("Mic: recording", "error", pulse=True)
        else:
            self.chip_mic.set("Mic: ready", "ok")

    # --------------------------------------------------------- public API
    def show_page(self, key: str) -> None:
        keys = [k for k, _, _ in PAGES]
        index = keys.index(key) if key in keys else 0
        self.stack.set_page(index)
        self.page_title.setText(PAGES[index][1])
        for k, b in self.nav_buttons.items():
            b.setChecked(k == keys[index])
        if keys[index] == "computer":
            self._refresh_permissions()
        if keys[index] == "system":
            self._update_status()

    def show_dashboard(self) -> None:
        self.showNormal(); self.raise_(); self.activateWindow()

    def toggle_voice(self) -> None:
        self._toggle_voice()

    def stop_voice(self) -> None:
        if self._voice_recording:
            self._toggle_voice()

    def force_stop_voice(self) -> None:
        """Stop an active recording without transcribing (used by Power Off)."""
        self._auto_stop_timer.stop()
        if self._voice_recording:
            try:
                self.voice_pipeline.stop_listening()
            except Exception:
                logger.exception("Could not stop microphone")
            self._voice_recording = False
            self.voice_recording_changed.emit(False)
            self.composer.set_recording(False)
            self._update_mic_chip()
        self.voice_pipeline.stop_speaking()

    def exit_application(self) -> None:
        self._exit_application()

    # -------------------------------------------------------- chat helpers
    def _append_chat(self, role: str, text: str) -> None:
        self.chat_view.add_message(role, text)

    # ------------------------------------------------- preserved behaviour
    def _refresh_voice_choices(self, *_args) -> None:
        """Keep Kokoro voice choices compatible with the selected language."""
        language = str(self.tts_language_combo.currentData() or "en-us")
        voice_options = {
            "en-us": [
                ("Heart — Female", "af_heart"),
                ("Bella — Female", "af_bella"),
                ("Nicole — Female", "af_nicole"),
                ("Sarah — Female", "af_sarah"),
                ("Michael — Male", "am_michael"),
                ("Fenrir — Male", "am_fenrir"),
            ],
            "en-gb": [
                ("Emma — Female", "bf_emma"),
                ("Fable — Male", "bm_fable"),
            ],
            "hi": [
                ("Alpha — Female", "hf_alpha"),
                ("Beta — Female", "hf_beta"),
            ],
        }
        configured = str(getattr(self.config.voice, "tts_voice", "af_heart") or "af_heart")
        options = voice_options.get(language, voice_options["en-us"])
        self.tts_voice_combo.blockSignals(True)
        self.tts_voice_combo.clear()
        selected_index = 0
        for index, (label, voice_id) in enumerate(options):
            self.tts_voice_combo.addItem(label, voice_id)
            if voice_id == configured:
                selected_index = index
        self.tts_voice_combo.setCurrentIndex(selected_index)
        self.tts_voice_combo.blockSignals(False)

    def _speak_async(self, text: str, name: str = "ALICE-Speech") -> None:
        """Speak on a worker thread through the existing pipeline; report real start/end."""
        if self._stream_tts_thread is not None and self._stream_tts_thread.is_alive():
            self._cancel_streamed_speech()
        self.speaking_changed.emit(True)

        def run() -> None:
            try:
                self._suspend_wake_word_for_speech()
                self.voice_pipeline.speak(text)
            finally:
                self._speech_done.emit()
        threading.Thread(target=run, name=name, daemon=True).start()

    def _preview_selected_voice(self) -> None:
        """Preview the currently configured primary TTS path without blocking the UI."""
        self.config.voice.tts_engine = "kokoro"
        self.config.voice.tts_language = str(self.tts_language_combo.currentData() or "en-us")
        self.config.voice.tts_voice = str(self.tts_voice_combo.currentData() or "af_heart")
        self.config.voice.tts_rate = self.tts_rate_spin.value()
        preview_text = (
            "नमस्ते। मैं ALICE हूँ। यह चुनी हुई आवाज़ का परीक्षण है।"
            if self.config.voice.tts_language == "hi"
            else "Hello. I am ALICE. This is a preview of the selected neural voice."
        )
        self._speak_async(preview_text, "ALICE-VoicePreview")

    def _fade_in(self) -> None:
        effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)
        self._fade_animation = QPropertyAnimation(effect, b"opacity", self)
        self._fade_animation.setDuration(260)
        self._fade_animation.setStartValue(0.65)
        self._fade_animation.setEndValue(1.0)
        self._fade_animation.finished.connect(lambda: self.setGraphicsEffect(None))
        self._fade_animation.start()

    def _connect_runtime(self) -> None:
        self._speech_done.connect(self._on_speech_finished)
        if not self.runtime_worker:
            self.status_label.setText("Runtime not attached")
            self.chip_lm.set("LM Studio: not attached", "error")
            return
        self.runtime_worker.ready.connect(self._on_runtime_ready)
        self.runtime_worker.response.connect(self._on_response)
        self.runtime_worker.response_delta.connect(self._on_response_delta)
        self.partial_transcript.connect(self._on_partial_transcript)
        self.voice_interrupted.connect(self._on_voice_interrupted)
        self.runtime_worker.error.connect(self._on_runtime_error)
        self.runtime_worker.state_changed.connect(self.status_label.setText)
        self.runtime_worker.confirmation_requested.connect(self._show_confirmation)
        # Test doubles and older embedders may not expose the optional developer
        # trace signal; the core runtime always does.
        if hasattr(self.runtime_worker, "voice_diagnostics"):
            self.runtime_worker.voice_diagnostics.connect(self._on_voice_diagnostics)
        self.runtime_worker.hotkey_activated.connect(self._activate_voice)
        if hasattr(self.runtime_worker, "omen_key_activated"):
            self.runtime_worker.omen_key_activated.connect(self._on_omen_key_activated)
        if hasattr(self.runtime_worker, "wake_transcript"):
            self.runtime_worker.wake_transcript.connect(self._on_wake_word_transcript)
        self.runtime_worker.wake_word_paused.connect(self._begin_voice_recording)

    def _on_runtime_ready(self, connected: bool, detail: str) -> None:
        self._lm_connected = bool(connected)
        provider_name = "API provider" if str(getattr(self.config.ai, "provider_mode", "offline")).lower() == "api" else "LM Studio"
        self.status_label.setText("Connected" if connected else f"Offline — {provider_name}")
        self.chip_lm.set(f"{provider_name}: connected" if connected else f"{provider_name}: offline",
                         "ok" if connected else "error")
        self.side_ai.set("AI: connected" if connected else "AI: offline", "ok" if connected else "error")
        self._append_chat("alice", detail)

    def _send_message(self, voice_input: bool = False) -> None:
        message = self.chat_input.toPlainText().strip()
        if not message:
            return
        if not self.runtime_worker:
            self._on_runtime_error("AI runtime is not available.")
            return
        self._append_chat("user", message)
        self.chat_input.clear()
        self.send_button.setEnabled(False)
        self.composer.set_status("ALICE is working on it…")
        if voice_input and hasattr(self.runtime_worker, "send_voice_message"):
            self.runtime_worker.send_voice_message(message)
        else:
            self.runtime_worker.send_message(message)

    def _on_partial_transcript(self, text: str) -> None:
        """Show revisable Whisper hypotheses while the microphone is active."""
        if self._voice_recording and text.strip():
            self.chat_input.setPlainText(text.strip())

    def _on_voice_interrupted(self) -> None:
        """Reflect automatic barge-in after the audio pipeline opens the mic."""
        self._cancel_streamed_speech()
        if self.runtime_worker and hasattr(self.runtime_worker, "cancel_current_response"):
            self.runtime_worker.cancel_current_response()
        if not self.voice_gate():
            self.voice_pipeline.stop_listening()
            return
        self._voice_recording = True
        self.voice_recording_changed.emit(True)
        timeout_seconds = max(
            1.0, float(getattr(self.config.voice, "auto_stop_silence_ms", 2500)) / 1000.0
        )
        self.composer.set_recording(
            True, f"Listening — automatically sends after {timeout_seconds:.1f}s of silence"
        )
        self.status_label.setText("Listening…")
        self._auto_stop_timer.start()
        self._update_mic_chip()

    def _on_speech_finished(self) -> None:
        self.speaking_changed.emit(False)
        if self.runtime_worker and self.voice_gate() and not self._voice_recording:
            self.runtime_worker.resume_wake_word()

    def _suspend_wake_word_for_speech(self) -> None:
        if not self.runtime_worker or not hasattr(self.runtime_worker, "suspend_wake_word"):
            return
        try:
            future = self.runtime_worker.suspend_wake_word()
            if future is not None:
                future.result(timeout=18)
        except Exception:
            logger.warning("Could not fully pause wake-word capture before TTS", exc_info=True)

    def _start_streamed_speech(self) -> None:
        if self._stream_tts_active:
            return
        if self._stream_tts_thread is not None and self._stream_tts_thread.is_alive():
            self._cancel_streamed_speech()
            self.voice_pipeline.stop_speaking()
        self._stream_tts_queue = queue.Queue()
        self._stream_tts_cancel = threading.Event()
        self._stream_tts_buffer = ""
        self._stream_tts_active = True
        self.speaking_changed.emit(True)

        def run() -> None:
            try:
                self._suspend_wake_word_for_speech()
                if not self._stream_tts_cancel.is_set():
                    self.voice_pipeline.speak_stream(
                        self._stream_tts_queue, self._stream_tts_cancel
                    )
            finally:
                self._speech_done.emit()

        self._stream_tts_thread = threading.Thread(
            target=run, name="ALICE-StreamingSpeech", daemon=True
        )
        self._stream_tts_thread.start()

    def _queue_streamed_speech_delta(self, delta: str) -> None:
        if not self.speak_replies.isChecked():
            return
        self._start_streamed_speech()
        self._stream_tts_buffer += delta
        parts = re.split(r"(?<=[.!?])\s+", self._stream_tts_buffer)
        if len(parts) > 1:
            for sentence in parts[:-1]:
                sentence = sentence.strip()
                if sentence and self._stream_tts_queue is not None:
                    self._stream_tts_queue.put(sentence)
            self._stream_tts_buffer = parts[-1]

    def _finish_streamed_speech(self) -> None:
        if not self._stream_tts_active:
            return
        remainder = self._stream_tts_buffer.strip()
        if remainder and self._stream_tts_queue is not None:
            self._stream_tts_queue.put(remainder)
        if self._stream_tts_queue is not None:
            self._stream_tts_queue.put(None)
        self._stream_tts_active = False
        self._stream_tts_buffer = ""

    def _cancel_streamed_speech(self) -> None:
        if self._stream_tts_cancel is not None:
            self._stream_tts_cancel.set()
        if self._stream_tts_queue is not None:
            try:
                while True:
                    self._stream_tts_queue.get_nowait()
            except queue.Empty:
                pass
            self._stream_tts_queue.put(None)
        self._stream_tts_active = False
        self._stream_tts_buffer = ""
        if self.voice_pipeline.speaking:
            self.voice_pipeline.stop_speaking()

    def _on_response_delta(self, delta: str) -> None:
        """Render streamed answer tokens in a single live-updating chat bubble."""
        if not delta:
            return
        if self._streaming_bubble is None:
            self._streaming_answer = ""
            self._streaming_bubble = self.chat_view.add_message("alice", "")
        self._streaming_answer += delta
        self._streaming_bubble.view.setMarkdown(self._streaming_answer)
        self._streaming_bubble._fit()
        self._queue_streamed_speech_delta(delta)

    def _on_response(self, answer: str) -> None:
        had_streamed_speech = self._stream_tts_active
        if self._streaming_bubble is not None:
            self._streaming_bubble.view.setMarkdown(answer)
            self._streaming_bubble._fit()
            self._streaming_bubble = None
            self._streaming_answer = ""
        else:
            self._append_chat("alice", answer)
        self._finish_streamed_speech()
        self.send_button.setEnabled(True)
        self.composer.set_status("")
        self.status_label.setText("Connected")
        if self.speak_replies.isChecked() and not had_streamed_speech:
            self._speak_async(answer)

    def _on_runtime_error(self, message: str) -> None:
        self._cancel_streamed_speech()
        if self._streaming_bubble is not None:
            self._streaming_bubble.view.setMarkdown(self._streaming_answer or "Response interrupted.")
            self._streaming_bubble._fit()
            self._streaming_bubble = None
            self._streaming_answer = ""
        self._append_chat("error", message)
        self.send_button.setEnabled(True)
        self.composer.set_status("")
        self.status_label.setText("Needs attention")

    def _show_confirmation(self, message: str, payload: object) -> None:
        approved = QMessageBox.question(
            self, "ALICE permission request", message,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) == QMessageBox.Yes
        payload["approved"] = approved
        payload["event"].set()

    def _on_wake_word_transcript(self, text: str) -> None:
        """Process words spoken after the wake phrase in that same utterance."""
        if not self.voice_gate():
            return
        command = match_shutdown_command(text)
        self._on_transcription(text)
        # A power-off command must leave wake listening stopped. Ordinary
        # commands re-arm it so the existing always-available workflow remains.
        if command is None and self.runtime_worker and self.voice_gate():
            self.runtime_worker.resume_wake_word()

    def _on_omen_key_activated(self) -> None:
        """Bring the existing background ALICE instance to the foreground."""
        self.show_dashboard()

    def _activate_voice(self) -> None:
        if not self.voice_gate():
            return   # ALICE was powered off: hotkey/wake word must not start the mic
        if not self._voice_recording:
            self._toggle_voice()

    def _toggle_voice(self) -> None:
        if not self._voice_recording:
            if self.runtime_worker and self.runtime_worker.wake_word_enabled:
                self.voice_button.setEnabled(False)
                self.composer.set_status("Preparing microphone…", theme.TEXT_MUTED)
                self.runtime_worker.pause_wake_word()
            else:
                self._begin_voice_recording()
            return
        self._stop_voice_recording(automatic=False)

    def _check_voice_silence(self) -> None:
        """Automatically stop after the configured quiet period following speech."""
        if not self._voice_recording or not self.voice_pipeline.listening:
            self._auto_stop_timer.stop()
            return
        try:
            silence_ms = self.voice_pipeline.get_silence_duration_ms()
        except Exception:
            logger.exception("Could not read microphone silence activity")
            return
        timeout_ms = max(1000, int(getattr(self.config.voice, "auto_stop_silence_ms", 2500)))
        if silence_ms is not None and silence_ms >= timeout_ms:
            self._stop_voice_recording(automatic=True)

    def _stop_voice_recording(self, *, automatic: bool) -> None:
        """Shared manual/automatic stop path: retain audio, transcribe, then submit."""
        if not self._voice_recording:
            return
        self._auto_stop_timer.stop()
        try:
            self.voice_pipeline.stop_listening()
            self._voice_recording = False
            self.voice_recording_changed.emit(False)
            self.voice_button.setEnabled(False)
            message = "Silence detected — transcribing…" if automatic else "Transcribing…"
            self.composer.set_recording(False, message)
            self.transcribing_changed.emit(True)
            self._transcription_worker = TranscriptionWorker(self.voice_pipeline, self)
            self._transcription_worker.completed.connect(self._on_transcription)
            self._transcription_worker.failed.connect(self._on_transcription_error)
            self._transcription_worker.finished.connect(self._on_transcription_finished)
            self._transcription_worker.start()
        except Exception as exc:
            self._voice_recording = False
            self.voice_recording_changed.emit(False)
            self.composer.set_recording(False)
            self.voice_button.setEnabled(True)
            if self.runtime_worker and self.voice_gate():
                self.runtime_worker.resume_wake_word()
            self._on_runtime_error(f"Could not stop microphone: {exc}")

    def _begin_voice_recording(self) -> None:
        self.voice_button.setEnabled(True)
        try:
            if self.mute_checkbox.isChecked():
                raise RuntimeError("Unmute the microphone in Settings before recording.")
            self.voice_pipeline.start_listening()
            self._voice_recording = True
            timeout_seconds = max(1.0, float(getattr(self.config.voice, "auto_stop_silence_ms", 2500)) / 1000.0)
            self.composer.set_recording(
                True, f"● Recording — automatically sends after {timeout_seconds:.1f}s of silence"
            )
            self.status_label.setText("Listening…")
            self.voice_recording_changed.emit(True)
            self._auto_stop_timer.start()
            self._update_mic_chip()
        except Exception as exc:
            self.composer.set_recording(False)
            if self.runtime_worker:
                self.runtime_worker.resume_wake_word()
            self._on_runtime_error(f"Could not start microphone: {exc}")

    def _on_transcription_finished(self) -> None:
        self.voice_button.setEnabled(True)
        self.transcribing_changed.emit(False)
        if self.runtime_worker and self.voice_gate():
            self.runtime_worker.resume_wake_word()

    def _on_transcription(self, text: str) -> None:
        self.composer.set_recording(False)
        self._update_mic_chip()
        if not text.strip():
            self._on_runtime_error("No speech was recognized. Please try again.")
            return
        command = match_shutdown_command(text)
        if command is not None:
            # Voice power commands act on ALICE only; they never touch Windows.
            self._append_chat("user", text.strip())
            self._append_chat("alice", "Shutting down ALICE." if not command["eject"]
                              else "Unloading the model and shutting down ALICE.")
            self.shutdown_command.emit(bool(command["eject"]))
            return
        self.chat_input.setPlainText(text.strip())
        self._send_message(voice_input=True)

    def _on_transcription_error(self, error: str) -> None:
        self.composer.set_recording(False)
        self._on_runtime_error(f"Speech recognition failed: {error}")

    def _save_settings(self) -> None:
        try:
            for field, checkbox in self.access_checkboxes.items():
                setattr(self.config.automation, field, checkbox.isChecked())
            self.config.automation.require_confirmation_for_destructive = True
            self.config.voice.mute = self.mute_checkbox.isChecked()
            self.config.voice.wake_word_enabled = self.wakeword_checkbox.isChecked()
            self.config.voice.wake_word = self.wakeword_edit.text().strip() or "alice"
            self.config.voice.microphone_device = self.mic_device_combo.currentData()
            self.config.voice.stt_model = self.stt_model_combo.currentText()
            self.config.voice.voice_activity_detection = self.vad_checkbox.isChecked()
            self.config.voice.tts_engine = "kokoro"
            self.config.voice.tts_language = str(self.tts_language_combo.currentData() or "en-us")
            self.config.voice.tts_voice = str(self.tts_voice_combo.currentData() or "af_heart")
            self.config.voice.tts_rate = self.tts_rate_spin.value()
            self.config.voice.audio_api_enabled = self.audio_api_enabled_checkbox.isChecked()
            self.config.voice.audio_api_base_url = self.audio_api_base_url_edit.text().strip().rstrip("/")
            self.config.voice.audio_stt_model = self.audio_stt_model_edit.text().strip()
            self.config.voice.audio_tts_model = self.audio_tts_model_edit.text().strip()
            self.config.voice.audio_tts_voice = self.audio_tts_voice_edit.text().strip()
            self.config.voice.audio_api_timeout = self.audio_api_timeout_spin.value()
            if self.audio_api_clear_key_checkbox.isChecked():
                self.config.voice.audio_api_key_protected = ""
            elif self.audio_api_key_edit.text().strip():
                from alice.ai.secret_store import protect_secret
                self.config.voice.audio_api_key_protected = protect_secret(
                    self.audio_api_key_edit.text().strip()
                )
            self.config.ai.base_url = self.ai_url_edit.text().strip().rstrip("/")
            self.config.ai.model_name = self.model_name_edit.text().strip()
            self.config.ai.provider_mode = str(self.ai_mode_combo.currentData() or "offline")
            self.config.ai.api_base_url = self.api_base_url_edit.text().strip().rstrip("/")
            self.config.ai.api_model = self.api_model_edit.text().strip()
            self.config.ai.api_timeout = self.api_timeout_spin.value()
            self.config.ai.api_supports_tools = self.api_tool_calls_checkbox.isChecked()
            self.config.privacy.save_memory = self.save_memory_checkbox.isChecked()
            if not self.config.ai.base_url or not self.config.ai.model_name:
                raise ValueError("Local LM Studio URL and model name cannot be empty.")
            if self.config.ai.provider_mode == "api":
                if not self.config.ai.api_base_url or not self.config.ai.api_model:
                    raise ValueError("API mode requires an API base URL and exact model ID.")
                from alice.ai.secret_store import protect_secret
                if self.api_clear_key_checkbox.isChecked():
                    self.config.ai.api_key_protected = ""
                elif self.api_key_edit.text().strip():
                    self.config.ai.api_key_protected = protect_secret(self.api_key_edit.text().strip())
            else:
                if self.api_clear_key_checkbox.isChecked():
                    self.config.ai.api_key_protected = ""
                elif self.api_key_edit.text().strip():
                    from alice.ai.secret_store import protect_secret
                    self.config.ai.api_key_protected = protect_secret(self.api_key_edit.text().strip())
            self.config.startup.start_with_windows = self.startup_checkbox.isChecked()
            self.config.startup.minimize_to_tray = self.tray_checkbox.isChecked()
            from alice.core.startup import set_startup_enabled
            set_startup_enabled(self.startup_checkbox.isChecked())
            shortcut = self.shortcut_edit.text().strip()
            if shortcut:
                self.config.omen.fallback_shortcut = shortcut
            self.config.save()
            self.api_key_edit.clear()
            self.api_clear_key_checkbox.setChecked(False)
            self.audio_api_key_edit.clear()
            self.audio_api_clear_key_checkbox.setChecked(False)
            # UI-only preferences live in QSettings, not in ALICE's config file.
            self._apply_orb_prefs_live()
            self.orb_prefs.enabled = self.orb_enable_checkbox.isChecked()
            self.orb_prefs.start_with_alice = self.orb_start_checkbox.isChecked()
            self.ui_settings.setValue("unload_on_hide_v2", self.orb_unload_checkbox.isChecked())
            self.ui_settings.setValue("animated_bg", self.bg_checkbox.isChecked())
            self.orb_prefs.s.sync(); self.ui_settings.sync()
            self._refresh_permissions(); self._update_mic_chip()
            QMessageBox.information(
                self, "Settings saved",
                "Settings saved. Restart ALICE to apply provider, microphone, and hotkey changes. "
                "The audio API is configured independently and falls back to local STT/TTS when unavailable. "
                "Offline mode uses LM Studio; API mode uses the configured remote chat model while desktop tools remain local."
            )
        except Exception as exc:
            logger.exception("Could not save ALICE settings")
            QMessageBox.critical(self, "Save failed", str(exc))

    # -------------------------------------------------------- monitoring
    def _update_status(self) -> None:
        """Lightweight, pauses itself when the window is hidden or minimised."""
        if not self.isVisible() or self.isMinimized():
            return
        self._update_mic_chip()
        if self.orb:
            try:
                self.status_label.setText(f"Assistant: {self.orb.get_status()['state']}")
            except Exception:
                pass
        if self.stack.currentIndex() != 2:
            return
        try:
            import psutil
            cpu = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory()
            self.cpu_card.set_value(cpu, f"{cpu:.0f}%")
            self.ram_card.set_value(mem.percent, f"{mem.percent:.0f}%",
                                    f"{mem.used / 1024**3:.1f} / {mem.total / 1024**3:.1f} GB")
        except Exception:
            self.cpu_card.set_value(None); self.ram_card.set_value(None)
        self.gpu.request()
        lc = self.ui_controller.lifecycle
        loaded = lc.model_id if lc and lc.is_ready else None
        provider_mode = str(getattr(self.config.ai, "provider_mode", "offline")).lower()
        configured_model = getattr(self.config.ai, "api_model", "") if provider_mode == "api" else self.config.ai.model_name
        self.model_card.set_value(loaded or configured_model,
                                  "Loaded and ready" if loaded else "Configured model (not loaded)")
        conn = {True: "Connected", False: "Offline", None: "Checking…"}[self._lm_connected]
        provider_mode = str(getattr(self.config.ai, "provider_mode", "offline")).lower()
        provider_name = "API provider" if provider_mode == "api" else "LM Studio"
        provider_url = getattr(self.config.ai, "api_base_url", "") if provider_mode == "api" else self.config.ai.base_url
        self.runtime_card.set_value(conn, f"{provider_name} · {provider_url}")
        if self.mute_checkbox.isChecked():
            self.mic_card.set_value("Muted", "Unmute in Settings")
        else:
            self.mic_card.set_value("Recording" if self._voice_recording else "Ready",
                                    "System default" if self.config.voice.microphone_device is None
                                    else f"Device #{self.config.voice.microphone_device}")
        try:
            st = self.voice_pipeline.get_status()
            self.voice_card.set_value(
                f"STT: {st.get('stt_engine', 'Faster-Whisper (lazy)')} · TTS: {st['tts_engine']}",
                f"VAD: {st['vad']}" + (" · speaking" if st["speaking"] else ""))
        except Exception:
            self.voice_card.set_value("Unavailable")

    def _on_gpu(self, data) -> None:
        if not data:
            self.gpu_card.set_value(None, "Unavailable", "No NVIDIA GPU data (nvidia-smi not found)")
            self.vram_card.set_value(None, "Unavailable")
            return
        self.gpu_card.set_value(data["util"], f"{data['util']:.0f}%", data["name"])
        pct = 100.0 * data["mem_used"] / data["mem_total"] if data["mem_total"] else None
        self.vram_card.set_value(pct, f"{data['mem_used']:.0f} / {data['mem_total']:.0f} MB")

    # ------------------------------------------------------------- tray
    def _create_tray(self) -> None:
        self.tray_icon = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_icon = QSystemTrayIcon(make_icon("alice", theme.CYAN, 32), self)
        self.tray_icon.setToolTip("ALICE — Local desktop assistant")
        menu = QMenu(self)
        show_action = QAction("Open ALICE", self)
        show_action.triggered.connect(self._show_from_tray)
        voice_action = QAction("Start voice capture", self)
        voice_action.triggered.connect(self._activate_voice)
        orb_action = QAction("Show / hide Orb", self)
        orb_action.triggered.connect(self._toggle_orb_visibility)
        exit_action = QAction("Exit ALICE", self)
        exit_action.triggered.connect(self._exit_application)
        menu.addAction(show_action)
        menu.addAction(voice_action)
        menu.addAction(orb_action)
        menu.addSeparator()
        menu.addAction(exit_action)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(lambda _reason: self._show_from_tray())
        self.tray_icon.show()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _exit_application(self) -> None:
        self._really_exit = True
        if getattr(self, "orb_overlay", None):
            self.orb_overlay.hide()
        try:
            self.voice_pipeline.stop_speaking()
        except Exception:
            pass
        if self.tray_icon:
            self.tray_icon.hide()
        self.close()
        QApplication.quit()

    def closeEvent(self, event) -> None:
        orb_is_running = bool(
            getattr(self, "orb_overlay", None) and self.orb_overlay.isVisible()
        )
        tray_requested = bool(
            self.config.startup.minimize_to_tray and self.tray_icon
        )
        # A visible floating Orb is an independent background surface. Closing
        # the dashboard hides only this window and leaves the Orb/runtime alive.
        if not self._really_exit and (orb_is_running or tray_requested):
            self.hide()
            if self.tray_icon:
                self.tray_icon.showMessage(
                    "ALICE is still running",
                    "Open the ALICE Orb or system-tray icon to return to the dashboard or exit.",
                    QSystemTrayIcon.Information,
                    2500,
                )
            event.ignore()
            return
        self._auto_stop_timer.stop()
        if self._voice_recording:
            try:
                self.voice_pipeline.stop_listening()
            except Exception:
                pass
        if self.tray_icon:
            self.tray_icon.hide()
        if getattr(self, "orb_overlay", None):
            self.orb_overlay.hide()
        if self.runtime_worker and self.runtime_worker.isRunning():
            self.runtime_worker.stop()
        super().closeEvent(event)


def run_dashboard(config: Any, orb: Any = None, event_bus: Any = None) -> int:
    """Launch ALICE as a desktop application."""
    from alice.dashboard.runtime_worker import RuntimeWorker

    app = QApplication.instance() or QApplication([])
    app.setWindowIcon(make_icon("alice", theme.CYAN, 64))
    theme.apply_theme(app)
    worker = RuntimeWorker(config)
    dashboard = Dashboard(config, orb, worker)
    worker.start()
    dashboard.show()
    dashboard.start_orb_if_enabled()
    result = app.exec()
    if worker.isRunning():
        worker.stop()
    return result


if __name__ == "__main__":
    from alice.core.config import Config
    run_dashboard(Config.load())
