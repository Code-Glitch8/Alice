"""Local, privacy-filtered long-term memory for ALICE."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_BLOCKED_PATTERNS = (
    r"\bpassword\b", r"\bpasscode\b", r"\bapi[\s_-]*key\b", r"\baccess[\s_-]*token\b",
    r"\brefresh[\s_-]*token\b", r"\bsecret\b", r"\bprivate[\s_-]*key\b",
    r"\bone[\s_-]*time[\s_-]*password\b", r"\botp\b", r"\brecovery[\s_-]*code\b",
    r"\bverification[\s_-]*code\b", r"\bcredit[\s_-]*card\b", r"\bbank[\s_-]*account\b",
    r"\bhome[\s_-]*address\b", r"\bphone[\s_-]*number\b",
)

# Safe, general-purpose context supplied by the user across earlier ALICE/project
# conversations. This is written only to the local ALICE data directory on first run.
_STARTER_PROFILE = (
    (
        "Development environment",
        "Uses Windows 11 on an HP Victus laptop. Builds software with Python, C++, Kotlin/Android, JavaScript/web technologies, and Arduino.",
        "profile",
    ),
    (
        "Development workflow preferences",
        "Prefers GitHub repositories and GitHub Actions for source control and builds. Values complete implementations, practical step-by-step instructions, and truthful reporting of what was actually tested or built.",
        "preference",
    ),
    (
        "Ongoing projects",
        "Projects include ALICE (a local-first Windows AI assistant), FocusFlow (an Android study-focus app), SnapGPT (a JEE-oriented assistant), DriveLink (vehicle awareness/navigation), Mathematical Orchestra (math and audio visualization), JEE PYQ Studio, and ZCO/NCO preparation tools.",
        "projects",
    ),
    (
        "Study and interests",
        "Interested in programming, building games and software, Class 11 PCM/JEE preparation, and programming olympiad practice.",
        "interests",
    ),
)


class AgentMemory:
    """Atomic JSON-backed key/value memory stored inside ALICE_HOME."""

    def __init__(self, data_dir: str | Path, *, enabled: bool = True, max_entries: int = 100):
        self.path = Path(data_dir).expanduser() / "agent_memory.json"
        self.enabled = bool(enabled)
        self.max_entries = max(10, int(max_entries))

    @staticmethod
    def _text(value: Any, label: str, max_length: int) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError(f"{label} cannot be empty.")
        if len(text) > max_length:
            raise ValueError(f"{label} must be {max_length} characters or fewer.")
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in _BLOCKED_PATTERNS):
            raise ValueError(
                "ALICE memory does not store passwords, credentials, codes, "
                "or sensitive personal/financial details."
            )
        return text

    def seed_starter_profile(self) -> dict[str, Any]:
        """Write a small safe starter profile only when no memory file exists."""
        if not self.enabled:
            return {"status": "blocked", "message": "Memory saving is disabled in ALICE privacy settings."}
        if self.path.exists():
            return {"status": "skipped", "message": "Existing ALICE memory was left unchanged."}

        now = datetime.now(timezone.utc).isoformat()
        items = []
        for key, value, category in _STARTER_PROFILE:
            items.append({
                "key": self._text(key, "Memory title", 80),
                "value": self._text(value, "Memory value", 2000),
                "category": category,
                "updated_at": now,
            })
        self._save(items)
        return {
            "status": "success",
            "message": f"Initialized ALICE's local starter profile with {len(items)} useful facts.",
            "count": len(items),
        }

    def remember(self, key: str, value: str, category: str = "general") -> dict[str, Any]:
        """Create or update a durable non-sensitive memory item."""
        if not self.enabled:
            return {"status": "blocked", "message": "Memory saving is disabled in ALICE privacy settings."}
        safe_key = self._text(key, "Memory title", 80)
        safe_value = self._text(value, "Memory value", 2000)
        safe_category = str(category or "general").strip()[:40] or "general"
        items = self._load()
        now = datetime.now(timezone.utc).isoformat()
        identity = safe_key.casefold()
        items = [item for item in items if str(item.get("key", "")).casefold() != identity]
        items.insert(0, {
            "key": safe_key,
            "value": safe_value,
            "category": safe_category,
            "updated_at": now,
        })
        items = items[:self.max_entries]
        self._save(items)
        return {
            "status": "success",
            "message": f"Saved '{safe_key}' to ALICE's local memory.",
            "key": safe_key,
            "category": safe_category,
        }

    def recall(self, query: str, limit: int = 5) -> dict[str, Any]:
        """Return locally stored items that match a search phrase."""
        if not self.enabled:
            return {"status": "blocked", "message": "Memory access is disabled in ALICE privacy settings.", "memories": []}
        terms = [term.casefold() for term in re.findall(r"[\w-]{2,}", str(query or ""))]
        if not terms:
            return {"status": "error", "message": "Enter a specific memory search phrase.", "memories": []}
        matches = []
        for item in self._load():
            haystack = (
                str(item.get("key", "")) + " " + str(item.get("value", "")) + " "
                + str(item.get("category", "")
            ).casefold()
            score = sum(1 for term in terms if term in haystack)
            if score:
                matches.append((score, item))
        matches.sort(key=lambda pair: pair[0], reverse=True)
        results = [
            {
                "key": item.get("key", ""),
                "value": item.get("value", ""),
                "category": item.get("category", "general"),
                "updated_at": item.get("updated_at", ""),
            }
            for _score, item in matches[:max(1, min(int(limit), 10))]
        ]
        return {
            "status": "success",
            "message": f"Found {len(results)} relevant local memory item(s).",
            "memories": results,
        }

    def list_memories(self, limit: int = 100) -> dict[str, Any]:
        """List saved memory items so the user can inspect ALICE's memory."""
        if not self.enabled:
            return {"status": "blocked", "message": "Memory access is disabled in ALICE privacy settings.", "memories": []}
        items = self._load()[:max(1, min(int(limit), self.max_entries))]
        return {"status": "success", "memories": items, "count": len(items)}

    def forget(self, key: str) -> dict[str, Any]:
        """Delete a memory by its exact title."""
        if not self.enabled:
            return {"status": "blocked", "message": "Memory access is disabled in ALICE privacy settings."}
        safe_key = self._text(key, "Memory title", 80)
        items = self._load()
        remaining = [item for item in items if str(item.get("key", "")).casefold() != safe_key.casefold()]
        if len(remaining) == len(items):
            return {"status": "not_found", "message": f"No memory titled '{safe_key}' was found."}
        self._save(remaining)
        return {"status": "success", "message": f"Forgot '{safe_key}' from ALICE's local memory."}

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            items = payload.get("memories", []) if isinstance(payload, dict) else []
            return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        payload = {"version": 1, "memories": items}
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
