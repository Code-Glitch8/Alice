from types import SimpleNamespace

from alice.voice.wake_word import WakeWordDetector


def test_wake_phrase_matches_case_insensitively():
    config = SimpleNamespace(
        voice=SimpleNamespace(wake_word="alice"),
        data_dir=".",
    )
    detector = WakeWordDetector(config)
    assert detector._contains_phrase("Hey ALICE, open the dashboard", "alice")


def test_wake_phrase_requires_whole_word_match():
    assert not WakeWordDetector._contains_phrase("palice", "alice")


def test_multi_word_wake_phrase():
    assert WakeWordDetector._contains_phrase(
        "hello hey jarvis please listen", "hey jarvis"
    )


def test_wake_phrase_can_carry_a_command_in_the_same_utterance():
    assert WakeWordDetector.has_trailing_speech("Alice stop", "alice")
    assert WakeWordDetector.has_trailing_speech("Hey Alice, turn off", "alice")
    assert WakeWordDetector.has_trailing_speech("Hey Jarvis open Chrome", "hey jarvis")
    assert not WakeWordDetector.has_trailing_speech("Hey Alice", "alice")
