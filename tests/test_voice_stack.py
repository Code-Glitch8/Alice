from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np

from alice.core.config import VoiceConfig
from alice.voice.tts import LocalTTS
from alice.voice.vad import SileroVAD


def test_voice_defaults_use_kokoro_and_silero_vad():
    voice = VoiceConfig()
    assert voice.tts_engine == "kokoro"
    assert voice.tts_voice == "af_heart"
    assert voice.tts_language == "en-us"
    assert voice.voice_activity_detection is True
    assert voice.stt_model == "small"


def test_live_transcription_callback_can_be_registered(tmp_path):
    from alice.voice.pipeline import VoicePipeline
    config = SimpleNamespace(data_dir=str(tmp_path), voice=VoiceConfig())
    pipeline = VoicePipeline(config)
    received = []
    pipeline.set_partial_transcript_callback(received.append)
    assert pipeline._partial_callback is received.append or callable(pipeline._partial_callback)
    pipeline.set_interrupt_callback(lambda: received.append("interrupted"))
    assert callable(pipeline._interrupt_callback)


def test_silero_vad_returns_no_segments_for_silence():
    probs = [0.02] * 40
    assert SileroVAD._segments_from_probabilities(probs, 40 * 512) == []


def test_silero_vad_finds_and_pads_a_speech_segment():
    probs = [0.02] * 4 + [0.90] * 12 + [0.02] * 10
    segments = SileroVAD._segments_from_probabilities(probs, len(probs) * 512)
    assert len(segments) == 1
    start, end = segments[0]
    assert start < 4 * 512
    assert end > 16 * 512
    assert end <= len(probs) * 512


def test_silero_vad_keeps_long_pause_between_phrases():
    probs = (
        [0.02] * 3
        + [0.90] * 12
        + [0.02] * 10
        + [0.90] * 12
        + [0.02] * 8
    )
    segments = SileroVAD._segments_from_probabilities(probs, len(probs) * 512)
    assert len(segments) == 2
    assert segments[0][1] < segments[1][0]


def _make_tts(tmp_path: Path) -> LocalTTS:
    config = SimpleNamespace(
        data_dir=str(tmp_path),
        voice=VoiceConfig(),
    )
    return LocalTTS(config)



def test_auto_stop_activity_only_starts_after_real_speech(tmp_path):
    import time
    from alice.voice.pipeline import VoicePipeline

    config = SimpleNamespace(data_dir=str(tmp_path), voice=VoiceConfig())
    pipeline = VoicePipeline(config)
    pipeline.listening = True
    pipeline._capture_started_at = time.monotonic() - 1.0

    silence = np.zeros((512, 1), dtype=np.float32)
    pipeline._audio_callback(silence, 512, None, None)
    assert pipeline.get_silence_duration_ms() is None

    speech = np.full((512, 1), 0.08, dtype=np.float32)
    pipeline._audio_callback(speech, 512, None, None)
    assert pipeline.get_silence_duration_ms() is not None
    assert pipeline.get_silence_duration_ms() < 1000

    pipeline._last_voice_at -= 2.6
    assert pipeline.get_silence_duration_ms() >= 2500


def test_tts_uses_piper_when_kokoro_fails(tmp_path):
    tts = _make_tts(tmp_path)
    calls = []

    def kokoro(_text):
        calls.append("kokoro")
        raise RuntimeError("model not downloaded")

    def piper(_text):
        calls.append("piper")

    def sapi(_text):
        calls.append("sapi")

    tts._speak_kokoro = kokoro
    tts._speak_piper_if_available = piper
    tts._speak_sapi = sapi

    tts._speak_sync("Hello from ALICE")

    assert calls == ["kokoro", "piper"]
    assert tts.engine == "piper"
    assert tts.last_error is None




def test_stream_tts_prefetches_two_segments_and_reuses_one_output_stream(tmp_path, monkeypatch):
    import queue
    import sys
    import time
    import threading
    from types import SimpleNamespace

    tts = _make_tts(tmp_path)
    generated = []
    played = []
    first_write_saw = []

    def synthesize(text, disabled):
        time.sleep(0.005)
        index = len(generated) + 1
        generated.append(text)
        return {
            "text": text,
            "samples": np.full((100, 1), index / 10.0, dtype=np.float32),
            "sample_rate": 1000,
        }

    class FakeOutputStream:
        opened = 0
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            type(self).opened += 1
        def start(self):
            return None
        def write(self, block):
            if not first_write_saw:
                first_write_saw.append(len(generated))
            played.append(round(float(block[0, 0]), 1))
            time.sleep(0.002)
        def stop(self):
            return None
        def close(self):
            return None
        def abort(self):
            return None

    monkeypatch.setattr(tts, "_prepare_stream_segment", synthesize)
    monkeypatch.setitem(
        sys.modules,
        "sounddevice",
        SimpleNamespace(OutputStream=FakeOutputStream, stop=lambda: None),
    )

    source = queue.Queue()
    for sentence in ("first sentence", "second sentence", "third sentence"):
        source.put(sentence)
    source.put(None)

    tts.speak_stream(source, threading.Event())

    assert generated == ["first sentence", "second sentence", "third sentence"]
    assert first_write_saw and first_write_saw[0] >= 2
    assert FakeOutputStream.opened == 1
    assert played[:2] == [0.1, 0.1]
    assert 0.2 in played and 0.3 in played



def test_single_utterance_speech_uses_audio_level_stream(tmp_path):
    import asyncio

    tts = _make_tts(tmp_path)
    received = []
    levels = []

    def fake_stream(sentence_queue, cancel_event, on_level=None):
        received.append(sentence_queue.get_nowait())
        assert sentence_queue.get_nowait() is None
        assert not cancel_event.is_set()
        on_level(0.6)

    tts.speak_stream = fake_stream
    asyncio.run(tts.speak("A single spoken response", on_level=levels.append))

    assert received == ["A single spoken response"]
    assert levels == [0.6]

def test_tts_uses_sapi_as_last_resort(tmp_path):
    tts = _make_tts(tmp_path)
    calls = []

    def unavailable(name):
        def fail(_text):
            calls.append(name)
            raise RuntimeError(name + " unavailable")
        return fail

    def sapi(_text):
        calls.append("sapi")

    tts._speak_kokoro = unavailable("kokoro")
    tts._speak_piper_if_available = unavailable("piper")
    tts._speak_sapi = sapi

    tts._speak_sync("Hello from ALICE")

    assert calls == ["kokoro", "piper", "sapi"]
    assert tts.engine == "windows_sapi"
