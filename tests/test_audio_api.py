from __future__ import annotations

import io
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from alice.core.config import VoiceConfig
from alice.voice.audio_api import AudioAPI, AudioAPIError


def _config(tmp_path, **overrides):
    voice = VoiceConfig()
    voice.audio_api_base_url = "https://audio.example/v1"
    voice.audio_stt_model = "test-stt"
    voice.audio_tts_model = "test-tts"
    voice.audio_api_key_protected = ""
    for key, value in overrides.items():
        setattr(voice, key, value)
    return SimpleNamespace(data_dir=str(tmp_path), voice=voice)


def test_audio_api_defaults_are_separate_from_main_ai_provider():
    voice = VoiceConfig()
    assert voice.audio_api_enabled is True
    assert voice.audio_api_base_url == "http://localhost:3001/v1"
    assert voice.audio_stt_model == ""
    assert voice.audio_tts_model == ""
    assert voice.audio_api_key_protected == ""


def test_audio_api_transcription_uses_openai_compatible_route(tmp_path, monkeypatch):
    client = AudioAPI(_config(tmp_path))
    seen = {}

    class Response:
        ok = True
        def json(self):
            return {"text": "Open the browser"}

    def post(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return Response()

    monkeypatch.setattr(client.session, "post", post)
    transcript = client.transcribe(np.zeros(1600, dtype=np.float32), 16000)

    assert transcript == "Open the browser"
    assert seen["url"] == "https://audio.example/v1/audio/transcriptions"
    assert seen["data"]["model"] == "test-stt"
    assert seen["files"]["file"][2] == "audio/wav"


def test_audio_api_transcription_reports_quota_and_provider_failures(tmp_path, monkeypatch):
    client = AudioAPI(_config(tmp_path))

    class Response:
        ok = False
        status_code = 429
        text = '{"error":{"message":"quota exhausted"}}'
        reason = "Too Many Requests"
        def json(self):
            return {"error": {"message": "quota exhausted"}}

    monkeypatch.setattr(client.session, "post", lambda *a, **k: Response())
    with pytest.raises(AudioAPIError, match="429.*quota exhausted"):
        client.transcribe(np.zeros(1600, dtype=np.float32), 16000)


def test_audio_api_decodes_pcm_wav_to_float_samples(tmp_path):
    client = AudioAPI(_config(tmp_path))
    output = io.BytesIO()
    source = np.array([0, 16384, -16384], dtype="<i2")
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(source.tobytes())

    samples, sample_rate = client._decode_wav(output.getvalue())

    assert sample_rate == 24000
    assert samples.shape == (3,)
    assert samples[1] == pytest.approx(0.5, abs=1e-4)
    assert samples[2] == pytest.approx(-0.5, abs=1e-4)


def test_audio_api_success_avoids_loading_local_whisper(tmp_path, monkeypatch):
    from alice.voice.pipeline import VoicePipeline

    config = _config(tmp_path)
    pipeline = VoicePipeline(config)
    pipeline._frames = [np.ones((16000, 1), dtype=np.float32) * 0.1]
    pipeline._audio_api = lambda: SimpleNamespace(
        transcribe=lambda audio, rate: "API transcript",
        stt_model="test-stt",
    )
    def should_not_load():
        raise AssertionError("local Whisper must stay unloaded while the API works")
    pipeline._get_model = should_not_load

    assert pipeline.recognize() == "API transcript"
    assert pipeline._model is None
    assert pipeline.get_status()["stt_engine"] == "API · test-stt"


def test_audio_api_failure_falls_back_to_local_whisper(tmp_path):
    from alice.voice.pipeline import VoicePipeline

    config = _config(tmp_path)
    config.voice.voice_activity_detection = False
    pipeline = VoicePipeline(config)
    pipeline._frames = [np.ones((16000, 1), dtype=np.float32) * 0.1]
    pipeline._audio_api = lambda: SimpleNamespace(
        transcribe=lambda audio, rate: (_ for _ in ()).throw(AudioAPIError("quota exhausted")),
        stt_model="test-stt",
    )
    class Segment:
        text = "Local transcript"
    class FakeWhisper:
        def transcribe(self, audio, **kwargs):
            return [Segment()], SimpleNamespace()
    pipeline._get_model = lambda: FakeWhisper()

    assert pipeline.recognize() == "Local transcript"
    assert "quota exhausted" in pipeline.last_error
    assert pipeline.get_status()["stt_engine"].startswith("Faster-Whisper")
