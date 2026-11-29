import asyncio
import json
from types import SimpleNamespace

import pytest

from alice.voice.app_command import VoiceAppCommandInterpreter, extract_application_target
from alice.voice.transcript_corrector import correct_voice_transcript


class FakeEngine:
    APP_ALIASES = {
        "youtube": "https://www.youtube.com",
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "gemini": "https://gemini.google.com/app",
        "calculator": "calc.exe",
        "microsoft edge": "msedge.exe",
    }

    def __init__(self):
        self.launched_candidates = []

    def list_installed_apps(self):
        return [
            {"name": "YouTube", "path": self.APP_ALIASES["youtube"], "type": "alias"},
            {"name": "Chrome", "path": "chrome.exe", "type": "alias"},
            {"name": "Google Chrome", "path": "chrome.exe", "type": "registry"},
            {"name": "Gemini", "path": self.APP_ALIASES["gemini"], "type": "alias"},
            {"name": "Calculator", "path": "calc.exe", "type": "alias"},
            {"name": "Microsoft Edge", "path": "msedge.exe", "type": "alias"},
        ]

    def _resolve_app(self, name):
        self.launched_candidates.append(name)
        key = str(name).casefold()
        if key in self.APP_ALIASES:
            command = self.APP_ALIASES[key]
            return command, "protocol" if command.startswith("http") else "exe"
        return None, None


class FakeRuntime:
    def __init__(self, response):
        self.response = response
        self.messages = None

    async def chat(self, messages, tools=None):
        self.messages = messages
        return self.response


class FakeApplication:
    def __init__(self, response):
        self.runtime = FakeRuntime(response)


@pytest.mark.parametrize(
    ("transcript", "expected"),
    [
        ("Open YouTube", "YouTube"),
        ("You open it", "YouTube"),
        ("You to open it", "YouTube"),
        ("Can you open YouTube for me?", "YouTube"),
        ("Open C R O M E", "Chrome"),
        ("Launch Google Chrome", "Google Chrome"),
        ("Open Gemini", "Gemini"),
        ("I want to use Calculator", "Calculator"),
        ("Start Microsoft Edge", "Microsoft Edge"),
    ],
)
def test_voice_app_intent_and_entity_are_grounded_in_catalog(transcript, expected):
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": expected,
        "arguments": [],
        "complete": True,
        "confidence": 0.98,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret(transcript, application=FakeApplication(response))
    )

    assert result["handled"] is True
    assert result["matched_application"] == expected
    assert result["canonical_command"] == f"Open {expected}"
    assert result["diagnostics"]["original_transcript"] == transcript
    assert engine.launched_candidates[-1] == expected


def test_natural_pronoun_transcript_uses_words_before_open_as_app_name():
    assert extract_application_target("You open it") == "You"
    assert extract_application_target("You to open it") == "You to"


def test_speech_correction_handles_spelled_and_phonetic_names_separately():
    assert correct_voice_transcript("Open C R O M E") == "Open Chrome"
    assert correct_voice_transcript("open gem in AI") == "open Gemini"


def test_unknown_not_installed_application_is_not_guessed_or_launched():
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": "not-a-real-installed-application.exe",
        "arguments": [],
        "complete": True,
        "confidence": 0.99,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret(
            "Open an application that is not installed",
            application=FakeApplication(response),
        )
    )

    assert result["handled"] is True
    assert result["matched_application"] is None
    assert result["canonical_command"] is None
    assert "couldn't find" in result["reply"].lower()
    assert engine.launched_candidates == []


def test_model_cannot_inject_an_executable_path():
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": r"C:\Windows\System32\cmd.exe",
        "arguments": [],
        "complete": True,
        "confidence": 1.0,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret("Open Chrome", application=FakeApplication(response))
    )

    assert result["matched_application"] == "Chrome"
    assert result["canonical_command"] == "Open Chrome"
    assert r"C:\Windows\System32\cmd.exe" not in engine.launched_candidates


def test_full_voice_worker_routes_only_canonical_matched_name_to_existing_planner():
    from alice.dashboard.runtime_worker import RuntimeWorker

    class FakeManager:
        async def start(self):
            return True

        async def load_model(self):
            return True

    class FakeAlice:
        def __init__(self):
            self.initialized = False
            self.running = False
            self.runtime = FakeManager()
            self.ai_adapter = SimpleNamespace(last_error="")
            self.received_history = None

        async def chat_with_tools(self, history, on_delta=None):
            self.received_history = list(history)
            return "Opened YouTube."

        async def correct_voice_transcript(self, text):
            return text

    class FakeInterpreter:
        async def interpret(self, transcript, *, history, application):
            assert transcript == "you to open it"
            return {
                "handled": True,
                "reply": None,
                "canonical_command": "Open YouTube",
                "diagnostics": {
                    "original_transcript": transcript,
                    "corrected_transcript": "Open YouTube",
                    "intent": "open_application",
                    "extracted_application": "you to",
                    "matched_application": "YouTube",
                    "confidence": 0.96,
                    "match_method": "spoken_alias",
                    "execution_result": "awaiting execution",
                },
            }

    config = SimpleNamespace(
        voice=SimpleNamespace(mute=False, wake_word_enabled=False)
    )
    worker = RuntimeWorker(config)
    alice = FakeAlice()
    worker.runtime = alice
    worker._voice_command_interpreter = FakeInterpreter()

    asyncio.run(worker._send_message("you to open it", correct_voice=True))

    assert alice.received_history[0]["content"] == "Open YouTube"
    assert alice.received_history[-1]["role"] == "assistant"
    assert alice.received_history[-1]["content"] == "Opened YouTube."


def test_voice_app_launch_uses_legacy_permission_pipeline_without_local_model():
    from alice.dashboard.runtime_worker import RuntimeWorker

    class OfflineManager:
        async def start(self):
            return False

        async def load_model(self):
            raise AssertionError("Do not try to load a model after runtime startup failed")

    class LegacyPlanner:
        def __init__(self):
            self.request = None

        def plan(self, request):
            self.request = request
            return [SimpleNamespace(tool_name="open_app")]

    class FakeAlice:
        def __init__(self):
            self.initialized = False
            self.running = False
            self.runtime = OfflineManager()
            self.ai_adapter = SimpleNamespace(last_error="LM Studio is unavailable")
            self.task_planner = SimpleNamespace(legacy_planner=LegacyPlanner())
            self.executed_steps = None

        async def _execute_planned_tasks(self, history, content, tool_calls, planned_steps=None):
            self.executed_steps = planned_steps
            return "Completed 1 of 1 planned step(s)."

    class OfflineInterpreter:
        async def interpret(self, transcript, *, history, application):
            return {
                "handled": True,
                "reply": None,
                "canonical_command": "Open Chrome",
                "diagnostics": {
                    "original_transcript": transcript,
                    "corrected_transcript": "Open Chrome",
                    "intent": "open_application",
                    "extracted_application": "crome",
                    "matched_application": "Chrome",
                    "confidence": 0.94,
                    "match_method": "spoken_alias",
                    "execution_result": "awaiting execution",
                },
            }

    config = SimpleNamespace(
        voice=SimpleNamespace(mute=False, wake_word_enabled=False)
    )
    worker = RuntimeWorker(config)
    alice = FakeAlice()
    worker.runtime = alice
    worker._voice_command_interpreter = OfflineInterpreter()

    asyncio.run(worker._send_message("open crome", correct_voice=True))

    assert alice.task_planner.legacy_planner.request == "Open Chrome"
    assert alice.executed_steps is not None
    assert worker.history[-1]["content"] == "Completed 1 of 1 planned step(s)."


def test_moderate_model_confidence_requests_confirmation_without_launching():
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": "Calculator",
        "arguments": [],
        "complete": True,
        "confidence": 0.74,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret("Open Calculator", application=FakeApplication(response))
    )

    assert result["handled"] is True
    assert result["canonical_command"] is None
    assert "did you mean" in result["reply"].lower()
    assert engine.launched_candidates == []


def test_question_about_opening_an_app_is_not_misclassified_as_a_launch_command():
    assert extract_application_target("Should I open YouTube?") is None
    assert extract_application_target("How do I open YouTube?") is None
    assert extract_application_target("Can you open YouTube for me?") == "YouTube"


def test_explanatory_and_compound_commands_stay_in_the_existing_general_pipeline():
    assert extract_application_target("Tell me how to open YouTube") is None
    assert extract_application_target("Open Chrome and open YouTube") is None


def test_real_application_names_starting_with_the_are_not_truncated():
    assert extract_application_target("Open The Sims 4") == "The Sims 4"


def test_pronoun_only_open_uses_previous_conversation_context():
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": "Google Chrome",
        "arguments": [],
        "complete": True,
        "confidence": 0.97,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret(
            "Open it",
            history=[{"role": "user", "content": "I was using Google Chrome."}],
            application=FakeApplication(response),
        )
    )
    assert extract_application_target("Open it") == "it"
    assert result["matched_application"] == "Google Chrome"


def test_open_it_without_a_resolvable_context_asks_for_clarification():
    engine = FakeEngine()
    response = json.dumps({
        "intent": "open_application",
        "application": None,
        "arguments": [],
        "complete": False,
        "confidence": 0.99,
    })
    interpreter = VoiceAppCommandInterpreter(
        SimpleNamespace(), engine_factory=lambda: engine
    )
    result = asyncio.run(
        interpreter.interpret("Could you open it?", application=FakeApplication(response))
    )
    assert result["reply"].startswith("Which application")
    assert engine.launched_candidates == []
