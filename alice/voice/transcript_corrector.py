"""Conservative deterministic correction for common voice-command ASR errors."""
from __future__ import annotations

import difflib
import re

# Curated names are intentionally limited to common desktop applications and commands.
APP_NAMES = [
    "Chrome", "Microsoft Edge", "Firefox", "Notepad", "Notepad++", "Calculator",
    "File Explorer", "Visual Studio Code", "VS Code", "Task Manager", "Settings",
    "PowerShell", "Command Prompt", "Terminal", "Paint", "Word", "Excel",
    "PowerPoint", "Discord", "Spotify", "Steam", "LM Studio",
]
ALIASES = {
    "crome": "Chrome", "chrom": "Chrome", "chorome": "Chrome", "google chrome": "Chrome",
    "not pad": "Notepad", "note pad": "Notepad", "notepadd": "Notepad",
    "file explore": "File Explorer", "file explorer": "File Explorer",
    "visual studio code": "Visual Studio Code", "vs code": "VS Code",
}
ACTION = re.compile(r"\b(open|launch|start|run|close|focus|switch to)\s+(.+)$", re.I)


def correct_voice_transcript(text: str) -> str:
    """Fix high-confidence app-name homophones/letter spell-outs without rewriting intent."""
    original = str(text or "").strip()
    if not original:
        return original
    match = ACTION.search(original)
    if not match:
        return original
    action, target = match.group(1), match.group(2).strip().strip(" .!?")
    # ASR often emits individually spaced letters (e.g. "C R O M E").
    compact = re.sub(r"(?i)(?<!\w)(?:[a-z]\s+){2,}[a-z](?!\w)",
                     lambda m: re.sub(r"\s+", "", m.group(0)), target)
    candidate = compact.casefold()
    replacement = ALIASES.get(candidate)
    if replacement is None:
        choices = {name.casefold(): name for name in APP_NAMES}
        nearest = difflib.get_close_matches(candidate, list(choices), n=1, cutoff=0.78)
        if nearest:
            replacement = choices[nearest[0]]
    if replacement:
        return f"{action} {replacement}"
    return original
