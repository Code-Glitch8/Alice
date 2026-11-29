"""Conservative deterministic correction for common voice-command ASR errors."""
from __future__ import annotations

import difflib
import re

# This list is a lightweight first pass. The voice app-command interpreter also
# consults the dynamically discovered Windows application catalog.
APP_NAMES = [
    "YouTube", "Chrome", "Google Chrome", "Microsoft Edge", "Firefox", "Gemini",
    "Notepad", "Notepad++", "Calculator", "File Explorer", "Visual Studio Code",
    "VS Code", "Task Manager", "Settings", "PowerShell", "Command Prompt",
    "Terminal", "Paint", "Word", "Excel", "PowerPoint", "Discord", "Spotify",
    "Steam", "LM Studio",
]
ALIASES = {
    "you tube": "YouTube", "you to": "YouTube", "utube": "YouTube",
    "crome": "Chrome", "crom": "Chrome", "chrom": "Chrome", "chorome": "Chrome",
    "google chrome": "Google Chrome", "chrome browser": "Chrome",
    "not pad": "Notepad", "note pad": "Notepad", "notepadd": "Notepad",
    "file explore": "File Explorer", "file explorer": "File Explorer",
    "visual studio code": "Visual Studio Code", "vs code": "VS Code",
    "gem in ai": "Gemini", "gemini ai": "Gemini", "google gemini": "Gemini",
}
ACTION = re.compile(r"\b(open|launch|start|run|close|focus|switch to|use)\s+(.+)$", re.I)
SPELLED_LETTERS = re.compile(r"(?<![A-Za-z])(?:[A-Za-z]\s+){2,}[A-Za-z](?![A-Za-z])")


def correct_voice_transcript(text: str) -> str:
    """Fix high-confidence app-name homophones/letter spell-outs without rewriting intent."""
    original = str(text or "").strip()
    if not original:
        return original
    match = ACTION.search(original)
    if not match:
        return original
    action, target = match.group(1), match.group(2).strip().strip(" .!?")
    target = SPELLED_LETTERS.sub(
        lambda item: re.sub(r"\s+", "", item.group(0)), target
    )
    candidate = target.casefold()
    replacement = ALIASES.get(candidate)
    if replacement is None:
        choices = {name.casefold(): name for name in APP_NAMES}
        nearest = difflib.get_close_matches(candidate, list(choices), n=1, cutoff=0.78)
        if nearest:
            replacement = choices[nearest[0]]
    if replacement:
        return f"{action} {replacement}"
    return original
