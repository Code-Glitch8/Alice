"""Select the configured LLM backend without changing ALICE's local tools."""
from __future__ import annotations
from typing import Any
from .lmstudio_adapter import LMStudioAdapter
from .openai_compatible_adapter import OpenAICompatibleAdapter

def create_ai_adapter(config: Any):
    """Create exactly the configured provider; never silently fall back."""
    mode = str(getattr(getattr(config, "ai", None), "provider_mode", "offline") or "offline").lower()
    if mode in {"api", "cloud", "remote"}:
        return OpenAICompatibleAdapter(config)
    if mode in {"offline", "local", "lmstudio", "lm_studio"}:
        return LMStudioAdapter(config)
    raise ValueError(f"Unsupported ALICE provider mode: {mode}")
