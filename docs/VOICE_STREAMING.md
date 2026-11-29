# ALICE live voice: implementation and test notes

## What this branch adds

- Live partial transcription: while the microphone is open, ALICE repeatedly transcribes a bounded, overlapping recent audio window with the existing Faster-Whisper model and updates the editable composer. These are revisable hypotheses; the complete recording is still transcribed at the end and remains authoritative.
- Natural barge-in: while ALICE speaks, a separate 16 kHz microphone stream runs Silero VAD. Sustained speech detection stops current playback and opens the existing microphone pipeline so the user can speak. The dashboard then switches to its normal recording state.
- Streaming answers: informational/chat prompts use LM Studio's existing streaming endpoint. Text deltas update one live chat bubble. When voice replies are enabled, ALICE waits for two synthesized sentences, then plays them through one continuously open audio stream while a producer keeps the two-segment audio buffer filled with the next sentences.
- Desktop actions remain on the existing planner/tool path. Explicit open/create/search/move/delete requests are not sent through the no-tools streaming path. Permission checks and action verification remain in place.

## Important limitations

- Faster-Whisper is not a native streaming recognizer. Live text is a rolling-window approximation, not stable token-by-token recognition. It can revise words and the final transcript can differ.
- The offline wake detector now forwards words spoken after the wake phrase in the same 2.56-second recognition window, so commands such as "Alice stop" can be handled without waiting for a second recording.
- Streaming response mode is used for common informational/chat intents. Explicit desktop actions continue to use the existing tool/planner path so streaming cannot bypass tool permissions.
- TTS is still synthesized sentence by sentence by the local Kokoro/Piper engines, not by a single continuous neural decoder. The two-segment prefetch queue and persistent output stream remove most sentence-boundary device-start pauses; single-utterance action replies use the same output-level path. Windows SAPI remains a compatibility fallback and may have audible gaps.
- Barge-in uses VAD, not acoustic echo cancellation. Loudspeaker playback can sometimes be mistaken for user speech. Headphones can reduce false interruptions. The monitor is best-effort and falls back to ordinary click-to-talk if the input device or VAD is unavailable.
- A canceled Python async task may not forcibly stop an already-running synchronous network read inside a worker thread. The UI stops accepting/displaying the canceled response, but the local inference server may finish its in-flight generation.

## Local model choice

Default remains Faster-Whisper small on CPU INT8. This preserves VRAM for LM Studio and is a practical multilingual/offline choice on modest GPUs. The RTX 3050 4 GB is not a good target for loading both a large ASR model and the chat model on GPU simultaneously.

Alternative options to evaluate later:

- sherpa-onnx streaming Zipformer: true incremental online ASR with partial hypotheses. Better architectural fit for low-latency captions, but model/language selection and packaging need evaluation for English/Hindi/code-switching.
- Qwen3-ASR 0.6B: a particularly interesting next candidate because the Qwen team documents unified offline/streaming inference and Hindi among its supported languages. It may offer a better English/Hindi/code-switching fit than older small streaming Zipformer examples, but the PyTorch/Transformers runtime, model size, CPU latency, and Windows packaging must be benchmarked before adoption.
- NVIDIA Parakeet multilingual: potentially strong recognition and includes Hindi among its documented languages, but its larger model/runtime footprint is a less convenient fit for this machine and for keeping the local chat model responsive.
- whisper.cpp: efficient quantized Whisper inference, particularly attractive on CPU, but adds a different native runtime/integration and does not make Whisper itself a true streaming model.
- Cloud real-time speech models: can provide more natural audio-native turn taking, but add network dependence, usage costs, and audio sent to a provider; not the default for ALICE's local-first design.

Do not replace Faster-Whisper until a fixed test set of ALICE commands and conversational speech has been evaluated in English, Hindi, and mixed-language speech on the target Windows laptop.

## Required validation

Run the complete Windows Actions workflow on this branch:

1. Python 3.11 and 3.12 dependency install, compileall, and full pytest suite.
2. PyInstaller desktop build.
3. Inno Setup installer build and portable ZIP upload.

Then perform hardware tests on Windows with LM Studio and a real microphone/speaker:

1. Ask a question and confirm the live transcript updates before pressing Stop.
2. Stop recording and verify the final transcript is sent once, without duplicated words/messages.
3. Enable spoken replies; confirm the first sentence begins before the complete answer has finished generating.
4. Speak over ALICE; confirm playback stops, recording starts, and the new utterance is sent after Stop.
5. Repeat with speakers and headphones to check false barge-in triggers.
6. Say "open Notepad" and confirm the app opens; say "create a folder named ALICE Voice Test on my Desktop" and verify the folder exists.
7. Test a denied permission, missing application, invalid path, disconnected LM Studio, and microphone unavailable case. ALICE must report failure rather than claim success.
8. Confirm the Orb, model power/ejection, wake word, and normal typed chat still work.
9. Confirm closing the dashboard leaves a visible Orb running; hiding the Orb does not unload the model by default.
10. Say "Alice stop" and "Alice turn off"; verify playback/listening stop, the model unloads, the local LM Studio server stops, and the Orb returns to OFF. Confirm an ordinary sentence mentioning shutdown does not trigger this action.
11. While speaking, confirm the Orb core pulse and equalizer bars respond to real output amplitude and settle when playback ends.

Do not claim real microphone, speaker, or application launch tests passed based only on mocked tests or GitHub Actions.

## Hands-free capture and OMEN key

- Saying the configured wake phrase starts microphone capture automatically. The same capture path is used by the manual microphone button and wake-phrase activation.
- ALICE waits until speech has actually been detected, then automatically stops and submits the recording after 2.5 seconds of silence. Leading silence alone does not stop a recording.
- The HP OMEN hardware event is handled separately from voice activation: while ALICE is running in the background, pressing the OMEN key restores the dashboard. A fully exited ALICE process cannot receive hardware events; enable Windows sign-in startup and keep ALICE in the tray to make the key available after sign-in.
