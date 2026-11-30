#!/usr/bin/env python3
"""Local neural speech synthesis for ALICE.

Kokoro is the preferred voice. Piper is the offline fallback when its voice pack
is installed, and Windows SAPI is the final compatibility fallback.
Kokoro model assets are downloaded once into ALICE_HOME/voice/models.
"""
from __future__ import annotations

import asyncio
import gc
import logging
import os
import queue
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.request import Request, urlopen

import numpy as np

logger = logging.getLogger(__name__)


class LocalTTS:
    """Kokoro-first local TTS with Piper and Windows SAPI fallbacks."""

    KOKORO_MODEL_URL = (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
        "model-files-v1.1/kokoro-v1.0.onnx"
    )
    KOKORO_VOICES_URL = (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/"
        "model-files-v1.1/voices-v1.0.bin"
    )

    def __init__(self, config: Any):
        self.config = config
        self.engine = "kokoro"
        self.voice = str(getattr(config.voice, "tts_voice", "af_heart") or "af_heart")
        self.rate = int(getattr(config.voice, "tts_rate", 150))
        self._kokoro = None
        self._kokoro_lock = threading.Lock()
        self._speaking_lock = threading.Lock()
        self._speaking = False
        self._sapi_engine = None
        self._process: Optional[subprocess.Popen] = None
        self._output_stream = None
        self._active_cancel_event: Optional[threading.Event] = None
        self.last_error: Optional[str] = None

    async def speak(self, text: str, on_level=None) -> None:
        """Speak one utterance through the same audio-level-aware output path."""
        text = str(text or "").strip()
        if not text:
            return
        sentences = queue.Queue()
        sentences.put(text)
        sentences.put(None)
        cancel_event = threading.Event()
        await asyncio.to_thread(
            self.speak_stream, sentences, cancel_event, on_level
        )

    def _speak_sync(self, text: str) -> None:
        failures: list[str] = []
        for engine_name, engine in (
            ("Kokoro", self._speak_kokoro),
            ("Piper", self._speak_piper_if_available),
            ("Windows SAPI", self._speak_sapi),
        ):
            try:
                engine(text)
                self.engine = engine_name.lower().replace(" ", "_")
                self.last_error = None
                return
            except Exception as exc:
                failures.append(f"{engine_name}: {exc}")
                logger.warning("%s TTS unavailable: %s", engine_name, exc, exc_info=True)

        self.last_error = "All local speech engines failed. " + " | ".join(failures)
        raise RuntimeError(self.last_error)

    @property
    def model_dir(self) -> Path:
        path = Path(self.config.data_dir).expanduser() / "voice" / "models"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _download_asset(self, url: str, destination: Path, minimum_size: int) -> Path:
        if destination.is_file() and destination.stat().st_size >= minimum_size:
            return destination

        temporary = destination.with_suffix(destination.suffix + ".part")
        request = Request(url, headers={"User-Agent": "ALICE-Desktop/1.0"})
        logger.info("Downloading local speech model asset: %s", destination.name)
        try:
            with urlopen(request, timeout=120) as response, temporary.open("wb") as output:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
            if temporary.stat().st_size < minimum_size:
                raise RuntimeError(
                    f"Downloaded {destination.name} is incomplete "
                    f"({temporary.stat().st_size} bytes)."
                )
            os.replace(temporary, destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return destination

    def _kokoro_paths(self) -> tuple[Path, Path]:
        model_path = self.model_dir / "kokoro-v1.0.onnx"
        voices_path = self.model_dir / "voices-v1.0.bin"
        # The release contains a full-precision model plus a compact voice bank.
        # Download at first use rather than inflating the Windows installer.
        self._download_asset(self.KOKORO_MODEL_URL, model_path, 50_000_000)
        self._download_asset(self.KOKORO_VOICES_URL, voices_path, 1_000_000)
        return model_path, voices_path

    def _get_kokoro(self):
        with self._kokoro_lock:
            if self._kokoro is not None:
                return self._kokoro
            try:
                from kokoro_onnx import Kokoro
            except ImportError as exc:
                raise RuntimeError(
                    "Kokoro is not installed. Reinstall ALICE with kokoro-onnx."
                ) from exc

            model_path, voices_path = self._kokoro_paths()
            self._kokoro = Kokoro(str(model_path), str(voices_path))
            logger.info("Kokoro neural TTS model loaded")
            return self._kokoro

    def _speak_kokoro(self, text: str) -> None:
        import sounddevice as sd

        kokoro = self._get_kokoro()
        voice_name = str(
            getattr(self.config.voice, "tts_voice", "af_heart") or "af_heart"
        )
        language = str(
            getattr(self.config.voice, "tts_language", "en-us") or "en-us"
        )
        available = kokoro.get_voices()
        if voice_name not in available:
            raise ValueError(
                f"Kokoro voice '{voice_name}' is unavailable. "
                f"Available voices include: {', '.join(available[:8])}"
            )

        speed = max(0.5, min(2.0, float(self.config.voice.tts_rate) / 150.0))
        audio, sample_rate = kokoro.create(
            text,
            voice=voice_name,
            speed=speed,
            lang=language,
        )
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            raise RuntimeError("Kokoro returned empty audio.")
        # Keep the samples in memory; no temporary audio files are created.
        sd.play(samples, int(sample_rate), blocking=True)


    def _prepare_stream_segment(self, text: str, disabled_engines: set[str]) -> Dict[str, Any]:
        """Synthesize one sentence without playing it."""
        import numpy as np

        if "kokoro" not in disabled_engines:
            try:
                kokoro = self._get_kokoro()
                voice_name = str(getattr(self.config.voice, "tts_voice", "af_heart") or "af_heart")
                language = str(getattr(self.config.voice, "tts_language", "en-us") or "en-us")
                available = kokoro.get_voices()
                if voice_name not in available:
                    raise ValueError(f"Kokoro voice '{voice_name}' is unavailable for streaming.")
                speed = max(0.5, min(2.0, float(self.config.voice.tts_rate) / 150.0))
                audio, sample_rate = kokoro.create(text, voice=voice_name, speed=speed, lang=language)
                samples = np.asarray(audio, dtype=np.float32).reshape(-1, 1)
                if samples.size == 0:
                    raise RuntimeError("Kokoro returned empty audio.")
                self.engine = "kokoro"
                return {"text": text, "samples": np.ascontiguousarray(samples), "sample_rate": int(sample_rate)}
            except Exception as exc:
                disabled_engines.add("kokoro")
                logger.warning("Kokoro streaming synthesis unavailable: %s", exc)

        if "piper" not in disabled_engines:
            wav_path = None
            try:
                model_path = self._find_piper_model()
                if model_path is None:
                    raise RuntimeError("No Piper voice is installed.")
                from piper import PiperVoice
                voice = PiperVoice.load(str(model_path))
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                    wav_path = handle.name
                with wave.open(wav_path, "wb") as output:
                    voice.synthesize_wav(text, output)
                with wave.open(wav_path, "rb") as source:
                    channels = source.getnchannels()
                    sample_rate = source.getframerate()
                    width = source.getsampwidth()
                    frames = source.readframes(source.getnframes())
                if width == 2:
                    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                elif width == 4:
                    samples = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
                else:
                    raise RuntimeError(f"Unsupported Piper sample width: {width}")
                samples = samples.reshape(-1, channels)
                if samples.size == 0:
                    raise RuntimeError("Piper returned empty audio.")
                self.engine = "piper"
                return {"text": text, "samples": np.ascontiguousarray(samples), "sample_rate": int(sample_rate)}
            except Exception as exc:
                disabled_engines.add("piper")
                logger.warning("Piper streaming synthesis unavailable: %s", exc)
            finally:
                if wav_path:
                    try:
                        os.unlink(wav_path)
                    except OSError:
                        pass
        return {"text": text, "sapi": True}

    def speak_stream(self, text_queue, cancel_event, on_level=None) -> None:
        """Play queued sentences with two synthesized segments kept ahead."""
        with self._speaking_lock:
            if self._speaking:
                logger.warning("TTS is already speaking; ignoring overlapping stream")
                return
            self._speaking = True
            self._active_cancel_event = cancel_event
        try:
            self._speak_stream_sync(text_queue, cancel_event, on_level=on_level)
        finally:
            with self._speaking_lock:
                self._speaking = False
                if self._active_cancel_event is cancel_event:
                    self._active_cancel_event = None
            if on_level:
                try:
                    on_level(0.0)
                except Exception:
                    logger.debug("Could not reset streamed audio level", exc_info=True)

    def _speak_stream_sync(self, text_queue, cancel_event, on_level=None) -> None:
        import numpy as np
        import sounddevice as sd

        prepared = queue.Queue(maxsize=2)
        initial_buffer_ready = threading.Event()
        disabled_engines: set[str] = set()

        def put_prepared(item) -> bool:
            while not cancel_event.is_set():
                try:
                    prepared.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False

        def produce_audio() -> None:
            generated = 0
            try:
                while not cancel_event.is_set():
                    try:
                        sentence = text_queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if sentence is None:
                        break
                    sentence = str(sentence or "").strip()
                    if not sentence:
                        continue
                    item = self._prepare_stream_segment(sentence, disabled_engines)
                    if not put_prepared(item):
                        break
                    generated += 1
                    if generated >= 2:
                        initial_buffer_ready.set()
            except Exception:
                logger.exception("Streamed speech synthesis failed")
            finally:
                initial_buffer_ready.set()
                put_prepared(None)

        producer = threading.Thread(target=produce_audio, name="ALICE-TTS-Prefetch", daemon=True)
        producer.start()
        output = None
        output_format = None

        def close_output() -> None:
            nonlocal output, output_format
            if output is not None:
                try:
                    output.stop()
                except Exception:
                    pass
                try:
                    output.close()
                except Exception:
                    logger.debug("Could not close streamed audio output", exc_info=True)
            output = None
            output_format = None
            self._output_stream = None

        try:
            while not initial_buffer_ready.wait(0.1):
                if cancel_event.is_set():
                    return
            while not cancel_event.is_set():
                try:
                    item = prepared.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                if item.get("sapi"):
                    close_output()
                    try:
                        self._speak_sapi(item["text"])
                    except Exception as exc:
                        self.last_error = str(exc)
                        logger.warning("Windows SAPI streamed fallback failed: %s", exc)
                    continue

                samples = np.asarray(item["samples"], dtype=np.float32)
                if samples.ndim == 1:
                    samples = samples.reshape(-1, 1)
                if samples.size == 0:
                    continue
                sample_rate = int(item["sample_rate"])
                channels = int(samples.shape[1])
                signature = (sample_rate, channels)
                if output is None or output_format != signature:
                    close_output()
                    try:
                        output = sd.OutputStream(samplerate=sample_rate, channels=channels, dtype="float32", blocksize=0)
                        output.start()
                        self._output_stream = output
                        output_format = signature
                    except Exception as exc:
                        output = None
                        output_format = None
                        self.last_error = str(exc)
                        logger.warning("Continuous audio output unavailable: %s", exc)
                        try:
                            self._speak_sapi(item["text"])
                        except Exception:
                            logger.exception("Speech fallback failed")
                        continue

                block_frames = max(1, int(sample_rate * 0.05))
                for offset in range(0, samples.shape[0], block_frames):
                    if cancel_event.is_set():
                        break
                    block = np.ascontiguousarray(samples[offset:offset + block_frames])
                    try:
                        output.write(block)
                    except Exception as exc:
                        if cancel_event.is_set():
                            break
                        self.last_error = str(exc)
                        logger.warning("Audio stream write failed: %s", exc)
                        close_output()
                        try:
                            self._speak_sapi(item["text"])
                        except Exception:
                            logger.exception("Speech fallback failed")
                        break
                    if on_level:
                        try:
                            rms = float(np.sqrt(np.mean(np.square(block))))
                            on_level(min(1.0, rms * 5.5))
                        except Exception:
                            logger.debug("Audio level callback failed", exc_info=True)
                if on_level and not cancel_event.is_set():
                    try:
                        on_level(0.0)
                    except Exception:
                        pass
        finally:
            close_output()
            if cancel_event.is_set():
                try:
                    sd.stop()
                except Exception:
                    pass
            producer.join(timeout=1.0)

    def _find_piper_model(self) -> Optional[Path]:
        configured = str(getattr(self.config.voice, "tts_model_path", "") or "").strip()
        candidates: list[Path] = []
        if configured:
            candidates.append(Path(os.path.expandvars(os.path.expanduser(configured))))
        for folder in (
            self.model_dir,
            Path(self.config.data_dir).expanduser() / "voice" / "voices",
            Path(self.config.data_dir).expanduser() / "voices",
        ):
            if folder.exists():
                candidates.extend(sorted(folder.glob("*.onnx")))

        for candidate in candidates:
            if candidate.is_file() and candidate.suffix.lower() == ".onnx":
                metadata = candidate.with_suffix(candidate.suffix + ".json")
                if metadata.is_file():
                    return candidate
                logger.warning("Ignoring Piper model without metadata sidecar: %s", candidate)
        return None

    def _speak_piper_if_available(self, text: str) -> None:
        model_path = self._find_piper_model()
        if model_path is None:
            raise RuntimeError(
                "No Piper voice is installed. Add a Piper .onnx model and its "
                "matching .onnx.json file under ALICE/voice/models."
            )
        self._speak_piper(text, model_path)

    def _speak_piper(self, text: str, model_path: Path) -> None:
        import sounddevice as sd
        from piper import PiperVoice

        voice = PiperVoice.load(str(model_path))
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
            wav_path = handle.name
        try:
            with wave.open(wav_path, "wb") as output:
                voice.synthesize_wav(text, output)
            with wave.open(wav_path, "rb") as source:
                channels = source.getnchannels()
                rate = source.getframerate()
                width = source.getsampwidth()
                frames = source.readframes(source.getnframes())
            if width == 2:
                audio = np.frombuffer(frames, dtype=np.int16)
            elif width == 4:
                audio = np.frombuffer(frames, dtype=np.int32)
            else:
                raise RuntimeError(f"Unsupported Piper sample width: {width}")
            if channels > 1:
                audio = audio.reshape(-1, channels)
            sd.play(audio, rate, blocking=True)
        finally:
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def _speak_sapi(self, text: str) -> None:
        try:
            import pyttsx3
        except ImportError as exc:
            raise RuntimeError("Windows SAPI fallback is unavailable (pyttsx3 missing).") from exc

        pythoncom = None
        engine = None
        try:
            if os.name == "nt":
                import pythoncom as _pythoncom
                pythoncom = _pythoncom
                pythoncom.CoInitialize()
            engine = pyttsx3.init()
            self._sapi_engine = engine
            engine.setProperty("rate", self.rate)
            engine.say(text)
            engine.runAndWait()
        finally:
            if engine is not None:
                try:
                    engine.stop()
                except Exception:
                    logger.debug("Could not dispose SAPI engine", exc_info=True)
            self._sapi_engine = None
            if pythoncom is not None:
                pythoncom.CoUninitialize()

    def stop(self) -> None:
        cancel_event = self._active_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            logger.debug("Could not stop sounddevice playback", exc_info=True)
        stream = self._output_stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                logger.debug("Could not abort continuous audio output", exc_info=True)
        if self._sapi_engine is not None:
            try:
                self._sapi_engine.stop()
            except Exception:
                logger.debug("Could not stop Windows SAPI playback", exc_info=True)
        if self._process and self._process.poll() is None:
            self._process.terminate()
        self._process = None

    def unload(self) -> None:
        """Release cached neural voice weights after the remote TTS path recovers."""
        self.stop()
        with self._kokoro_lock:
            had_model = self._kokoro is not None
            self._kokoro = None
        if had_model:
            gc.collect()
            logger.info("Unloaded local Kokoro model after audio API recovery")

    def get_voice_info(self) -> Dict[str, Any]:
        return {
            "engine": self.engine,
            "voice": str(getattr(self.config.voice, "tts_voice", "af_heart")),
            "language": str(getattr(self.config.voice, "tts_language", "en-us")),
            "rate": self.rate,
            "kokoro_model": str(self.model_dir / "kokoro-v1.0.onnx"),
            "kokoro_ready": self._kokoro is not None,
            "piper_model": str(self._find_piper_model() or ""),
            "fallback": "Piper, then Windows SAPI",
            "last_error": self.last_error,
        }


# Backwards-compatible import name used by older ALICE code.
PiperTTS = LocalTTS
