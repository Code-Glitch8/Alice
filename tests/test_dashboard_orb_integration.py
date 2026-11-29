"""Dashboard + Orb + lifecycle integration, with fakes for LM Studio, worker and audio."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from alice.core.config import Config
from alice.dashboard.model_lifecycle import PowerState
from alice.dashboard.orb_state import OrbState
from tests.test_model_lifecycle import FakeAdapter


class FakeWorker(QObject):
    ready = Signal(bool, str)
    response = Signal(str)
    response_delta = Signal(str)
    error = Signal(str)
    state_changed = Signal(str)
    hotkey_activated = Signal()
    omen_key_activated = Signal()
    wake_word_paused = Signal()
    confirmation_requested = Signal(str, object)

    def __init__(self, adapter=None):
        super().__init__()
        self.wake_word_enabled = False
        self.wake_detector = None
        self.loop = None
        self.sent: list[str] = []
        self.started = 0
        self._running = adapter is not None
        self.runtime = (SimpleNamespace(ai_adapter=adapter,
                                        runtime=SimpleNamespace(model_loaded=False, current_model=None))
                        if adapter is not None else None)

    def isRunning(self): return self._running
    def start(self): self.started += 1; self._running = True
    def stop(self): self._running = False
    def send_message(self, m): self.sent.append(m)
    def pause_wake_word(self): self.wake_word_paused.emit()
    def resume_wake_word(self): pass


class FakePipeline:
    instances = 0

    def __init__(self, config):
        FakePipeline.instances += 1
        import threading
        self._audio_lock = threading.Lock()
        self._frames = []
        self.listening = False
        self.speaking = False
        self.starts = 0
        self.stops = 0
        self.speech_stops = 0
        self.silence_ms = None
        self.text = "hello alice"

    def set_partial_transcript_callback(self, callback): self.partial_callback = callback
    def set_interrupt_callback(self, callback): self.interrupt_callback = callback
    def start_listening(self): self.starts += 1; self.listening = True; self.silence_ms = None; return True
    def stop_listening(self): self.stops += 1; self.listening = False; return True
    def get_silence_duration_ms(self): return self.silence_ms
    def recognize(self): return self.text
    def speak(self, text): pass
    def stop_speaking(self): self.speech_stops += 1
    def get_status(self): return {"tts_engine": "kokoro", "vad": "silero", "speaking": False}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def env(app, tmp_path, monkeypatch):
    monkeypatch.setenv("ALICE_HOME", str(tmp_path / "home"))
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "qs"))
    FakePipeline.instances = 0
    import alice.dashboard.main as main
    monkeypatch.setattr(main, "VoicePipeline", FakePipeline)
    import alice.core.startup as startup
    monkeypatch.setattr(startup, "set_startup_enabled", lambda *_: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    created = []

    def make(adapter=None, **cfg):
        config = Config()
        config.data_dir = str(tmp_path / "home")
        worker = FakeWorker(adapter)
        dash = main.Dashboard(config, None, worker)
        created.append(dash)
        dash.orb_overlay.show_orb()
        return dash, worker, config

    yield make
    for d in created:
        d._really_exit = True
        d.orb_overlay.hide(); d.close()


def wait(cond, ms=3000):
    step = 0
    while not cond() and step < ms:
        QTest.qWait(20); step += 20
    return cond()


def click_orb(dash):
    QTest.mouseClick(dash.orb_overlay, Qt.LeftButton, pos=dash.orb_overlay.rect().center())
    QTest.qWait(QApplication.doubleClickInterval() + 80)


def test_dashboard_startup_does_not_load_model_or_start_lifecycle(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    QTest.qWait(150)
    assert adapter.load_calls == 0
    assert dash.ui_controller.current_state() == OrbState.OFF


def test_auto_launched_orb_loads_model(env):
    adapter = FakeAdapter()
    dash, _, _ = env(adapter)
    # Orb startup is the model power-on event; dashboard/runtime alone is not.
    dash.start_orb_if_enabled()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    assert adapter.load_calls == 1


def test_showing_hidden_orb_loads_model(env):
    adapter = FakeAdapter()
    dash, _, _ = env(adapter)
    dash.orb_overlay.hide()
    dash._toggle_orb_visibility()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    assert adapter.load_calls == 1


def test_only_one_voice_pipeline_exists(env):
    dash, _, _ = env()
    assert FakePipeline.instances == 1
    assert dash.ui_controller.pipeline is dash.voice_pipeline


def test_orb_click_launches_and_loads_once(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    click_orb(dash)
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    assert adapter.load_calls == 1
    click_orb(dash)       # now READY: this is a voice click, must not load again
    dash.ui_controller.start_alice()   # explicit second launch
    QTest.qWait(200)
    assert adapter.load_calls == 1
    assert worker.runtime.runtime.model_loaded is True


def test_orb_not_ready_while_loading(env):
    seen = []
    adapter = FakeAdapter()
    orig = adapter.load_model

    def slow(name):
        import time
        time.sleep(0.4)
        return orig(name)
    adapter.load_model = slow
    dash, worker, _ = env(adapter)
    dash.ui_controller.power_changed.connect(lambda s, d: seen.append(dash.ui_controller.current_state()))
    dash.ui_controller.start_alice()
    QTest.qWait(100)
    assert dash.ui_controller.current_state() in (OrbState.STARTING, OrbState.LOADING_MODEL)
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)


def test_orb_reuses_existing_voice_workflow(env):
    adapter = FakeAdapter(loaded=True)
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    click_orb(dash)
    assert dash.voice_pipeline.starts == 1
    assert dash.ui_controller.current_state() == OrbState.LISTENING
    click_orb(dash)
    assert dash.voice_pipeline.stops == 1
    assert wait(lambda: worker.sent == ["hello alice"])    # existing transcription -> send path


def test_real_runtime_events_drive_orb(env):
    adapter = FakeAdapter(loaded=True)
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    worker.state_changed.emit("Thinking")
    assert dash.ui_controller.current_state() == OrbState.THINKING
    worker.state_changed.emit("Connected"); worker.response.emit("hi")
    assert dash.ui_controller.current_state() == OrbState.SUCCESS
    dash.speaking_changed.emit(True)
    dash.ui_controller.transient = None
    dash.ui_controller._refresh_visuals()
    assert dash.ui_controller.current_state() == OrbState.SPEAKING
    dash.speaking_changed.emit(False)
    assert dash.ui_controller.current_state() == OrbState.READY
    worker.error.emit("boom")
    assert dash.ui_controller.current_state() == OrbState.ERROR


def test_voice_shutdown_phrase_unloads_and_is_not_sent_as_chat(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.voice_pipeline.text = "Turn off ALICE."
    click_orb(dash); click_orb(dash)
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.OFF)
    assert adapter.unload_calls == 1 and adapter.loaded is False
    assert worker.sent == []
    assert dash.voice_pipeline.speech_stops >= 1
    assert worker.runtime.runtime.model_loaded is False


def test_power_off_during_model_load_is_queued_and_ejects(env):
    import time
    adapter = FakeAdapter()
    original_load = adapter.load_model

    def slow_load(name):
        time.sleep(0.35)
        return original_load(name)

    adapter.load_model = slow_load
    dash, _, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() in (OrbState.STARTING, OrbState.LOADING_MODEL))
    dash.ui_controller.power_off(explicit_eject=True)
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.OFF)
    assert adapter.loaded is False
    assert adapter.unload_calls == 1


def test_voice_shutdown_ejects_model_even_if_preloaded_externally(env):
    adapter = FakeAdapter(loaded=True)
    dash, _, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.ui_controller.shutdown_by_voice(False)  # "turn off" / "cut it"
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.OFF)
    assert adapter.unload_calls == 1
    assert adapter.loaded is False


def test_power_off_blocks_hotkey_then_restart_loads_again(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.ui_controller.handle_action("power_off")
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.OFF)
    dash._activate_voice()
    assert dash.voice_pipeline.starts == 0
    click_orb(dash)       # OFF orb click = Start
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    assert adapter.load_calls == 2


def test_failed_unload_shows_error(env):
    adapter = FakeAdapter(unload_ok=False)
    dash, _, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.ui_controller.handle_action("unload_model")
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.ERROR)


def test_hiding_orb_keeps_app_dashboard_and_model_loaded_by_default(env, app):
    adapter = FakeAdapter()
    dash, _, _ = env(adapter)
    dash.show()
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.orb_overlay.hide_orb()
    QTest.qWait(150)
    assert adapter.unload_calls == 0 and adapter.loaded is True
    assert dash.isVisible() and QApplication.instance() is app




def test_closing_dashboard_keeps_visible_orb_and_runtime_alive(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    dash.show()
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash.close()
    QTest.qWait(80)
    assert not dash.isVisible()
    assert dash.orb_overlay.isVisible()
    assert worker.isRunning()
    assert adapter.loaded is True


def test_wake_phrase_command_is_forwarded_without_a_second_recording(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash._on_wake_word_transcript("Alice stop")
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.OFF)
    assert adapter.unload_calls == 1
    assert dash.voice_pipeline.starts == 0



def test_wake_word_activation_starts_auto_stop_recording(env):
    dash, _, _ = env()
    dash._activate_voice()
    assert dash._voice_recording is True
    assert dash.voice_pipeline.listening is True
    assert dash._auto_stop_timer.isActive()


def test_barge_in_recording_uses_auto_stop_timer(env):
    dash, _, _ = env()
    dash.voice_pipeline.start_listening()
    dash._on_voice_interrupted()
    assert dash._voice_recording is True
    assert dash._auto_stop_timer.isActive()


def test_manual_recording_auto_stops_after_silence_and_submits(env):
    adapter = FakeAdapter()
    dash, worker, _ = env(adapter)
    dash.ui_controller.start_alice()
    assert wait(lambda: dash.ui_controller.current_state() == OrbState.READY)
    dash._begin_voice_recording()
    assert dash.voice_pipeline.listening is True
    assert dash._auto_stop_timer.isActive()
    dash.voice_pipeline.silence_ms = 2600
    dash._check_voice_silence()
    assert wait(lambda: worker.sent == ["hello alice"])
    assert dash.voice_pipeline.stops == 1
    assert not dash._auto_stop_timer.isActive()


def test_manual_recording_does_not_auto_stop_before_speech(env):
    dash, _, _ = env()
    dash._begin_voice_recording()
    dash.voice_pipeline.silence_ms = None
    dash._check_voice_silence()
    assert dash.voice_pipeline.listening is True
    assert dash._voice_recording is True
    assert dash._auto_stop_timer.isActive()


def test_omen_button_reopens_hidden_dashboard(env):
    dash, worker, _ = env()
    dash.show()
    dash.close()
    QTest.qWait(80)
    assert not dash.isVisible()
    worker.omen_key_activated.emit()
    QTest.qWait(80)
    assert dash.isVisible()


def test_settings_save_preserves_values_and_persists_orb_prefs(env):
    dash, _, config = env()
    config.save = lambda *a, **k: None
    dash.vad_checkbox.setChecked(False)
    dash.tts_language_combo.setCurrentIndex(dash.tts_language_combo.findData("en-gb"))
    voice_id = dash.tts_voice_combo.itemData(1)
    dash.tts_voice_combo.setCurrentIndex(1)
    dash.orb_size_slider.setValue(130)
    dash.orb_opacity_slider.setValue(75)
    dash.orb_start_checkbox.setChecked(False)
    dash._save_settings()
    assert config.voice.voice_activity_detection is False
    assert config.voice.tts_language == "en-gb"
    assert config.voice.tts_voice == voice_id
    assert config.automation.require_confirmation_for_destructive is True
    reloaded = type(dash.orb_prefs)()
    assert reloaded.size == 130 and round(reloaded.opacity, 2) == 0.75
    assert reloaded.start_with_alice is False


def test_all_original_controls_still_present(env):
    dash, _, _ = env()
    for name in ("chat_input", "send_button", "voice_button", "speak_replies", "ai_url_edit",
                 "model_name_edit", "access_checkboxes", "mute_checkbox", "wakeword_checkbox",
                 "wakeword_edit", "mic_device_combo", "stt_model_combo", "vad_checkbox",
                 "tts_language_combo", "tts_voice_combo", "tts_rate_spin", "preview_voice_button",
                 "shortcut_edit", "startup_checkbox", "tray_checkbox", "status_label"):
        assert hasattr(dash, name), name
    assert set(dash.access_checkboxes) == {
        "search_all_drives", "allow_read_files", "allow_create_files_folders", "allow_edit_files",
        "allow_move_files", "allow_app_control", "allow_delete_files"}


def test_confirmation_dialog_still_gates_actions(env, monkeypatch):
    import threading
    dash, _, _ = env()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    payload = {"event": threading.Event(), "approved": True}
    dash._show_confirmation("Allow?", payload)
    assert payload["approved"] is False and payload["event"].is_set()


def test_navigation_and_pages(env):
    dash, _, _ = env()
    for key, title in (("computer", "Computer"), ("system", "System"), ("settings", "Settings"), ("chat", "Chat")):
        dash.show_page(key)
        assert dash.page_title.text() == title
        assert dash.nav_buttons[key].isChecked()


def test_system_page_never_invents_gpu_values(env):
    dash, _, _ = env()
    dash._on_gpu(None)
    assert dash.gpu_card.value_label.text() == "Unavailable"
    assert dash.vram_card.value_label.text() == "Unavailable"


def test_sidebar_compact_toggle(env):
    dash, _, _ = env()
    dash._set_sidebar_compact(True); QTest.qWait(250)
    assert dash.sidebar.maximumWidth() == 72
    dash._set_sidebar_compact(False); QTest.qWait(250)
    assert dash.sidebar.maximumWidth() == 220


def test_long_multiline_and_code_message_renders(env):
    dash, _, _ = env()
    bubble = dash.chat_view.add_message("alice", "Here:\n\n```python\nprint('hi')\n```\n" + "text " * 400)
    QTest.qWait(50)
    assert "print('hi')" in bubble.plain_text()
