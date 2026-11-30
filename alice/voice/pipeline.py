#!/usr/bin/env python3
"""Offline-capable microphone capture, Silero VAD and Faster-Whisper STT.

Audio is held in memory only. No microphone recording is written to disk.
"""
from __future__ import annotations

import asyncio
import gc
import logging
import queue
import threading
import time
from pathlib import Path

import numpy as np
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class VoicePipeline:
    """Capture microphone audio and transcribe it locally with Faster-Whisper."""

    SAMPLE_RATE = 16000

    def __init__(self, config: Any):
        self.config = config
        self.listening = False
        self.speaking = False
        self.output_audio_level = 0.0
        self.wake_word_active = False
        self.mic_muted = bool(config.voice.mute) if config else False
        self._stream = None
        self._frames: list[Any] = []
        self._audio_lock = threading.Lock()
        self._capture_started_at = 0.0
        self._noise_floor_rms = 0.002
        self._speech_detected = False
        self._last_voice_at: Optional[float] = None
        self._model = None
        self._model_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()
        self._partial_callback = None
        self._partial_stop = threading.Event()
        self._partial_thread = None
        self._interrupt_callback = None
        self._interrupt_stream = None
        self._interrupt_lock = threading.RLock()
        self._interrupt_triggered = False
        self._vad = None
        self._vad_lock = threading.Lock()
        self._tts = None
        self._tts_lock = threading.Lock()
        self._audio_api_instance = None
        self._last_stt_engine = "local (not loaded)"
        self._last_tts_engine = "local (lazy)"
        self.last_error: Optional[str] = None

    def set_partial_transcript_callback(self, callback) -> None:
        """Set a callback receiving best-effort live transcript updates."""
        self._partial_callback = callback

    def set_interrupt_callback(self, callback) -> None:
        """Set a callback fired when speech interrupts ALICE's playback."""
        self._interrupt_callback = callback

    def _audio_api(self):
        """Create the remote audio client lazily; this does not load local models."""
        if self._audio_api_instance is None:
            from alice.voice.audio_api import AudioAPI
            self._audio_api_instance = AudioAPI(self.config)
        return self._audio_api_instance

    def _audio_api_is_configured(self, capability: str) -> bool:
        voice = getattr(self.config, "voice", None)
        if not voice or not bool(getattr(voice, "audio_api_enabled", True)):
            return False
        if not str(getattr(voice, "audio_api_base_url", "") or "").strip():
            return False
        field = "audio_stt_model" if capability == "stt" else "audio_tts_model"
        return bool(str(getattr(voice, field, "") or "").strip())

    def _release_local_stt(self) -> None:
        """Release Faster-Whisper after the remote STT path succeeds."""
        with self._model_lock:
            if self._model is not None:
                self._model = None
                gc.collect()
                logger.info("Released local Faster-Whisper after successful API transcription")

    def _release_local_tts(self) -> None:
        """Release Kokoro if API speech generation has recovered."""
        local_tts, self._tts = self._tts, None
        if local_tts is not None:
            try:
                unload = getattr(local_tts, "unload", None)
                if callable(unload):
                    unload()
            except Exception:
                logger.debug("Could not unload local TTS engine", exc_info=True)
            gc.collect()

    def _play_remote_audio(self, text: str, *, on_level=None) -> None:
        """Generate speech through the selected API and play its WAV response."""
        client = self._audio_api()
        speed = float(getattr(self.config.voice, "tts_rate", 150) or 150) / 150.0
        samples, sample_rate = client.synthesize(text, speed=speed)
        if not self.speaking:
            return
        import sounddevice as sd
        if on_level is not None:
            try:
                peak = float(np.max(np.abs(samples))) if samples.size else 0.0
                on_level(max(0.0, min(1.0, peak)))
            except Exception:
                pass
        self._start_interrupt_monitor()
        sd.play(samples, sample_rate, blocking=True)
        self._last_tts_engine = f"API · {client.tts_model}"
        self._release_local_tts()

    def _partial_transcription_loop(self, stop_event=None) -> None:
        """Refresh a rolling-window Whisper hypothesis while the mic is open.

        Whisper is not intrinsically streaming; this intentionally produces
        revisable partial hypotheses from overlapping recent audio windows.
        The final full-utterance transcript remains authoritative.
        """
        # Do not instantiate Faster-Whisper just to display partial text when
        # an API transcription model is configured. The final API request is
        # attempted after recording stops; local Whisper is loaded only on failure.
        if self._audio_api_is_configured("stt"):
            return
        last_signature = None
        stop_event = stop_event or self._partial_stop
        while not stop_event.wait(1.1):
            try:
                with self._audio_lock:
                    frames = list(self._frames)
                if not frames:
                    continue
                import numpy as np
                audio = np.concatenate(frames, axis=0).reshape(-1).astype(np.float32, copy=False)
                if audio.size < int(self.SAMPLE_RATE * 0.8):
                    continue
                # A rolling window bounds repeated inference cost and latency.
                audio = audio[-int(self.SAMPLE_RATE * 7):]
                signature = (audio.size, len(frames))
                if signature == last_signature or float(np.max(np.abs(audio))) < 0.004:
                    continue
                last_signature = signature
                with self._transcribe_lock:
                    model = self._get_model()
                    text = self._transcribe_chunk(model, audio, use_builtin_vad=False)
                callback = self._partial_callback
                if text and callback:
                    callback(text)
            except Exception as exc:
                logger.debug("Live partial transcription skipped: %s", exc)

    def _stop_interrupt_monitor(self) -> None:
        with self._interrupt_lock:
            stream, self._interrupt_stream = self._interrupt_stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _start_interrupt_monitor(self) -> None:
        """Listen for real user speech during TTS and trigger barge-in."""
        if self._interrupt_stream is not None:
            return
        try:
            import numpy as np
            import sounddevice as sd
            vad = self._get_vad()
            session = vad._load()
            state = np.zeros((2, 1, 128), dtype=np.float32)
            context = np.zeros((1, vad.CONTEXT_SAMPLES), dtype=np.float32)
            streak = {"count": 0}
            threshold = float(getattr(self.config.voice, "vad_threshold", 0.5))
            def callback(indata, frames, time_info, status):
                if status or self._interrupt_triggered:
                    return
                current = np.asarray(indata, dtype=np.float32).reshape(-1)
                if current.size != vad.WINDOW_SAMPLES:
                    return
                model_input = np.concatenate((context, current.reshape(1, -1)), axis=1)
                try:
                    outputs = session.run(None, {
                        "input": model_input,
                        "state": state,
                        "sr": np.asarray(vad.SAMPLE_RATE, dtype=np.int64),
                    })
                    probability = float(np.asarray(outputs[0]).reshape(-1)[0])
                    state[:] = np.asarray(outputs[1], dtype=np.float32)
                    context[:] = model_input[:, -vad.CONTEXT_SAMPLES:]
                    streak["count"] = streak["count"] + 1 if probability >= threshold else 0
                    if streak["count"] >= 4:
                        self._interrupt_triggered = True
                        threading.Thread(
                            target=self._handle_voice_interruption,
                            name="ALICE-BargeIn", daemon=True,
                        ).start()
                except Exception:
                    logger.debug("Barge-in VAD inference failed", exc_info=True)
            stream = sd.InputStream(
                device=self.config.voice.microphone_device,
                samplerate=vad.SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=vad.WINDOW_SAMPLES,
                callback=callback,
            )
            with self._interrupt_lock:
                self._interrupt_triggered = False
                self._interrupt_stream = stream
            stream.start()
        except Exception as exc:
            logger.debug("Hands-free interruption monitor unavailable: %s", exc)
            self._stop_interrupt_monitor()

    def _handle_voice_interruption(self) -> None:
        self._stop_interrupt_monitor()
        self.stop_speaking()
        try:
            self.start_listening()
            callback = self._interrupt_callback
            if callback:
                callback()
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Could not begin listening after interruption: %s", exc)

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        if status:
            logger.debug("Microphone stream status: %s", status)
        now = time.monotonic()
        try:
            samples = np.asarray(indata, dtype=np.float32)
            rms = float(np.sqrt(np.mean(np.square(samples))))
        except Exception:
            rms = 0.0
        with self._audio_lock:
            self._frames.append(indata.copy())
            elapsed = now - self._capture_started_at
            base_threshold = float(getattr(self.config.voice, "auto_stop_rms_threshold", 0.006))
            threshold = max(base_threshold, self._noise_floor_rms * 2.5)
            # Brief noise-floor calibration; audio stays buffered so first words are retained.
            # Strong voice energy is still detected during calibration so a short first
            # utterance cannot be mistaken for background noise.
            if elapsed < 0.30 and not self._speech_detected:
                if rms >= max(base_threshold * 1.5, self._noise_floor_rms * 2.5):
                    self._speech_detected = True
                    self._last_voice_at = now
                else:
                    self._noise_floor_rms = (
                        self._noise_floor_rms * 0.9 + min(rms, 0.004) * 0.1
                    )
            elif rms >= threshold:
                self._speech_detected = True
                self._last_voice_at = now
            elif not self._speech_detected:
                self._noise_floor_rms = (
                    self._noise_floor_rms * 0.98 + min(rms, 0.004) * 0.02
                )

    def get_silence_duration_ms(self) -> Optional[int]:
        """Return silence elapsed since the last voice, or None until speech begins."""
        with self._audio_lock:
            if not self.listening or not self._speech_detected or self._last_voice_at is None:
                return None
            return max(0, int((time.monotonic() - self._last_voice_at) * 1000))

    def start_listening(self) -> bool:
        """Open the selected microphone and begin buffering 16 kHz mono audio."""
        if self.mic_muted:
            raise RuntimeError("Microphone is muted. Unmute it in ALICE Settings.")
        if self.listening:
            return True
        if self.speaking:
            self.stop_speaking()
        self._stop_interrupt_monitor()
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise RuntimeError("Microphone support is missing. Reinstall ALICE dependencies.") from exc

        with self._audio_lock:
            self._frames.clear()
            self._capture_started_at = time.monotonic()
            self._noise_floor_rms = 0.002
            self._speech_detected = False
            self._last_voice_at = None
        try:
            self._stream = sd.InputStream(
                device=self.config.voice.microphone_device,
                samplerate=self.SAMPLE_RATE,
                channels=1,
                dtype="float32",
                callback=self._audio_callback,
                blocksize=0,
            )
            self._stream.start()
            self.listening = True
            self.last_error = None
            self._partial_stop.set()
            if self._partial_thread and self._partial_thread.is_alive():
                self._partial_thread.join(timeout=0.15)
            self._partial_stop = threading.Event()
            self._partial_thread = threading.Thread(
                target=self._partial_transcription_loop,
                args=(self._partial_stop,),
                name="ALICE-LiveTranscription", daemon=True,
            )
            self._partial_thread.start()
            logger.info("Microphone capture started")
            return True
        except Exception as exc:
            self._stream = None
            self.last_error = str(exc)
            logger.exception("Could not start microphone capture")
            raise RuntimeError(f"Could not open microphone: {exc}") from exc

    def stop_listening(self) -> bool:
        """Stop capture and retain the in-memory audio for transcription."""
        stream, self._stream = self._stream, None
        self.listening = False
        self._partial_stop.set()
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        logger.info("Microphone capture stopped")
        return True

    def _get_model(self):
        with self._model_lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise RuntimeError(
                        "Speech recognition is not installed. Reinstall ALICE with its voice dependencies."
                    ) from exc
                voice_dir = Path(self.config.data_dir).expanduser() / "voice" / "models"
                voice_dir.mkdir(parents=True, exist_ok=True)
                model_name = str(getattr(self.config.voice, "stt_model", "small") or "small")
                # CPU INT8 is reliable in packaged Windows builds and avoids
                # competing with LM Studio for the laptop's 4 GB of VRAM.
                self._model = WhisperModel(
                    model_name,
                    device="cpu",
                    compute_type="int8",
                    download_root=str(voice_dir),
                    cpu_threads=4,
                )
            return self._model

    def _get_vad(self):
        with self._vad_lock:
            if self._vad is None:
                from alice.voice.vad import SileroVAD
                self._vad = SileroVAD(self.config)
            return self._vad

    @staticmethod
    def _transcribe_chunk(model, audio, *, use_builtin_vad: bool = False) -> str:
        segments, _info = model.transcribe(
            audio,
            beam_size=3,
            vad_filter=use_builtin_vad,
            condition_on_previous_text=False,
        )
        return " ".join(
            segment.text.strip()
            for segment in segments
            if getattr(segment, "text", "").strip()
        ).strip()

    def recognize(self) -> str:
        """Transcribe the last recording, applying Silero VAD before Whisper."""
        if self.listening:
            raise RuntimeError("Stop the microphone recording before transcribing.")
        import numpy as np

        with self._audio_lock:
            frames = list(self._frames)
            self._frames.clear()
        if not frames:
            return ""
        audio = np.concatenate(frames, axis=0).reshape(-1).astype(np.float32, copy=False)
        if audio.size < int(self.SAMPLE_RATE * 0.35):
            return ""
        if float(np.max(np.abs(audio))) < 0.004:
            return ""

        if self._audio_api_is_configured("stt"):
            try:
                client = self._audio_api()
                transcript = client.transcribe(audio, self.SAMPLE_RATE)
                self._release_local_stt()
                self._last_stt_engine = f"API · {client.stt_model}"
                self.last_error = None
                logger.info("Speech recognition completed with audio API (%d characters)", len(transcript))
                return transcript
            except Exception as exc:
                self.last_error = f"Audio API STT failed; switched to local recognition: {exc}"
                logger.warning(self.last_error)

        # This is the first point at which the local STT model is loaded.
        model = self._get_model()
        self._last_stt_engine = f"Faster-Whisper · {getattr(self.config.voice, 'stt_model', 'small')}"
        if bool(getattr(self.config.voice, "voice_activity_detection", True)):
            try:
                speech_chunks = self._get_vad().split_audio(audio)
                if not speech_chunks:
                    logger.info("Silero VAD found no speech in the recording")
                    return ""
                with self._transcribe_lock:
                    transcripts = [
                        self._transcribe_chunk(model, chunk, use_builtin_vad=False)
                        for chunk in speech_chunks
                        if chunk.size >= int(self.SAMPLE_RATE * 0.25)
                    ]
                transcript = " ".join(part for part in transcripts if part).strip()
                logger.info(
                    "Speech recognition completed with Silero VAD (%d chunks, %d characters)",
                    len(speech_chunks),
                    len(transcript),
                )
                # Preserve the exact ASR output. Context-aware correction and
                # command interpretation run in RuntimeWorker, where recent
                # conversation and the installed-app catalog are available.
                return transcript
            except Exception as exc:
                # VAD is optional at runtime: an unavailable download or ONNX
                # runtime falls back to Faster-Whisper's built-in VAD.
                logger.warning(
                    "Silero VAD failed; using Faster-Whisper built-in VAD: %s", exc,
                    exc_info=True,
                )
                self.last_error = f"Silero VAD unavailable; using Whisper VAD: {exc}"

        with self._transcribe_lock:
            transcript = self._transcribe_chunk(model, audio, use_builtin_vad=True)
        logger.info("Speech recognition completed (%d characters)", len(transcript))
        # Preserve the exact ASR output for diagnostics; the voice command
        # stage corrects it after transcription using the local model and app catalog.
        return transcript

    def speak(self, text: str) -> None:
        """Use online TTS first, then lazily load local Kokoro/Piper/SAPI on failure."""
        text = str(text or "").strip()
        if not text:
            return
        with self._tts_lock:
            if self.speaking:
                logger.debug("Ignoring overlapping speech request")
                return
            self.speaking = True
        self.output_audio_level = 0.0
        api_error = None
        try:
            if self._audio_api_is_configured("tts"):
                try:
                    self._play_remote_audio(text)
                    self.last_error = None
                    return
                except Exception as exc:
                    api_error = exc
                    self.last_error = f"Audio API TTS failed; switched to local speech: {exc}"
                    logger.warning(self.last_error)

            from alice.voice.tts import LocalTTS
            if self._tts is None:
                self._tts = LocalTTS(self.config)
            self._start_interrupt_monitor()
            asyncio.run(self._tts.speak(
                text,
                on_level=lambda level: setattr(
                    self, "output_audio_level", max(0.0, min(1.0, float(level)))
                ),
            ))
            self._last_tts_engine = getattr(self._tts, "engine", "local")
            if api_error is not None:
                self.last_error = f"Online TTS unavailable; local fallback used. {api_error}"
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("Text-to-speech failed")
        finally:
            self._stop_interrupt_monitor()
            self.output_audio_level = 0.0
            self.speaking = False

    def speak_stream(self, text_queue, cancel_event) -> None:
        """Use one API synthesis request for a streamed answer, then local streaming fallback."""
        with self._tts_lock:
            if self.speaking:
                logger.debug("Ignoring overlapping streamed speech request")
                return
            self.speaking = True
        self.output_audio_level = 0.0
        api_error = None
        try:
            if self._audio_api_is_configured("tts"):
                parts = []
                while not cancel_event.is_set():
                    try:
                        chunk = text_queue.get(timeout=0.15)
                    except queue.Empty:
                        continue
                    if chunk is None:
                        break
                    chunk = str(chunk).strip()
                    if chunk:
                        parts.append(chunk)
                if cancel_event.is_set():
                    return
                complete_text = " ".join(parts).strip()
                if complete_text:
                    try:
                        self._play_remote_audio(complete_text)
                        self.last_error = None
                        return
                    except Exception as exc:
                        api_error = exc
                        self.last_error = f"Audio API TTS failed; switched to local speech: {exc}"
                        logger.warning(self.last_error)
                # Keep a complete local fallback even if the API failed after
                # the streamed text had already been consumed from the queue.
                fallback_queue = queue.Queue()
                for part in parts:
                    fallback_queue.put(part)
                fallback_queue.put(None)
                text_queue = fallback_queue

            from alice.voice.tts import LocalTTS
            if self._tts is None:
                self._tts = LocalTTS(self.config)
            self._start_interrupt_monitor()
            self._tts.speak_stream(
                text_queue,
                cancel_event,
                on_level=lambda level: setattr(
                    self, "output_audio_level", max(0.0, min(1.0, float(level)))
                ),
            )
            self._last_tts_engine = getattr(self._tts, "engine", "local")
            if api_error is not None:
                self.last_error = f"Online TTS unavailable; local fallback used. {api_error}"
        except Exception as exc:
            self.last_error = str(exc)
            logger.exception("Streamed text-to-speech failed")
        finally:
            self._stop_interrupt_monitor()
            self.output_audio_level = 0.0
            self.speaking = False

    def stop_speaking(self) -> None:
        self._stop_interrupt_monitor()
        if self._tts is not None:
            self._tts.stop()
        # Also stop remote WAV playback, which does not own a LocalTTS instance.
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass
        self.speaking = False
        self.output_audio_level = 0.0

    def set_wake_word(self, wake_word: str) -> bool:
        self.config.voice.wake_word = str(wake_word).strip()
        self.wake_word_active = bool(self.config.voice.wake_word)
        return self.wake_word_active

    def toggle_mute(self) -> bool:
        self.mic_muted = not self.mic_muted
        if self.mic_muted and self.listening:
            self.stop_listening()
        return not self.mic_muted

    def get_status(self) -> Dict[str, Any]:
        return {
            "listening": self.listening,
            "speaking": self.speaking,
            "mic_muted": self.mic_muted,
            "wake_word_active": self.wake_word_active,
            "last_error": self.last_error,
            "buffered_audio": bool(self._frames),
            "vad": "silero" if bool(getattr(self.config.voice, "voice_activity_detection", True)) else "whisper",
            "stt_engine": self._last_stt_engine,
            "tts_engine": self._last_tts_engine if self._tts is None else getattr(self._tts, "engine", self._last_tts_engine),
        }
