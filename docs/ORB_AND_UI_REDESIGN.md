# ALICE UI redesign, floating Orb and model lifecycle

## New / changed UI files
- `alice/dashboard/theme.py` – palette, type scale, global stylesheet
- `alice/dashboard/main.py` – redesigned dashboard (all original methods kept)
- `alice/dashboard/components/{icons,widgets}.py` – cards, chips, chat, composer, sparkline
- `alice/dashboard/widgets/orb_overlay.py` – floating Orb (QPainter) + `OrbPreferences` (QSettings)
- `alice/dashboard/widgets/animated_background.py` – 15 fps ambient background, paused when inactive
- `alice/dashboard/orb_state.py` – pure state resolution and context-menu rules
- `alice/dashboard/ui_controller.py` – maps real events to the Orb; Orb actions to existing dashboard methods
- `alice/dashboard/model_lifecycle.py` – load / verify / unload controller over the existing `LMStudioAdapter`

No protected file was modified.

## How the Orb works
The Orb owns no runtime, microphone or TTS. `UIController` receives the dashboard's single `VoicePipeline`
and `RuntimeWorker` and listens to their real signals (recording, transcribing, speaking, thinking, response, error).
Orb click calls `Dashboard.toggle_voice()` (the existing record -> transcribe -> send flow).
Listening level is the RMS of the latest real captured frame; when unavailable the Orb shows no level.

Enable/disable: Settings -> Orb Appearance, the sidebar "Show/Hide Orb" button, the tray menu, or Orb right-click -> Hide Orb.
Hiding the Orb never exits ALICE.

## States
OFF, STARTING, LOADING MODEL, READY (idle), LISTENING, THINKING, SPEAKING, SUCCESS, ERROR, STOPPING, EJECTING.

## Model lifecycle rules
- Opening the dashboard or Windows with the Orb disabled/hidden never loads the model.
- Launching/showing the Orb (including the configured Orb auto-launch at ALICE startup) triggers model load and verification. If the Orb is not configured to auto-launch, showing it later starts the model.
- Clicking an OFF Orb / Start ALICE / Load Model: connect, reuse an already-loaded model or load it, then verify via the LM Studio model list before showing READY.
- Power Off / voice shutdown (including "turn off", "cut it", and "shut down"): stop mic and speech, wait for an active request (up to 30 s), explicitly unload and verify, then OFF. If the request does not finish, keep the model loaded and show ERROR rather than unloading underneath it.
- Orb auto-hide unloads only a model ALICE loaded itself, unless the user explicitly uses Unload Model or Power Off.
- Voice phrases only match whole utterances (e.g. "turn off Alice", "shut down", "cut it", "power off", "eject the model"). They never call any Windows shutdown API.
- Hiding the Orb unloads (ALICE-loaded models only) when "Unload the model when the Orb is hidden" is on (default).

## Windows manual test procedure
1. Unload every model in LM Studio, start its server. Launch ALICE with Orb auto-launch enabled: states go STARTING -> LOADING MODEL -> READY; LM Studio shows the model loaded once. With Orb auto-launch disabled, confirm dashboard startup leaves the model unloaded.
2. Hide and show the Orb: showing it starts/loads the model; repeated launch must not create a duplicate instance.
3. Click again twice quickly / use Start ALICE: no second instance appears.
4. Click Orb, speak, click Orb: LISTENING -> THINKING -> SPEAKING (enable "Speak replies") -> SUCCESS -> READY.
5. Say "turn off Alice" (or type nothing; speak it through the Orb): Orb goes STOPPING -> EJECTING -> OFF and LM Studio shows the model unloaded. Windows stays on.
6. Load the model manually in LM Studio first, then Start ALICE: model is reused; Power Off leaves it loaded; "Eject the model" unloads it.
7. Drag the Orb across monitors and to the screen edge; restart ALICE; position/size/opacity persist.
8. Test at 100/125/150% display scaling.
9. Settings: change values, Save, restart, confirm persistence; confirm delete/move still prompts.

## Known limitations
- Hotkey/wake word start recording, but the existing flow still needs a click to stop it (no silence auto-stop), so a fully hands-free "turn off Alice" needs that existing step.
- Idle auto-unload in `RuntimeManager` is unchanged; the Orb re-checks the model after each request.
- `tests/test_reliability_fixes.py` and 3 app-resolver tests need Windows (`winreg`) and were not runnable on the Linux dev container.
