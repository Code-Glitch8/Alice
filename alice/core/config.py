#!/usr/bin/env python3
"""Configuration management for ALICE."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional
from dataclasses import dataclass, field, asdict


def default_alice_home() -> Path:
    configured = os.getenv("ALICE_HOME")
    if configured:
        return Path(os.path.expandvars(os.path.expanduser(configured)))
    if os.name == "nt":
        return Path(os.getenv("ALICE_HOME", r"D:\Alice"))
    return Path.home() / ".alice"


@dataclass
class AIConfig:
    runtime: str = "lmstudio"
    # LM Studio returns the authoritative model key via GET /api/v1/models.
    # This fuzzy label selects the downloaded Qwen 3.5 4B model when present.
    model_name: str = "qwen3.5-4b"
    model_path: str = ""
    base_url: str = "http://127.0.0.1:1234"
    api_token: str = ""
    lms_cli: str = ""
    auto_start_server: bool = True
    startup_timeout: int = 30
    request_timeout: int = 180
    context_length: int = 8192
    gpu_layers: int = -1
    cpu_offload: bool = True
    idle_timeout: int = 300
    auto_load: bool = False
    auto_start_runtime: bool = True
    temperature: float = 0.7
    max_tokens: int = 3072
    # Provider selection changes only LLM inference; desktop tools always execute locally.
    provider_mode: str = "offline"  # offline | FreeLLMAPI (OpenAI-compatible local gateway)
    api_base_url: str = "http://localhost:3001/v1"
    api_model: str = "auto"
    api_key_protected: str = ""  # Windows DPAPI ciphertext; never store a raw key here.
    api_timeout: int = 45
    api_supports_tools: bool = True


@dataclass
class VoiceConfig:
    wake_word: str = "alice"
    wake_word_enabled: bool = True
    stt_engine: str = "faster-whisper"
    stt_model: str = "small"
    tts_engine: str = "kokoro"
    tts_voice: str = "af_heart"
    tts_language: str = "en-us"
    tts_model_path: str = ""
    tts_rate: int = 150
    microphone_device: Optional[int] = None
    mute: bool = False
    voice_activity_detection: bool = True
    vad_threshold: float = 0.5
    vad_min_silence_ms: int = 220
    auto_stop_silence_ms: int = 2500
    auto_stop_rms_threshold: float = 0.006
    # Dedicated audio providers are independent of the main chat/agent LLM.
    # A blank model ID disables that remote capability and keeps local fallback.
    audio_api_enabled: bool = True
    audio_api_base_url: str = "http://localhost:3001/v1"
    audio_api_key_protected: str = ""  # Windows DPAPI ciphertext.
    audio_stt_model: str = ""
    audio_tts_model: str = ""
    audio_tts_voice: str = ""
    audio_api_timeout: int = 45


def get_windows_known_folder_path(folder_id: str) -> Optional[Path]:
    """Resolve a Windows Known Folder using SHGetKnownFolderPath.

    The API returns an allocated PWSTR through an output pointer (not into a
    caller-provided fixed-size buffer). Always release that allocation with
    CoTaskMemFree. This also respects OneDrive and other folder redirections.
    """
    if os.name != "nt":
        return None

    folder_guids = {
        "FOLDERID_Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
        "FOLDERID_Documents": "FDD39AD8-70D2-4664-B824-9D18820A6B39",
        "FOLDERID_Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    }
    guid_text = folder_guids.get(folder_id)
    if not guid_text:
        return None

    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", wintypes.BYTE * 8),
        ]

    parsed = uuid.UUID(guid_text)
    data1, data2, data3 = __import__("struct").unpack("<IHH", parsed.bytes_le[:8])
    guid = GUID(data1, data2, data3, (wintypes.BYTE * 8)(*parsed.bytes_le[8:]))
    path_ptr = wintypes.LPWSTR()
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    try:
        result = shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(path_ptr)
        )
        if result != 0 or not path_ptr:
            return None
        value = path_ptr.value
        return Path(value) if value else None
    except Exception:
        return None
    finally:
        if path_ptr:
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            ole32.CoTaskMemFree.restype = None
            ole32.CoTaskMemFree(path_ptr)

def get_windows_known_folder(folder_name: str) -> Optional[Path]:
    """Get Windows known folder path by friendly name.

    Args:
        folder_name: Name of the folder ("Desktop", "Documents", "Downloads")

    Returns:
        Path to the folder, or None if not found
    """
    folder_map = {
        "Desktop": "FOLDERID_Desktop",
        "Documents": "FOLDERID_Documents",
        "Downloads": "FOLDERID_Downloads",
    }

    folder_id = folder_map.get(folder_name)
    if not folder_id:
        return None

    path = get_windows_known_folder_path(folder_id)
    return path


def resolve_allowed_locations() -> list:
    """Resolve the default allowed locations for file operations.

    Uses Windows known folder APIs when available for reliable path resolution.
    Falls back to Path.home() based paths on non-Windows systems.
    """
    locations = []

    if os.name == "nt":
        # Windows: use known folder API for reliability
        for folder_name in ["Desktop", "Documents", "Downloads"]:
            path = get_windows_known_folder(folder_name)
            if path:
                locations.append(str(path))

        # If API failed, fall back to environment variables
        if not locations:
            user_profile = os.environ.get("USERPROFILE")
            if user_profile:
                for folder in ["Desktop", "Documents", "Downloads"]:
                    p = Path(user_profile) / folder
                    if p.exists():
                        locations.append(str(p))
    else:
        # Non-Windows: use home directory
        for folder in ["Desktop", "Documents", "Downloads"]:
            p = Path.home() / folder
            if p.exists():
                locations.append(str(p))

    # Ensure we always have at least the default locations
    if not locations:
        if os.name == "nt":
            user_profile = os.environ.get("USERPROFILE", Path.home())
            locations = [
                str(Path(user_profile) / "Desktop"),
                str(Path(user_profile) / "Documents"),
                str(Path(user_profile) / "Downloads"),
            ]
        else:
            locations = [
                str(Path.home() / "Desktop"),
                str(Path.home() / "Documents"),
                str(Path.home() / "Downloads"),
            ]

    return locations


@dataclass
class AutomationConfig:
    auto_confirm_category_a: bool = True
    require_confirm_category_b: bool = False  # Non-destructive Category B actions retain the existing policy.
    restricted_category_c: bool = True
    emergency_stop_enabled: bool = True
    allowed_locations: list = field(default_factory=resolve_allowed_locations)
    # Computer Access Manager defaults requested by the user. Windows still
    # enforces the current account's filesystem permissions; ALICE never elevates.
    search_all_drives: bool = True
    allow_read_files: bool = True
    allow_create_files_folders: bool = True
    allow_edit_files: bool = True
    allow_move_files: bool = True
    allow_app_control: bool = True
    allow_delete_files: bool = True
    require_confirmation_for_destructive: bool = True


@dataclass
class BrowserConfig:
    enabled: bool = True
    browser: str = "chrome"
    headless: bool = False
    user_data_dir: str = ""
    search_engine: str = "google"


@dataclass
class OrbConfig:
    enabled: bool = True
    size: int = 80
    opacity: float = 0.9
    position_x: int = 100
    position_y: int = 100
    draggable: bool = True
    always_on_top: bool = True


@dataclass
class OmenConfig:
    enabled: bool = True
    event_id: Optional[int] = 29  # Verified HP Victus 15 OMEN button EventID
    event_data: Optional[int] = 8613  # Verified HP Victus 15 OMEN button EventData
    wmi_namespace: str = "root\\wmi"
    debounce_ms: int = 1000  # Debounce time in milliseconds
    suppress_default_launch: bool = False
    fallback_shortcut: str = "ctrl+alt+a"
    diagnostic_mode: bool = False


@dataclass
class StartupConfig:
    start_with_windows: bool = False
    start_minimized: bool = True
    open_dashboard: bool = False
    background_service: bool = True
    minimize_to_tray: bool = False


@dataclass
class PrivacyConfig:
    no_telemetry: bool = True
    local_only: bool = True
    save_conversations: bool = True
    save_memory: bool = True
    temporary_audio_only: bool = True


@dataclass
class Config:
    ai: AIConfig = field(default_factory=AIConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    automation: AutomationConfig = field(default_factory=AutomationConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    orb: OrbConfig = field(default_factory=OrbConfig)
    omen: OmenConfig = field(default_factory=OmenConfig)
    startup: StartupConfig = field(default_factory=StartupConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    data_dir: str = field(default_factory=lambda: str(default_alice_home()))

    @classmethod
    def default_config_path(cls) -> Path:
        return default_alice_home() / "config" / "config.json"

    @classmethod
    def load(cls, path: Optional[str | Path] = None) -> "Config":
        path = Path(path or os.getenv("ALICE_CONFIG", cls.default_config_path()))
        if not path.exists():
            config = cls()
            # Existing deployments may have ALICE_HOME set to D:\\Alice.
            config.data_dir = str(default_alice_home())
            return config
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("Configuration root must be a JSON object")
            return cls._from_dict(data)
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            print(f"Warning: Failed to load config {path}: {exc}. Using defaults.")
            return cls()

    def save(self, path: Optional[str | Path] = None) -> None:
        target = Path(path or self.default_config_path())
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self._to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

    def _to_dict(self) -> Dict[str, Any]:
        return {
            "ai": asdict(self.ai), "voice": asdict(self.voice),
            "automation": asdict(self.automation), "browser": asdict(self.browser),
            "orb": asdict(self.orb), "omen": asdict(self.omen),
            "startup": asdict(self.startup), "privacy": asdict(self.privacy),
            "data_dir": self.data_dir,
        }

    @classmethod
    def _from_dict(cls, data: Dict[str, Any]) -> "Config":
        config = cls()
        for section in ("ai", "voice", "automation", "browser", "orb", "omen", "startup", "privacy"):
            section_data = data.get(section)
            if isinstance(section_data, dict):
                target = getattr(config, section)
                for key, value in section_data.items():
                    if hasattr(target, key):
                        setattr(target, key, value)
        voice_data = data.get("voice")
        if isinstance(voice_data, dict):
            # Migrate the previous Piper/SAPI defaults to the new Kokoro-first
            # stack without replacing a deliberately selected Piper voice.
            if str(getattr(config.voice, "tts_engine", "kokoro")).lower() == "piper":
                config.voice.tts_engine = "kokoro"
            if str(getattr(config.voice, "tts_voice", "")).strip().lower() in {"", "default"}:
                config.voice.tts_voice = "af_heart"
        if isinstance(data.get("data_dir"), str) and data["data_dir"].strip():
            config.data_dir = data["data_dir"]

        # Replace a legacy OpenRouter preset with the FreeLLMAPI local gateway.
        # An old OpenRouter virtual model alias is not a valid FreeLLMAPI model ID.
        legacy_api_url = str(getattr(config.ai, "api_base_url", "") or "").casefold()
        if "openrouter.ai" in legacy_api_url:
            config.ai.api_base_url = "http://localhost:3001/v1"
            if str(getattr(config.ai, "api_model", "") or "").casefold() in {"", "openrouter/free"}:
                config.ai.api_model = "auto"
        elif not legacy_api_url.strip():
            config.ai.api_base_url = "http://localhost:3001/v1"
        if not str(getattr(config.ai, "api_model", "") or "").strip():
            config.ai.api_model = "auto"
        return config
