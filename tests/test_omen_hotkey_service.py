from types import SimpleNamespace

from alice.core.events import EventBus
from alice.omen.hotkey_service import HotkeyService


def _make_service():
    config = SimpleNamespace(
        omen=SimpleNamespace(
            event_id=29,
            event_data=8613,
            wmi_namespace=r"root\wmi",
            debounce_ms=1000,
            suppress_default_launch=False,
            diagnostic_mode=False,
            fallback_shortcut="ctrl+alt+a",
        )
    )
    bus = EventBus()
    service = HotkeyService(config, bus)
    service.is_running = True
    return service, bus


def test_physical_omen_button_publishes_dashboard_event():
    service, bus = _make_service()
    received = []
    bus.subscribe("OMEN_KEY_PRESSED", received.append)
    bus.subscribe("VOICE_HOTKEY_PRESSED", received.append)

    service._process_event(29, 8613, source="wmi")

    assert len(received) == 1
    assert received[0]["source"] == "wmi"
    assert bus.listeners("OMEN_KEY_PRESSED") == 1


def test_keyboard_fallback_publishes_voice_event():
    service, bus = _make_service()
    received = []
    bus.subscribe("OMEN_KEY_PRESSED", lambda event: received.append(("omen", event)))
    bus.subscribe("VOICE_HOTKEY_PRESSED", lambda event: received.append(("voice", event)))

    service._process_event(29, 8613, source="keyboard")

    assert len(received) == 1
    assert received[0][0] == "voice"
    assert received[0][1]["source"] == "keyboard"


def test_non_matching_hardware_event_is_ignored():
    service, bus = _make_service()
    received = []
    bus.subscribe("OMEN_KEY_PRESSED", received.append)
    service._process_event(99, 1234, source="wmi")
    assert received == []
