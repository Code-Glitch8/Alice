from alice.voice.transcript_corrector import correct_voice_transcript


def test_corrects_spelled_out_chrome_in_open_command():
    assert correct_voice_transcript("Open C R O M E") == "Open Chrome"


def test_corrects_common_asr_misspelling_in_app_context():
    assert correct_voice_transcript("open crome") == "open Chrome"


def test_does_not_rewrite_unrelated_freeform_speech():
    text = "I saw a crome object in the museum"
    assert correct_voice_transcript(text) == text


def test_does_not_guess_when_target_is_not_a_known_app():
    text = "open my custom project folder"
    assert correct_voice_transcript(text) == text
