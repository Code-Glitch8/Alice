"""Optional OpenAI-compatible remote STT/TTS with no local model loading.

ALICE uploads microphone audio only when the user enables the audio API and
provides a model ID. The client deliberately uses the standard
/audio/transcriptions and /audio/speech routes. Providers that expose only a
native WebSocket/live protocol need a dedicated adapter and will fail over to
the local engines rather than being called through an incompatible route.
"""
from __future__ import annotations

import base64
import io
import logging
import wave
from typing import Any

import numpy as np
import requests

logger = logging.getLogger(__name__)


class AudioAPIError(RuntimeError):
    """A remote audio provider could not complete the requested operation."""


class AudioAPI:
    """Small client for OpenAI-compatible audio transcription and speech routes."""

    def __init__(self, config: Any):
        self.config = config
        self.voice = config.voice
        self.base_url = str(
            getattr(self.voice, "audio_api_base_url", "") or ""
        ).strip().rstrip("/")
        self.timeout = max(
            5, min(300, int(getattr(self.voice, "audio_api_timeout", 45) or 45))
        )
        self.stt_model = str(
            getattr(self.voice, "audio_stt_model", "") or ""
        ).strip()
        self.tts_model = str(
            getattr(self.voice, "audio_tts_model", "") or ""
        ).strip()
        self.tts_voice = str(
            getattr(self.voice, "audio_tts_voice", "") or ""
        ).strip()
        self.session = requests.Session()
        self.api_key = ""
        protected = str(
            getattr(self.voice, "audio_api_key_protected", "") or ""
        ).strip()
        if protected:
            try:
                from alice.ai.secret_store import unprotect_secret
                self.api_key = unprotect_secret(protected) or ""
            except Exception as exc:
                logger.warning("Could not decrypt the saved audio API key: %s", exc)
                raise AudioAPIError(
                    "The saved audio API key could not be decrypted. Re-enter it in Settings."
                ) from exc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.voice, "audio_api_enabled", True))

    @property
    def can_transcribe(self) -> bool:
        return self.enabled and bool(self.base_url and self.stt_model)

    @property
    def can_synthesize(self) -> bool:
        return self.enabled and bool(self.base_url and self.tts_model)

    def _url(self, route: str) -> str:
        if not self.base_url:
            raise AudioAPIError("Audio API base URL is not configured.")
        return f"{self.base_url}/{route.lstrip('/')}"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json, audio/wav, audio/*"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _error_detail(response: requests.Response) -> str:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                error = payload.get("error", payload)
                if isinstance(error, dict):
                    return str(error.get("message") or error.get("detail") or error)[:350]
                return str(error)[:350]
        except Exception:
            pass
        return (response.text or response.reason or "request failed").strip()[:350]

    def _check_response(self, response: requests.Response) -> None:
        if not response.ok:
            detail = self._error_detail(response)
            raise AudioAPIError(
                f"Audio API returned HTTP {response.status_code}: {detail}"
            )

    @staticmethod
    def _wav_bytes(audio: np.ndarray, sample_rate: int) -> bytes:
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            raise AudioAPIError("There is no recorded audio to transcribe.")
        samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(int(sample_rate))
            wav.writeframes(pcm.tobytes())
        return output.getvalue()

    def transcribe(self, audio: np.ndarray, sample_rate: int = 16000) -> str:
        """Send one completed recording to /audio/transcriptions."""
        if not self.can_transcribe:
            raise AudioAPIError("Remote speech recognition is not configured.")
        wav_data = self._wav_bytes(audio, sample_rate)
        try:
            response = self.session.post(
                self._url("audio/transcriptions"),
                headers=self._headers(),
                data={"model": self.stt_model, "response_format": "json"},
                files={"file": ("alice-recording.wav", wav_data, "audio/wav")},
                timeout=(5, self.timeout),
            )
            self._check_response(response)
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    transcript = str(
                        payload.get("text")
                        or payload.get("transcript")
                        or payload.get("output_text")
                        or ""
                    ).strip()
                else:
                    transcript = str(payload).strip()
            except ValueError:
                transcript = response.text.strip()
            if not transcript:
                raise AudioAPIError("The speech API returned an empty transcript.")
            return transcript
        except requests.RequestException as exc:
            raise AudioAPIError(f"Could not reach the speech API: {exc}") from exc

    def synthesize(self, text: str, *, speed: float = 1.0) -> tuple[np.ndarray, int]:
        """Generate WAV audio through /audio/speech and return float samples."""
        if not self.can_synthesize:
            raise AudioAPIError("Remote speech generation is not configured.")
        body: dict[str, Any] = {
            "model": self.tts_model,
            "input": str(text or "").strip(),
            "response_format": "wav",
            "speed": max(0.5, min(2.0, float(speed))),
        }
        if self.tts_voice:
            body["voice"] = self.tts_voice
        if not body["input"]:
            raise AudioAPIError("There is no text to synthesize.")
        try:
            response = self.session.post(
                self._url("audio/speech"),
                headers=self._headers(),
                json=body,
                timeout=(5, self.timeout),
            )
            self._check_response(response)
            audio_bytes = response.content
            content_type = str(response.headers.get("Content-Type", "")).lower()
            if "json" in content_type or audio_bytes[:1] == b"{":
                try:
                    payload = response.json()
                    encoded = (
                        payload.get("audio")
                        or payload.get("audio_base64")
                        or payload.get("data")
                    )
                    if isinstance(encoded, dict):
                        encoded = encoded.get("audio") or encoded.get("base64")
                    if not encoded:
                        raise AudioAPIError("The TTS API returned JSON without audio data.")
                    audio_bytes = base64.b64decode(encoded)
                except (ValueError, TypeError) as exc:
                    raise AudioAPIError("The TTS API returned an unsupported JSON audio response.") from exc
            return self._decode_wav(audio_bytes)
        except requests.RequestException as exc:
            raise AudioAPIError(f"Could not reach the speech-generation API: {exc}") from exc

    @staticmethod
    def _decode_wav(data: bytes) -> tuple[np.ndarray, int]:
        """Decode uncompressed WAV responses without requiring an MP3 codec."""
        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                channels = wav.getnchannels()
                sample_rate = wav.getframerate()
                sample_width = wav.getsampwidth()
                frames = wav.readframes(wav.getnframes())
        except (wave.Error, EOFError) as exc:
            raise AudioAPIError(
                "The TTS endpoint did not return WAV audio. Select an endpoint that supports response_format=wav."
            ) from exc
        if sample_width == 1:
            samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif sample_width == 2:
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        elif sample_width == 3:
            raw = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
            values = (
                raw[:, 0].astype(np.int32)
                | (raw[:, 1].astype(np.int32) << 8)
                | (raw[:, 2].astype(np.int32) << 16)
            )
            values = np.where(values & 0x800000, values - 0x1000000, values)
            samples = values.astype(np.float32) / 8388608.0
        elif sample_width == 4:
            samples = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            raise AudioAPIError(f"Unsupported WAV sample width: {sample_width} bytes.")
        if not samples.size or sample_rate <= 0:
            raise AudioAPIError("The TTS API returned an empty or invalid WAV file.")
        if channels > 1:
            if samples.size % channels:
                raise AudioAPIError("The TTS API returned malformed multi-channel WAV audio.")
            samples = samples.reshape(-1, channels)
        return np.ascontiguousarray(samples, dtype=np.float32), int(sample_rate)

    def probe(self) -> str:
        """Check gateway reachability and enumerate exposed model IDs."""
        try:
            response = self.session.get(
                self._url("models"),
                headers=self._headers(),
                timeout=min(self.timeout, 15),
            )
            self._check_response(response)
            payload = response.json()
            data = payload.get("data", []) if isinstance(payload, dict) else []
            ids = [
                str(item.get("id", ""))
                for item in data
                if isinstance(item, dict) and item.get("id")
            ]
            return f"Gateway reachable; {len(ids)} model ID(s) listed."
        except requests.RequestException as exc:
            raise AudioAPIError(f"Could not reach the audio API gateway: {exc}") from exc
