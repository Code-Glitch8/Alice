"""Context-aware, registry-grounded interpretation of voice application commands.

The model may suggest an application *name* only. Every name is matched against the
local installed-app catalog and re-resolved by ComputerEngine before it is routed
through ALICE's existing permission-aware open_app tool.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from difflib import SequenceMatcher
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_ACTION = re.compile(r"\b(open|launch|start|run|use|switch\s+to)\b", re.IGNORECASE)
_SPELLED_LETTERS = re.compile(r"(?<![A-Za-z])(?:[A-Za-z]\s+){2,}[A-Za-z](?![A-Za-z])")
_PRONOUN_TARGETS = {"it", "this", "that", "the app", "the application", "it for me"}
_TRAILING_POLITENESS = re.compile(
    r"\s+(?:for me|please|now|thanks|thank you|in my browser|in the browser)\s*[.!?]*$",
    re.IGNORECASE,
)
_MULTI_ACTION = re.compile(
    r"\b(?:and then|then|and)\s+(?:search|type|write|click|download|create|close|move|delete|open|launch|start|run|use)\b",
    re.IGNORECASE,
)
_NON_COMMAND_PREFIX = re.compile(
    r"^(?:should\s+(?:i|we)|can\s+i|could\s+i|would\s+(?:i|we)|"
    r"do\s+you\s+think|how\s+(?:do|can|should)\s+i|"
    r"do\s+you\s+know\s+how\s+to|tell\s+me\s+how\s+to|"
    r"(?:can|could)\s+you\s+(?:tell\s+me|explain))\b",
    re.IGNORECASE,
)

# These are spoken-name corrections, not executable aliases. The canonical name
# must still exist in the discovered catalog and resolve through ComputerEngine.
SPOKEN_ALIASES = {
    "you": "YouTube",
    "you to": "YouTube",
    "you tube": "YouTube",
    "utube": "YouTube",
    "u tube": "YouTube",
    "crome": "Chrome",
    "crom": "Chrome",
    "chrom": "Chrome",
    "chorome": "Chrome",
    "chrome browser": "Chrome",
    "google chrome": "Google Chrome",
    "gem in ai": "Gemini",
    "gemini ai": "Gemini",
    "google gemini": "Gemini",
    "edge browser": "Microsoft Edge",
    "edge": "Microsoft Edge",
    "calc": "Calculator",
    "note pad": "Notepad",
    "not pad": "Notepad",
    "file explore": "File Explorer",
}

_DISPLAY_NAMES = {
    "youtube": "YouTube",
    "chrome": "Chrome",
    "googlechrome": "Google Chrome",
    "gemini": "Gemini",
    "microsoftedge": "Microsoft Edge",
    "firefox": "Firefox",
    "calculator": "Calculator",
    "notepad": "Notepad",
    "notepadplusplus": "Notepad++",
    "fileexplorer": "File Explorer",
    "visualstudiocode": "Visual Studio Code",
    "vscode": "VS Code",
    "lmstudio": "LM Studio",
    "taskmanager": "Task Manager",
    "commandprompt": "Command Prompt",
    "windowsterminal": "Windows Terminal",
    "terminal": "Terminal",
}


def normalize_app_name(value: str) -> str:
    """Normalize a name for comparison, keeping only alphanumeric characters."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _compact_spelled_letters(value: str) -> str:
    """Join clearly spelled-out letter sequences without rewriting normal words."""
    return _SPELLED_LETTERS.sub(
        lambda match: re.sub(r"\s+", "", match.group(0)),
        str(value or ""),
    )


def extract_application_target(transcript: str) -> Optional[str]:
    """Extract the likely app-name phrase from natural launch wording."""
    original = str(transcript or "").strip()
    match = _ACTION.search(original)
    if not match or _NON_COMMAND_PREFIX.match(original):
        return None

    before = original[:match.start()].strip(" ,.!?:;-")
    after = original[match.end():].strip(" ,.!?:;-")
    if _MULTI_ACTION.search(after):
        return None

    target = _TRAILING_POLITENESS.sub("", after).strip(" ,.!?:;-")
    # Keep real product names beginning with "The" or "My" intact; the
    # matcher can still ignore conversational articles when appropriate.
    target = re.sub(r"^(?:please\s+)", "", target, flags=re.IGNORECASE).strip()

    # ASR commonly renders "you to open it" or "you open it". In this
    # construction, the words before "open" are the corrupted app name.
    pronoun_target = (
        not target
        or normalize_app_name(target) in {
            normalize_app_name(item) for item in _PRONOUN_TARGETS
        }
    )
    if pronoun_target:
        # Remove conversational request prefixes but preserve corrupted app
        # names such as "you to" and "you" for the YouTube alias matcher.
        before_app = re.sub(
            r"^(?:(?:can|could|would)\s+you|please)\s*", "",
            before, flags=re.IGNORECASE,
        ).strip()
        # Keep "it" when there is no app-name phrase. The local model can then
        # resolve it against recent conversation history.
        target = before_app or "it"

    target = _compact_spelled_letters(target)
    # Keep real product names beginning with "The" or "My" intact; the
    # matcher can still ignore conversational articles when appropriate.
    target = re.sub(r"^(?:please\s+)", "", target, flags=re.IGNORECASE).strip()
    if not target and pronoun_target:
        target = "it"
    return target or None


class VoiceAppCommandInterpreter:
    """Understand a voice launch request, match it, and return a safe canonical command."""

    def __init__(
        self,
        config: Any,
        engine_factory: Optional[Callable[[], Any]] = None,
        *,
        cache_seconds: float = 60.0,
        model_timeout: float = 12.0,
    ) -> None:
        self.config = config
        self._engine_factory = engine_factory
        self._engine = None
        self._catalog: list[str] = []
        self._catalog_at = 0.0
        self._cache_seconds = max(0.0, float(cache_seconds))
        self._model_timeout = max(1.0, float(model_timeout))

    def _get_engine(self):
        if self._engine is None:
            if self._engine_factory is not None:
                self._engine = self._engine_factory()
            else:
                from alice.computer.engine import ComputerEngine
                self._engine = ComputerEngine(self.config)
        return self._engine

    def _get_catalog(self) -> list[str]:
        now = time.monotonic()
        if self._catalog and now - self._catalog_at < self._cache_seconds:
            return list(self._catalog)

        engine = self._get_engine()
        names: dict[str, str] = {}

        def add(value: Any) -> None:
            name = str(value or "").strip()
            if not name:
                return
            normalized = normalize_app_name(name)
            if not normalized:
                return
            pretty = _DISPLAY_NAMES.get(normalized, name)
            # Keep the first display label from the installed inventory.
            names.setdefault(normalized, pretty)

        try:
            for record in engine.list_installed_apps():
                if isinstance(record, dict):
                    add(record.get("name"))
        except Exception:
            logger.warning("Installed-application inventory could not be refreshed", exc_info=True)

        # The engine's alias registry contains fixed Windows launch identifiers
        # (and explicit web-app shortcuts), not model-generated executable paths.
        for alias in getattr(engine, "APP_ALIASES", {}):
            add(alias)

        self._catalog = sorted(names.values(), key=str.casefold)
        self._catalog_at = now
        return list(self._catalog)

    def _resolve_launchable(self, name: str) -> bool:
        """Verify the candidate using ALICE's resolver; never accept a model path."""
        try:
            command, command_type = self._get_engine()._resolve_app(name)
            if not command or command_type not in {"exe", "protocol", "msc", "explorer"}:
                return False
            # _resolve_app owns the trust decision. This guard rejects empty and
            # malformed return values without interpreting model-supplied paths.
            return isinstance(command, str) and bool(command.strip())
        except Exception:
            logger.debug("Could not verify application candidate %r", name, exc_info=True)
            return False

    @staticmethod
    def _best_candidate(query: str, candidates: list[str]) -> tuple[Optional[str], float, str, list[str]]:
        compacted = _compact_spelled_letters(query)
        normalized = normalize_app_name(compacted)
        if not normalized:
            return None, 0.0, "empty", []

        alias = SPOKEN_ALIASES.get(compacted.casefold().strip())
        if alias:
            alias_norm = normalize_app_name(alias)
            exact = [name for name in candidates if normalize_app_name(name) == alias_norm]
            if not exact and alias_norm == "chrome":
                exact = [name for name in candidates if normalize_app_name(name) == "googlechrome"]
            if exact:
                return exact[0], 0.96, "spoken_alias", exact[:3]

        exact = [name for name in candidates if normalize_app_name(name) == normalized]
        if exact:
            return exact[0], 0.99, "exact", exact[:3]

        # Compare against spoken aliases attached to every installed candidate.
        scored: list[tuple[float, str]] = []
        for name in candidates:
            labels = [name]
            labels.extend(
                spoken for spoken, canonical in SPOKEN_ALIASES.items()
                if normalize_app_name(canonical) == normalize_app_name(name)
            )
            score = max(
                SequenceMatcher(None, normalized, normalize_app_name(label)).ratio()
                for label in labels
            )
            if score >= 0.70:
                scored.append((score, name))

        scored.sort(key=lambda item: (-item[0], item[1].casefold()))
        if not scored:
            return None, 0.0, "no_match", []
        best_score, best_name = scored[0]
        alternatives = [
            name for score, name in scored
            if best_score - score < 0.045 and normalize_app_name(name) != normalize_app_name(best_name)
        ]
        if alternatives:
            return None, best_score, "ambiguous", [best_name, *alternatives[:2]]
        if len(normalized) < 4 or best_score < 0.82:
            return None, best_score, "low_confidence", [best_name]
        return best_name, best_score, "fuzzy", [best_name]

    async def _ask_local_model(
        self,
        transcript: str,
        target: str,
        candidates: list[str],
        history: list[dict[str, Any]],
        application: Any,
    ) -> dict[str, Any]:
        """Ask LM Studio for intent and an app name only; treat all output as untrusted."""
        runtime = getattr(application, "runtime", None)
        chat = getattr(runtime, "chat", None)
        if not callable(chat) or getattr(runtime, "model_loaded", None) is False:
            # RuntimeWorker already attempted a model load. Do not retry a failed
            # load here; the deterministic catalog matcher remains available offline.
            return {}

        recent = []
        for item in history[-6:]:
            if isinstance(item, dict) and item.get("role") in {"user", "assistant"}:
                content = str(item.get("content") or "").strip()
                if content:
                    recent.append({"role": item["role"], "content": content[-240:]})

        payload = {
            "raw_transcript": str(transcript or ""),
            "deterministic_target": target,
            "installed_application_names": candidates[:100],
            "recent_conversation": recent,
        }
        prompt = (
            "Interpret this Windows voice command. Decide whether it asks to open or launch "
            "an application. Resolve speech-recognition errors using the transcript, context, "
            "and installed application names. Return ONLY one JSON object with keys "
            "intent, application, arguments, complete, confidence. Use intent "
            "'open_application' for a launch request; otherwise use 'other'. The application "
            "must be one exact name from installed_application_names or null. Never return "
            "an executable path, URL, shell command, or invented app. If uncertain, set "
            "application to null and lower confidence.\n\n"
            + json.dumps(payload, ensure_ascii=False)
        )
        try:
            response = await asyncio.wait_for(
                chat([
                    {"role": "system", "content": "You are ALICE's local voice-command intent and entity parser. Output valid JSON only."},
                    {"role": "user", "content": prompt},
                ], tools=None),
                timeout=self._model_timeout,
            )
            if isinstance(response, dict):
                response = response.get("content") or response.get("text") or response
            if isinstance(response, dict):
                return response
            text = str(response or "").strip()
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                return {}
            parsed = json.loads(text[start:end + 1])
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.info("Local app-intent inference unavailable; using registry matcher: %s", exc)
            return {}

    @staticmethod
    def _result(
        *,
        handled: bool,
        original: str,
        target: Optional[str],
        corrected: str,
        intent: str,
        matched: Optional[str],
        confidence: float,
        method: str,
        reply: Optional[str] = None,
        canonical_command: Optional[str] = None,
        alternatives: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        diagnostics = {
            "original_transcript": original,
            "corrected_transcript": corrected,
            "intent": intent,
            "extracted_application": target or "",
            "matched_application": matched or "",
            "confidence": round(float(confidence), 3),
            "match_method": method,
            "execution_result": "awaiting execution" if canonical_command else (reply or "not executed"),
        }
        return {
            "handled": handled,
            "reply": reply,
            "canonical_command": canonical_command,
            "corrected_transcript": corrected,
            "matched_application": matched,
            "confidence": float(confidence),
            "alternatives": alternatives or [],
            "diagnostics": diagnostics,
        }

    async def interpret(
        self,
        transcript: str,
        *,
        history: Optional[list[dict[str, Any]]] = None,
        application: Any = None,
    ) -> dict[str, Any]:
        """Return handled=False for non-app commands, otherwise a safe launch or reply."""
        original = str(transcript or "").strip()
        target = extract_application_target(original)
        if not target:
            return self._result(
                handled=False, original=original, target=None, corrected=original,
                intent="other", matched=None, confidence=0.0, method="not_app_command",
            )

        candidates = self._get_catalog()
        normalized_target = normalize_app_name(
            re.sub(r"^(?:the|my)\s+", "", target, flags=re.IGNORECASE)
        )
        if normalized_target == "browser":
            preferred = ("Chrome", "Google Chrome", "Microsoft Edge", "Firefox", "Brave", "Opera")
            for preferred_name in preferred:
                candidate = next(
                    (name for name in candidates if normalize_app_name(name) == normalize_app_name(preferred_name)),
                    None,
                )
                if candidate and self._resolve_launchable(candidate):
                    return self._result(
                        handled=True, original=original, target=target,
                        corrected=f"Open {candidate}", intent="open_application",
                        matched=candidate, confidence=0.92, method="default_browser",
                        canonical_command=f"Open {candidate}",
                    )

        deterministic_name, deterministic_score, deterministic_method, alternatives = self._best_candidate(
            target, candidates
        )
        model_data = await self._ask_local_model(
            original, target, candidates, history or [], application
        ) if application is not None else {}

        model_intent = str(model_data.get("intent") or "").casefold()
        model_name = model_data.get("application")
        model_confidence = model_data.get("confidence")
        try:
            model_confidence = max(0.0, min(1.0, float(model_confidence)))
        except (TypeError, ValueError):
            model_confidence = None

        chosen_name = None
        chosen_score = 0.0
        chosen_method = deterministic_method
        chosen_alternatives = alternatives

        if model_intent in {"open_application", "open_app", "launch_application"} and isinstance(model_name, str):
            suggested, score, method, suggestions = self._best_candidate(model_name, candidates)
            # Accept the model's choice only when the chosen display name maps
            # back to the real installed catalog and its confidence is adequate.
            if suggested and (model_confidence is None or model_confidence >= 0.72):
                chosen_name, chosen_score, chosen_method = suggested, score, "local_model+" + method
                if model_confidence is not None:
                    chosen_score = min(chosen_score, max(0.72, model_confidence))
                chosen_alternatives = suggestions

        if chosen_name is None and deterministic_name:
            chosen_name, chosen_score, chosen_method = (
                deterministic_name, deterministic_score, deterministic_method
            )
            chosen_alternatives = alternatives

        if chosen_name and chosen_score >= 0.82:
            if self._resolve_launchable(chosen_name):
                return self._result(
                    handled=True, original=original, target=target,
                    corrected=f"Open {chosen_name}", intent="open_application",
                    matched=chosen_name, confidence=chosen_score, method=chosen_method,
                    canonical_command=f"Open {chosen_name}",
                )
            # A catalog label without a verified launch identifier is not runnable.

        if chosen_alternatives and (
            deterministic_method == "ambiguous" or chosen_method == "ambiguous"
        ):
            reply = "I found more than one close application match: " + ", ".join(chosen_alternatives[:3]) + ". Which one should I open?"
            return self._result(
                handled=True, original=original, target=target, corrected=original,
                intent="open_application", matched=None, confidence=chosen_score or deterministic_score,
                method="ambiguous", reply=reply, alternatives=chosen_alternatives,
            )

        if chosen_name and 0.68 <= chosen_score < 0.82:
            reply = f"Did you mean {chosen_name}? Please confirm the application before I open it."
            return self._result(
                handled=True, original=original, target=target, corrected=original,
                intent="open_application", matched=None, confidence=chosen_score,
                method="moderate_confidence", reply=reply, alternatives=[chosen_name],
            )

        if deterministic_method == "low_confidence" and chosen_alternatives:
            suggestion = chosen_alternatives[0]
            reply = f"I may have heard {suggestion}. Is that the application you meant?"
            return self._result(
                handled=True, original=original, target=target, corrected=original,
                intent="open_application", matched=None, confidence=deterministic_score,
                method="moderate_confidence", reply=reply, alternatives=chosen_alternatives,
            )

        if normalize_app_name(target) in {"it", "this", "that", "theapp", "theapplication"}:
            reply = "Which application are you referring to? I could not identify it from the recent conversation."
            return self._result(
                handled=True, original=original, target=target, corrected=original,
                intent="open_application", matched=None, confidence=0.0,
                method="missing_context", reply=reply,
            )

        reply = (
            f"I couldn't find '{target}' among the launchable applications on this PC. "
            "Check that it is installed, or tell me its exact application name."
        )
        return self._result(
            handled=True, original=original, target=target, corrected=original,
            intent="open_application", matched=None,
            confidence=chosen_score or deterministic_score, method="not_installed_or_unverified",
            reply=reply,
        )
