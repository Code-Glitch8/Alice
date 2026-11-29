"""Background asyncio runtime bridge for the PySide6 desktop dashboard."""
from __future__ import annotations

import asyncio
import threading
from typing import Any

from PySide6.QtCore import QThread, Signal

from alice.core.application import AliceApplication


class RuntimeWorker(QThread):
    """Own ALICE's asyncio runtime on a dedicated thread.

    Qt widgets never block while LM Studio is loading or tools are executing.
    """

    ready = Signal(bool, str)
    response = Signal(str)
    response_delta = Signal(str)
    error = Signal(str)
    state_changed = Signal(str)
    hotkey_activated = Signal()
    omen_key_activated = Signal()
    wake_transcript = Signal(str)
    wake_word_paused = Signal()
    confirmation_requested = Signal(str, object)
    voice_diagnostics = Signal(object)

    def __init__(self, config: Any, parent=None):
        super().__init__(parent)
        self.config = config
        self.loop: asyncio.AbstractEventLoop | None = None
        self.runtime: AliceApplication | None = None
        self.history: list[dict[str, str]] = []
        self._stopping = False
        self._active_future = None
        self.wake_detector = None
        self._voice_command_interpreter = None
        self.wake_word_enabled = bool(
            getattr(config.voice, "wake_word_enabled", False)
            and not getattr(config.voice, "mute", False)
        )

    def run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.runtime = AliceApplication(self.config)
            self.runtime.permission_confirmation_callback = self._confirm_category_b
            self.runtime.event_bus.subscribe(
                "OMEN_KEY_PRESSED", lambda _event: self.omen_key_activated.emit()
            )
            self.runtime.event_bus.subscribe(
                "VOICE_HOTKEY_PRESSED", lambda _event: self.hotkey_activated.emit()
            )
            try:
                connected = self.loop.run_until_complete(self.runtime.initialize())
                provider_name = (
                    "API provider" if str(getattr(self.config.ai, "provider_mode", "offline")).lower() == "api"
                    else "LM Studio"
                )
                detail = (
                    f"Connected to {provider_name}. The model loads when you send the first message."
                    if connected
                    else (self.runtime.ai_adapter.last_error or f"{provider_name} is not available.")
                )
                self.runtime.agent_progress_callback = (
                    lambda phase, message: self.state_changed.emit(
                        f"Agent · {phase}" + (f": {message}" if message else "")
                    )
                )
                self.ready.emit(bool(connected), detail)
                self.state_changed.emit("Connected" if connected else "Offline")
            except Exception as exc:
                self.ready.emit(False, str(exc))
                self.state_changed.emit("Offline")

            if self.wake_word_enabled:
                try:
                    from alice.voice.wake_word import WakeWordDetector
                    self.wake_detector = WakeWordDetector(self.config)
                    self.wake_detector.set_callback(self._on_wake_word_detected)
                    self.wake_detector.start()
                except Exception as exc:
                    self.error.emit(f"Wake-word monitor could not start: {exc}")

            self.loop.run_forever()
        finally:
            if self.wake_detector is not None:
                try:
                    self.loop.run_until_complete(self.wake_detector.stop_async())
                except Exception as exc:
                    self.error.emit(f"Wake-word shutdown warning: {exc}")
            if self.runtime is not None:
                try:
                    self.loop.run_until_complete(self.runtime.shutdown_async())
                except Exception as exc:
                    self.error.emit(f"Shutdown warning: {exc}")
            self.loop.close()
            self.loop = None
            self.state_changed.emit("Stopped")

    def send_message(self, message: str) -> None:
        self._queue_message(message, correct_voice=False)

    def send_voice_message(self, message: str) -> None:
        """Correct a voice transcript locally before routing it to the assistant."""
        self._queue_message(message, correct_voice=True)

    def _queue_message(self, message: str, *, correct_voice: bool) -> None:
        text = message.strip()
        if not text or not self.loop or not self.loop.is_running() or self._stopping:
            self.error.emit("ALICE is still starting or is shutting down. Please try again.")
            return
        self._active_future = asyncio.run_coroutine_threadsafe(self._send_message(text, correct_voice=correct_voice), self.loop)

    async def _send_message(self, message: str, *, correct_voice: bool = False) -> None:
        if self.runtime is None:
            self.error.emit("The ALICE runtime did not initialize.")
            return
        self.state_changed.emit("Thinking")
        diagnostics = None
        original_voice_message = message
        model_available = True
        offline_app_command = False
        try:
            if not self.runtime.initialized:
                try:
                    runtime_started = await self.runtime.runtime.start()
                except Exception:
                    runtime_started = False
                if runtime_started:
                    self.runtime.initialized = True
                    self.runtime.running = True
                elif correct_voice:
                    # A voice app command can still use the local Windows catalog
                    # and the existing legacy planner/tool dispatcher without LM Studio.
                    model_available = False
                else:
                    provider_name = "API provider" if str(getattr(self.config.ai, "provider_mode", "offline")).lower() == "api" else "LM Studio"
                    raise RuntimeError(
                        self.runtime.ai_adapter.last_error or f"Could not connect to {provider_name}."
                    )

            if model_available:
                try:
                    model_available = bool(await self.runtime.runtime.load_model())
                except Exception:
                    model_available = False
                if not model_available and not correct_voice:
                    raise RuntimeError(
                        self.runtime.ai_adapter.last_error or "Could not load the configured model from the selected provider."
                    )

            if correct_voice:
                try:
                    from alice.voice.app_command import VoiceAppCommandInterpreter
                    if self._voice_command_interpreter is None:
                        self._voice_command_interpreter = VoiceAppCommandInterpreter(self.config)
                    interpretation = await self._voice_command_interpreter.interpret(
                        original_voice_message,
                        history=self.history,
                        application=self.runtime,
                    )
                    diagnostics = interpretation.get("diagnostics")
                    if interpretation.get("handled"):
                        reply = interpretation.get("reply")
                        if reply:
                            self.history.append({"role": "user", "content": original_voice_message})
                            self.history.append({"role": "assistant", "content": str(reply)})
                            if diagnostics is not None:
                                diagnostics["execution_result"] = str(reply)
                                self.voice_diagnostics.emit(diagnostics)
                            self.response.emit(str(reply))
                            self.state_changed.emit("Connected")
                            return
                        canonical_command = interpretation.get("canonical_command")
                        if canonical_command:
                            # Only a catalog-matched display name reaches ALICE's
                            # existing planner and permission-aware open_app tool.
                            message = str(canonical_command)
                            offline_app_command = not model_available
                    else:
                        if model_available:
                            message = await self.runtime.correct_voice_transcript(message)
                        else:
                            from alice.voice.transcript_corrector import correct_voice_transcript
                            message = correct_voice_transcript(message)
                        if diagnostics is not None:
                            diagnostics["corrected_transcript"] = message
                            diagnostics["execution_result"] = "routed to the normal assistant pipeline"
                except Exception:
                    # Intent parsing is an enhancement, not a dependency. Preserve the
                    # previous correction and assistant behavior if it fails.
                    try:
                        if model_available:
                            message = await self.runtime.correct_voice_transcript(message)
                        else:
                            from alice.voice.transcript_corrector import correct_voice_transcript
                            message = correct_voice_transcript(message)
                    except Exception:
                        pass
                    if diagnostics is None:
                        diagnostics = {
                            "original_transcript": original_voice_message,
                            "corrected_transcript": message,
                            "intent": "fallback",
                            "extracted_application": "",
                            "matched_application": "",
                            "confidence": 0.0,
                            "match_method": "legacy_voice_fallback",
                            "execution_result": "routed to the normal assistant pipeline",
                        }
                if diagnostics is not None:
                    self.voice_diagnostics.emit(diagnostics)

            self.history.append({"role": "user", "content": message})
            if offline_app_command:
                # Offline voice launch still uses the established legacy planner,
                # permission checks and tool dispatcher; it does not spawn a
                # separate process or execute AI-generated shell commands.
                steps = self.runtime.task_planner.legacy_planner.plan(message)
                answer = await self.runtime._execute_planned_tasks(
                    self.history, message, [], planned_steps=steps
                )
            else:
                answer = await self.runtime.chat_with_tools(self.history, on_delta=self.response_delta.emit)
            answer = (answer or "").strip()
            if not answer:
                answer = "The model returned an empty response. Please try again."
            self.history.append({"role": "assistant", "content": answer})
            if diagnostics is not None:
                diagnostics["execution_result"] = answer
                self.voice_diagnostics.emit(diagnostics)
            self.response.emit(answer)
            self.state_changed.emit("Connected")
        except asyncio.CancelledError:
            if self.history and self.history[-1].get("role") == "user":
                self.history.pop()
            self.state_changed.emit("Connected")
            return
        except Exception as exc:
            if self.history and self.history[-1].get("role") == "user":
                self.history.pop()
            if diagnostics is not None:
                diagnostics["execution_result"] = f"error: {exc}"
                self.voice_diagnostics.emit(diagnostics)
            self.error.emit(str(exc))
            self.state_changed.emit("Error")

    def cancel_current_response(self) -> None:
        """Cancel ALICE's active response task without stopping the app runtime."""
        future = self._active_future
        if future is not None and not future.done():
            future.cancel()

    def _on_wake_word_detected(self, transcript: str = "") -> None:
        # If the same utterance contains words after the wake phrase, keep and
        # route that transcript instead of discarding the command while opening
        # a second recording window.
        if (
            transcript
            and self.wake_detector is not None
            and self.wake_detector.has_trailing_speech(
                transcript, self.config.voice.wake_word
            )
        ):
            self.wake_transcript.emit(transcript.strip())
            return
        self.hotkey_activated.emit()

    def pause_wake_word(self) -> None:
        if not self.loop or not self.loop.is_running():
            self.wake_word_paused.emit()
            return
        asyncio.run_coroutine_threadsafe(self._pause_wake_word(), self.loop)

    async def _pause_wake_word(self) -> None:
        if self.wake_detector is not None:
            await self.wake_detector.stop_async()
        self.wake_word_paused.emit()

    def suspend_wake_word(self):
        """Pause wake-word capture and return a Future for worker-thread coordination."""
        if self.loop and self.loop.is_running():
            return asyncio.run_coroutine_threadsafe(self._suspend_wake_word(), self.loop)
        return None

    async def _suspend_wake_word(self) -> None:
        if self.wake_detector is not None and self.wake_detector.listening:
            try:
                await self.wake_detector.stop_async()
            except Exception as exc:
                self.error.emit(f"Wake-word monitor could not pause for speech: {exc}")

    def resume_wake_word(self) -> None:
        if not self.wake_word_enabled or self._stopping:
            return
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(self._resume_wake_word(), self.loop)

    async def _resume_wake_word(self) -> None:
        if self.wake_detector is not None and not self.wake_detector.listening:
            try:
                await self.wake_detector.start_async()
            except Exception as exc:
                self.error.emit(f"Wake-word monitor could not resume: {exc}")

    async def _confirm_category_b(
        self, tool_name: str, description: str
    ) -> bool:
        """Request a user decision on the GUI thread; timeout means deny."""
        payload = {"event": threading.Event(), "approved": False}
        self.confirmation_requested.emit(
            f"ALICE wants to perform: {description} (tool: {tool_name}). Allow?",
            payload,
        )
        completed = await asyncio.to_thread(payload["event"].wait, 120)
        return bool(completed and payload["approved"])

    def stop(self) -> None:
        self._stopping = True
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.wait(15000)
