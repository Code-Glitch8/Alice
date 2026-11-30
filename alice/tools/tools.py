#!/usr/bin/env python3
"""
Registered tools for ALICE's task executor.
Provides structured tools for file operations, app control, browser automation.
"""

import logging
import asyncio
import json
import os
import shutil
import subprocess
import time
from typing import Optional, Dict, Any, List
from pathlib import Path

from alice.core.config import get_windows_known_folder
from alice.core.access_manager import ComputerAccessManager

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Registry of available tools for the task executor."""

    def __init__(self):
        self.tools: dict = {}

    def register(self, tool):
        """Register a tool."""
        self.tools[tool.name] = tool
        return tool

    def get(self, name: str):
        """Get a tool by name."""
        return self.tools.get(name)

    def list_tools(self) -> list:
        """List all registered tools."""
        return list(self.tools.values())

    def get_tool(self, name: str):
        """Alias for get() for compatibility."""
        return self.get(name)


class Tool:
    """Base tool class."""

    def __init__(self, name: str, description: str, required_permission: str = "A"):
        self.name = name
        self.description = description
        self.required_permission = required_permission

    def execute(self, **kwargs) -> dict:
        """Execute the tool."""
        raise NotImplementedError


# Specific tool implementations


class OpenAppTool(Tool):
    """Open an application."""

    def __init__(self):
        super().__init__("open_app", "Open an application", required_permission="A")

    def execute(self, **kwargs) -> dict:
        """Open an application on the system.

        Args:
            app_name: The name of the application to open (required)
            target_path: Optional path to launch from (default: None)

        Returns:
            Dict with status, verification info, and any error details
        """
        # Support both 'app_name' and 'app' parameter names for flexibility
        app_name = kwargs.get("app_name") or kwargs.get("app")
        target_path = kwargs.get("target_path") or kwargs.get("path") or kwargs.get("folder")

        if not app_name:
            return {
                "status": "error",
                "action": "open_app",
                "app": None,
                "message": "Missing required parameter: app_name or app",
                "result": None,
                "verification": {"process_running": False},
                "error": "Missing required parameter: app_name or app"
            }
        try:
            from alice.computer.engine import ComputerEngine
            from alice.core.config import Config
            config = Config.load()
            engine = ComputerEngine(config)
            success, message, details = engine.open_app(app_name, target_path)
            return {
                "status": "success" if success else "error",
                "action": "open_app",
                "app": app_name,
                "target_path": target_path,
                "message": message,
                "result": details if success else None,
                "verification": {
                    "process_running": bool(success and details.get("pid")),
                    "launch_requested": bool(success),
                    "pid": details.get("pid") if success else None
                },
                "error": None if success else message
            }
        except Exception as e:
            logger.error(f"OpenAppTool error: {e}")
            return {
                "status": "error",
                "action": "open_app",
                "app": app_name,
                "message": str(e),
                "result": None,
                "verification": {"process_running": False},
                "error": str(e)
            }


class CloseAppTool(Tool):
    """Close an application."""

    def __init__(self):
        super().__init__("close_app", "Close an application", required_permission="B")

    def execute(self, **kwargs) -> dict:
        """Close an application running on the system.

        Args:
            app_name: The name of the application to close (required)

        Returns:
            Dict with status, verification info, and any error details
        """
        # Support both 'app_name' and 'app' parameter names for flexibility
        app_name = kwargs.get("app_name") or kwargs.get("app")
        if not app_name:
            return {
                "status": "error",
                "action": "close_app",
                "app": None,
                "message": "Missing required parameter: app_name or app",
                "result": None,
                "verification": {"processes_closed": 0},
                "error": "Missing required parameter: app_name or app"
            }
        # Chrome launched by ALICE uses a dedicated persistent profile. Never
        # terminate the user's unrelated default-profile Chrome windows.
        if str(app_name).strip().lower() in {"chrome", "google chrome"}:
            return BrowserOpenTool.close_owned_browser()

        try:
            from alice.computer.engine import ComputerEngine
            from alice.core.config import Config
            config = Config.load()
            engine = ComputerEngine(config)
            success, message, details = engine.close_app(app_name)
            return {
                "status": "success" if success else "error",
                "action": "close_app",
                "app": app_name,
                "message": message,
                "result": details if success else None,
                "verification": {
                    "processes_closed": details.get("closed", 0) if success else 0
                },
                "error": None if success else message
            }
        except Exception as e:
            logger.error(f"CloseAppTool error: {e}")
            return {
                "status": "error",
                "action": "close_app",
                "app": app_name,
                "message": str(e),
                "result": None,
                "verification": {"processes_closed": 0},
                "error": str(e)
            }


class FocusAppTool(Tool):
    """Focus an application window."""

    def __init__(self):
        super().__init__("focus_app", "Focus an application window", required_permission="A")

    def execute(self, **kwargs) -> dict:
        """Focus an application window to bring it to foreground.

        Args:
            app_name: The name of the application to focus (required)

        Returns:
            Dict with status, verification info, and any error details
        """
        # Support both 'app_name' and 'app' parameter names for flexibility
        app_name = kwargs.get("app_name") or kwargs.get("app")
        if not app_name:
            return {
                "status": "error",
                "action": "focus_app",
                "app": None,
                "message": "Missing required parameter: app_name or app",
                "result": None,
                "verification": {"window_focused": False},
                "error": "Missing required parameter: app_name or app"
            }
        try:
            from alice.computer.engine import ComputerEngine
            from alice.core.config import Config
            config = Config.load()
            engine = ComputerEngine(config)
            success, message = engine.focus_app(app_name)
            return {
                "status": "success" if success else "error",
                "action": "focus_app",
                "app": app_name,
                "message": message,
                "result": {"focused": success},
                "verification": {"window_focused": success},
                "error": None if success else message
            }
        except Exception as e:
            logger.error(f"FocusAppTool error: {e}")
            return {
                "status": "error",
                "action": "focus_app",
                "app": app_name,
                "message": str(e),
                "result": None,
                "verification": {"window_focused": False},
                "error": str(e)
            }


class CreateFolderTool(Tool):
    """Create a folder."""

    def __init__(self):
        super().__init__("create_folder", "Create a folder and an optional complete nested folder structure in one operation", required_permission="A")

    def _resolve_folder_path(self, path: str) -> Path:
        """Resolve a folder path using Windows known folder API for proper user folder paths.

        This fixes the issue where Path.resolve() uses CWD-relative instead of actual user folder paths.
        Examples:
        - "Desktop/MyFolder" -> "C:\\Users\\User\\Desktop\\MyFolder"
        - "Documents/Test" -> "C:\\Users\\User\\Documents\\Test"
        - "Downloads/NewFolder" -> "C:\\Users\\User\\Downloads\\NewFolder"

        Args:
            path: The path to resolve (may contain Desktop/Documents/Downloads prefix)

        Returns:
            Resolved Path object
        """
        from pathlib import Path
        import re

        # Normalize the path
        path = path.strip()

        # Check if it's an absolute path
        if Path(path).is_absolute():
            return Path(path).resolve()

        # Define folder pattern mappings
        # Use dict to track folder names and detect subfolder presence
        folder_patterns = [
            (r"^Desktop[\\\/](.+)$", "Desktop"),
            (r"^Documents[\\\/](.+)$", "Documents"),
            (r"^Downloads[\\\/](.+)$", "Downloads"),
            (r"^(My\s+)?Desktop$", "Desktop"),
            (r"^(My\s+)?Documents$", "Documents"),
            (r"^(My\s+)?Downloads$", "Downloads"),
        ]

        for pattern, folder_name in folder_patterns:
            match = re.match(pattern, path, re.IGNORECASE)
            if match:
                folder_path = get_windows_known_folder(folder_name)
                if folder_path is None:
                    # Fallback to environment variable or Path.home()
                    if os.name == "nt":
                        user_profile = os.environ.get("USERPROFILE")
                        if user_profile:
                            folder_path = Path(user_profile) / folder_name
                        else:
                            folder_path = Path.home() / folder_name
                    else:
                        folder_path = Path.home() / folder_name

                # Check if there's a subfolder (group 1 exists and has content)
                subfolder = match.group(1) if match.lastindex and match.group(1) else ""
                if subfolder:
                    # Clean up backslashes in subfolder
                    subfolder = subfolder.replace("\\\\", "/")
                    return folder_path / subfolder
                else:
                    return folder_path

        # Check for OneDrive redirected folders (common on Windows 11)
        try:
            user_profile = os.environ.get("USERPROFILE", "")
            if user_profile:
                # Check Desktop
                for pattern in [r"^(?:My\s+)?Desktop", r"^(?:My\s+)?OneDrive[\\\/]Desktop"]:
                    match = re.match(pattern, path, re.IGNORECASE)
                    if match:
                        onedrive_path = Path(user_profile) / "OneDrive" / "Desktop"
                        if onedrive_path.exists():
                            subfolder = path[match.end():]
                            if subfolder:
                                return onedrive_path / subfolder
                            return onedrive_path
                # Check Documents
                for pattern in [r"^(?:My\s+)?Documents", r"^(?:My\s+)?OneDrive[\\\/]Documents"]:
                    match = re.match(pattern, path, re.IGNORECASE)
                    if match:
                        onedrive_path = Path(user_profile) / "OneDrive" / "Documents"
                        if onedrive_path.exists():
                            subfolder = path[match.end():]
                            if subfolder:
                                return onedrive_path / subfolder
                            return onedrive_path
        except Exception:
            pass

        # Default: resolve relative to Desktop (most common use case)
        desktop = get_windows_known_folder("Desktop")
        if desktop:
            return desktop / path

        # Fallback to USERPROFILE or home
        if os.name == "nt":
            user_profile = os.environ.get("USERPROFILE")
            if user_profile:
                # Try common folders relative to user profile
                for folder in ["Desktop", "Documents", "Downloads"]:
                    if folder.lower() in path.lower():
                        fallback_path = Path(user_profile) / folder
                        if fallback_path.exists():
                            # Remove the folder name prefix and just use the rest
                            rest = re.sub(rf"^{folder}[\\\/]*", "", path, flags=re.IGNORECASE)
                            return fallback_path / rest if rest else fallback_path

        # Final fallback: use current directory's parent
        return Path(path).resolve() if Path(path).is_absolute() else Path.cwd() / path

    def execute(self, **kwargs) -> dict:
        """Create a root folder and all requested relative subfolder paths.

        Args:
            path: Root folder path to create (required).
            folders: Optional list of relative folder paths under the root.
                Example: ["src", "src/components", "tests"] creates a complete tree.
                Never include absolute paths or parent traversal segments.
        """
        from pathlib import Path, PureWindowsPath
        from alice.core.config import Config

        path = kwargs.get("path")
        if not isinstance(path, str) or not path.strip():
            return {
                "status": "error", "action": "create_folder", "path": None,
                "message": "Missing required parameter: path",
                "result": None,
                "verification": {"folder_exists": False, "all_folders_exist": False},
                "error": "Missing required parameter: path",
            }

        folders = kwargs.get("folders", kwargs.get("subfolders", kwargs.get("directories", kwargs.get("folder_paths", []))))
        if folders is None:
            folders = []
        elif isinstance(folders, str):
            folders = [folders]
        elif not isinstance(folders, (list, tuple)):
            return {"status": "error", "action": "create_folder", "path": path,
                    "message": "folders must be a list of relative folder paths.",
                    "error": "Invalid folders parameter."}
        if len(folders) > 250:
            return {"status": "error", "action": "create_folder", "path": path,
                    "message": "A single folder structure is limited to 250 subfolders.",
                    "error": "Too many folders requested."}

        try:
            config = Config.load()
            access = ComputerAccessManager(config)
            if not access.permission_enabled("create_folder"):
                return {"status": "blocked", "action": "create_folder",
                        "error": "Creating files and folders is disabled in ALICE settings."}

            root = self._resolve_folder_path(path).expanduser().resolve(strict=False)
            targets = [root]
            seen = {str(root).casefold()}

            # Validate every relative path before creating anything. This keeps
            # a malformed child such as ../outside from escaping the root.
            for item in folders:
                if not isinstance(item, str) or not item.strip():
                    return {"status": "error", "action": "create_folder", "path": str(root),
                            "message": "Every folders entry must be a non-empty relative path.",
                            "error": "Invalid folder path entry."}
                relative = item.strip().replace("\\", "/")
                while relative.startswith("./"):
                    relative = relative[2:]
                windows_path = PureWindowsPath(relative)
                parts = [part for part in relative.split("/") if part not in ("", ".")]
                if (not parts or relative.startswith("/") or windows_path.is_absolute()
                        or bool(windows_path.drive) or any(part == ".." for part in parts)):
                    return {"status": "error", "action": "create_folder", "path": str(root),
                            "message": f"Rejected unsafe subfolder path: {item}",
                            "error": "Subfolder paths must stay inside the root folder."}

                target = root.joinpath(*parts).resolve(strict=False)
                try:
                    target.relative_to(root)
                except ValueError:
                    return {"status": "error", "action": "create_folder", "path": str(root),
                            "message": f"Rejected subfolder path outside the root: {item}",
                            "error": "Subfolder paths must stay inside the root folder."}
                key = str(target).casefold()
                if key not in seen:
                    seen.add(key)
                    targets.append(target)

            # Apply ALICE's path policy to the root and every child first.
            for target in targets:
                allowed, reason = access.validate_path(target)
                if not allowed:
                    return {"status": "blocked", "action": "create_folder", "path": str(root),
                            "message": reason, "error": reason}

            created = []
            failures = []
            for target in targets:
                try:
                    target.mkdir(parents=True, exist_ok=True)
                    if target.is_dir():
                        created.append(str(target))
                    else:
                        failures.append(f"Path exists but is not a folder: {target}")
                except (OSError, PermissionError) as exc:
                    failures.append(f"{target}: {exc}")

            root_exists = root.is_dir()
            all_exist = root_exists and not failures and len(created) == len(targets)
            if all_exist:
                status = "success"
                message = f"Created/verified the complete folder structure: {len(created)} folder(s) at {root}"
            elif created:
                status = "partial"
                message = f"Created {len(created)} folder(s), but some folders failed: " + "; ".join(failures)
            else:
                status = "error"
                message = "; ".join(failures) or f"Could not create folder structure at {root}"

            return {
                "status": status, "action": "create_folder", "path": str(root), "message": message,
                "result": {"root": str(root), "folders": created,
                           "folders_created_or_verified": len(created), "failures": failures},
                "verification": {"folder_exists": root_exists, "all_folders_exist": all_exist,
                                 "folder_count": len(created)},
                "error": None if status == "success" else message,
            }
        except Exception as exc:
            logger.exception("CreateFolderTool error")
            return {"status": "error", "action": "create_folder", "path": path,
                    "message": str(exc), "result": None,
                    "verification": {"folder_exists": False, "all_folders_exist": False},
                    "error": str(exc),
            }


class SearchFilesTool(Tool):
    """Search for files."""

    def __init__(self):
        super().__init__("search_files", "Search for files", required_permission="A")

    def execute(self, **kwargs) -> dict:
        query = kwargs.get("query", "")
        folder = kwargs.get("folder")
        if not query:
            return {
                "status": "error",
                "action": "search_files",
                "query": None,
                "folder": folder,
                "message": "Missing required parameter: query",
                "result": None,
                "verification": {"results_count": 0},
                "error": "Missing required parameter: query"
            }
        try:
            from alice.computer.file_operations import FileOperations
            from alice.core.config import Config
            config = Config.load()
            fo = FileOperations(config)
            results = fo.search_files(query, folder)
            return {
                "status": "success",
                "action": "search_files",
                "query": query,
                "folder": folder,
                "message": f"Found {len(results)} files",
                "result": {"files": results[:50]},  # Limit results
                "verification": {"results_count": len(results)},
                "error": None
            }
        except Exception as e:
            logger.error(f"SearchFilesTool error: {e}")
            return {
                "status": "error",
                "action": "search_files",
                "query": query,
                "folder": folder,
                "message": str(e),
                "result": None,
                "verification": {"results_count": 0},
                "error": str(e)
            }


class ReadFileTool(Tool):
    """Read a bounded UTF-8 text file from an enabled drive."""

    def __init__(self):
        super().__init__("read_file", "Read a text file", required_permission="A")

    def execute(self, **kwargs) -> dict:
        path = kwargs.get("path")
        if not path:
            return {"status": "error", "action": "read_file", "error": "Missing required parameter: path"}
        try:
            from alice.core.config import Config
            from alice.computer.file_operations import FileOperations
            config = Config.load()
            access = ComputerAccessManager(config)
            if not access.permission_enabled("read_file"):
                return {"status": "blocked", "action": "read_file", "error": "Reading files is disabled in ALICE settings."}
            allowed, reason = access.validate_path(path)
            if not allowed:
                return {"status": "blocked", "action": "read_file", "error": reason}
            ok, content, details = FileOperations(config).read_file(path)
            return {
                "status": "success" if ok else "error", "action": "read_file",
                "message": "File read successfully" if ok else content,
                "result": {"content": content, **details} if ok else details,
                "error": None if ok else content,
            }
        except Exception as exc:
            logger.exception("ReadFileTool failed")
            return {"status": "error", "action": "read_file", "error": str(exc)}


class MoveFileTool(Tool):
    """Move or organize a file/folder; dispatcher requires explicit approval."""

    def __init__(self):
        super().__init__("move_file", "Move or organize a file or folder", required_permission="B")

    def execute(self, **kwargs) -> dict:
        src = kwargs.get("src") or kwargs.get("source")
        dst = kwargs.get("dst") or kwargs.get("destination")
        if not src or not dst:
            return {"status": "error", "action": "move_file", "error": "Both src and dst are required."}
        try:
            from alice.core.config import Config
            from alice.computer.file_operations import FileOperations
            config = Config.load()
            access = ComputerAccessManager(config)
            if not access.permission_enabled("move_file"):
                return {"status": "blocked", "action": "move_file", "error": "Moving files is disabled in ALICE settings."}
            for candidate in (src, dst):
                allowed, reason = access.validate_path(candidate)
                if not allowed:
                    return {"status": "blocked", "action": "move_file", "error": reason}
            if access.protected_destructive_path(src) or access.protected_destructive_path(dst):
                return {"status": "blocked", "action": "move_file", "error": "Refusing to move from or into a protected Windows system location."}
            ok, message, details = FileOperations(config).move_file(src, dst)
            return {"status": "success" if ok else "error", "action": "move_file",
                    "message": message, "result": details if ok else None,
                    "error": None if ok else message}
        except Exception as exc:
            logger.exception("MoveFileTool failed")
            return {"status": "error", "action": "move_file", "error": str(exc)}


class BrowserOpenTool(Tool):
    """Open a search or URL in ALICE's persistent, non-Incognito Chrome profile."""

    _managed_profile_dir: Optional[str] = None

    def __init__(self):
        super().__init__("browser_open", "Open Google Chrome or perform a web search", required_permission="A")

    @classmethod
    def _get_user_chrome_profile_dir(cls) -> Optional[Path]:
        r"""Get the path to the user's actual Chrome profile directory.

        Returns the Chrome user data directory (typically %LOCALAPPDATA%\Google\Chrome\User Data)
        if it exists, or None if Chrome is not installed or profile not found.
        """
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            chrome_profile = Path(local_app_data) / "Google" / "Chrome" / "User Data"
            if chrome_profile.exists():
                return chrome_profile
        return None

    @classmethod
    def _detect_chrome_running(cls) -> Optional[int]:
        """Detect if Chrome is already running.

        Returns the PID of a running Chrome process if found, None otherwise.
        Checks for any Chrome process, not just one with a specific profile.
        """
        try:
            import psutil
            for proc in psutil.process_iter(["name", "cmdline"]):
                try:
                    name = (proc.info.get("name") or "").lower()
                    if "chrome" in name:
                        return proc.pid
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
        except ImportError:
            pass
        return None

    @classmethod
    def _resolve_profile_dir(cls) -> Path:
        """Return a persistent Chrome profile used only by ALICE.

        Never attach ALICE to the user's everyday Chrome profile. A dedicated
        profile keeps cookies/history/extensions separate and lets ALICE close
        only browser processes that it launched.
        """
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            root = Path(local_app_data)
        else:
            root = Path.home() / "AppData" / "Local"
        return root / "ALICE" / "ChromeProfile"

    def _find_chrome_executable(self) -> Optional[str]:
        """Find the installed Chrome executable."""
        candidates = []
        for root_var, suffix in (
            ("PROGRAMFILES", r"Google\Chrome\Application\chrome.exe"),
            ("PROGRAMFILES(X86)", r"Google\Chrome\Application\chrome.exe"),
            ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe"),
        ):
            root = os.environ.get(root_var)
            if root:
                candidates.append(Path(root) / suffix)

        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return shutil.which("chrome.exe") or shutil.which("chrome")

    def _resolve_url(self, url: str) -> str:
        """Resolve a URL string to a full http/https URL.

        Handles bare domain names (e.g., "youtube.com") by prepending https://.
        Common website names are resolved to their canonical URLs.

        Args:
            url: The URL or domain to resolve

        Returns:
            A full URL string
        """
        from urllib.parse import urlparse

        # Dictionary of common website aliases
        website_aliases = {
            "youtube": "https://www.youtube.com",
            "yt": "https://www.youtube.com",
            "google": "https://www.google.com",
            "g": "https://www.google.com",
            "github": "https://www.github.com",
            "git": "https://www.github.com",
            "stackoverflow": "https://stackoverflow.com",
            "docs": "https://developer.mozilla.org",
            "mdn": "https://developer.mozilla.org",
            "reddit": "https://www.reddit.com",
            "news": "https://news.ycombinator.com",
            "hn": "https://news.ycombinator.com",
            "twitter": "https://twitter.com",
            "x": "https://twitter.com",
            "facebook": "https://www.facebook.com",
            "fb": "https://www.facebook.com",
            "instagram": "https://www.instagram.com",
            "linkedin": "https://www.linkedin.com",
            "twitter": "https://twitter.com",
            "x.com": "https://twitter.com",
            "chatgpt": "https://chat.openai.com",
            "openai": "https://openai.com",
            "lmstudio": "https://lmstudio.ai",
            "claude": "https://claude.ai",
        }

        url_lower = url.lower().strip()

        # Check website aliases first
        if url_lower in website_aliases:
            return website_aliases[url_lower]

        # Check if it's already a valid URL
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return url

        # If no scheme, try to add https://
        if not parsed.scheme and not parsed.netloc:
            # Check if it looks like a domain
            if any(c.isalpha() for c in url_lower) and "." in url_lower:
                return f"https://{url}"
            # If it looks like a search query
            if " " in url:
                return f"https://www.google.com/search?q={url}"

        return url

    def _launch_chrome(self, url: Optional[str] = None, search: Optional[str] = None) -> dict:
        """Open Chrome with ALICE's separate, persistent regular browser profile."""
        from urllib.parse import urlencode, urlparse

        if search and not url:
            query = str(search).strip()
            if not query:
                return {"status": "error", "action": "browser_open", "error": "Search query is empty."}
            target_url = "https://www.google.com/search?" + urlencode({"q": query})
        elif url:
            target_url = self._resolve_url(str(url).strip())
            parsed = urlparse(target_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return {"status": "error", "action": "browser_open", "error": f"Invalid URL: {url}. URL must use http:// or https:// or be a known website."}
        else:
            return {"status": "error", "action": "browser_open", "error": "Provide a URL or search query."}

        chrome_path = self._find_chrome_executable()
        if not chrome_path:
            return {
                "status": "error", "action": "browser_open", "url": target_url,
                "error": "Google Chrome was not found. Install Chrome or add chrome.exe to PATH."
            }

        profile_dir = self._resolve_profile_dir()
        try:
            profile_dir.mkdir(parents=True, exist_ok=True)
            type(self)._managed_profile_dir = str(profile_dir.resolve())
            creation_flags = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            launch_kwargs = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "close_fds": True,
            }
            if creation_flags:
                launch_kwargs["creationflags"] = creation_flags

            # This profile is stored under LocalAppData and reused between ALICE
            # sessions. It is a normal Chrome profile, not an Incognito session.
            # It is separate so that ALICE can close only its own Chrome windows.
            command = [
                chrome_path,
                f"--user-data-dir={profile_dir}",
                "--new-window",
                "--no-first-run",
                target_url
            ]
            process = subprocess.Popen(command, **launch_kwargs)
            return {
                "status": "success",
                "action": "browser_open",
                "browser": "Google Chrome",
                "search": search,
                "url": target_url,
                "profile": str(profile_dir),
                "message": "Opened Google Chrome in ALICE's persistent regular profile (not Incognito). Future searches reuse this profile.",
                "verification": {
                    "launch_requested": True,
                    "incognito": False,
                    "dedicated_profile": True,
                    "profile_dir": str(profile_dir),
                    "pid": getattr(process, "pid", None)
                },
                "error": None
            }
        except Exception as exc:
            logger.exception("Could not launch Google Chrome")
            return {"status": "error", "action": "browser_open", "url": target_url, "error": str(exc)}

    @classmethod
    def close_owned_browser(cls) -> dict:
        """Close only Chrome processes opened by ALICE.

        If ALICE used the user's actual Chrome profile, we cannot safely close
        those processes - they may be user-managed. We only close processes that
        were launched with ALICE's managed profile directory.
        """
        profile_dir = cls._managed_profile_dir
        if not profile_dir:
            # If we never launched a managed profile, don't try to close anything
            # This protects the user's actual Chrome sessions
            return {
                "status": "success",
                "action": "close_app",
                "app": "chrome",
                "message": "No ALICE-managed Chrome session was launched; user's Chrome was not affected.",
                "verification": {"closed_processes": 0, "note": "User profile was used, not managed by ALICE"}
            }

        target_profile = os.path.normcase(os.path.abspath(profile_dir))
        try:
            import psutil
            matches = []
            for process in psutil.process_iter(["name", "cmdline"]):
                try:
                    name = (process.info.get("name") or "").lower()
                    if "chrome" not in name:
                        continue
                    command_line = process.info.get("cmdline") or []
                    for argument in command_line:
                        if not isinstance(argument, str) or not argument.lower().startswith("--user-data-dir="):
                            continue
                        candidate = argument.split("=", 1)[1].strip('"')
                        if os.path.normcase(os.path.abspath(candidate)) == target_profile:
                            matches.append(process)
                            break
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue

            if not matches:
                return {
                    "status": "success",
                    "action": "close_app",
                    "app": "chrome",
                    "message": "No ALICE-managed Chrome session is running; other Chrome windows were left untouched.",
                    "verification": {"closed_processes": 0}
                }

            for process in matches:
                try:
                    process.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            gone, alive = psutil.wait_procs(matches, timeout=4)
            for process in alive:
                try:
                    process.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

            cls._managed_profile_dir = None
            return {
                "status": "success",
                "action": "close_app",
                "app": "chrome",
                "message": f"Closed the ALICE-managed Chrome profile ({len(gone) + len(alive)} process(es)). Other Chrome profiles were left untouched.",
                "verification": {"closed_processes": len(gone) + len(alive)}
            }
        except ImportError:
            return {
                "status": "error",
                "action": "close_app",
                "app": "chrome",
                "error": "psutil is required to safely close only the ALICE-managed Chrome profile."
            }
        except Exception as exc:
            logger.exception("Could not close the ALICE-managed Chrome profile")
            return {"status": "error", "action": "close_app", "app": "chrome", "error": str(exc)}

    def execute(self, **kwargs) -> dict:
        """Launch Chrome visibly; the persistent browser profile outlives this call."""
        return self._launch_chrome(kwargs.get("url"), kwargs.get("search"))

    async def _browser_open_async(self, url: Optional[str] = None, search: Optional[str] = None, visible: bool = True) -> dict:
        """Async-compatible wrapper retained for existing callers and tests."""
        return await asyncio.to_thread(self._launch_chrome, url, search)


class BrowserExtractTool(Tool):
    """Extract text content from a web page using Playwright."""

    def __init__(self):
        super().__init__("browser_extract", "Extract text content from a web page", required_permission="A")

    def execute(self, **kwargs) -> dict:
        url = kwargs.get("url")
        selector = kwargs.get("selector")
        if not url:
            return {"status": "error", "error": "Missing required parameter: url"}
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                task = asyncio.ensure_future(self._browser_extract_async(url, selector))
                return {"status": "started", "url": url}
            else:
                result = loop.run_until_complete(self._browser_extract_async(url, selector))
                return result
        except Exception as e:
            logger.error(f"Browser extract error: {e}")
            return {"status": "error", "error": str(e)}

    async def _browser_extract_async(self, url: str, selector: Optional[str] = None, visible: bool = False) -> dict:
        try:
            from playwright.async_api import async_playwright

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=not visible)
                context = await browser.new_context()
                page = await context.new_page()

                await page.goto(url)
                await page.wait_for_load_state("networkidle")

                if selector:
                    element = await page.query_selector(selector)
                    content = await element.inner_text() if element else ""
                else:
                    content = await page.inner_text("body")

                title = await page.title()
                await browser.close()

                return {
                    "status": "success",
                    "action": "browser_extract",
                    "url": url,
                    "title": title,
                    "content": content[:5000],
                    "selector": selector,
                    "verification": {"content_length": len(content)},
                    "error": None
                }
        except ImportError:
            return {"status": "error", "error": "playwright not installed"}
        except Exception as e:
            logger.error(f"Browser extract async error: {e}")
            return {"status": "error", "error": str(e)}


class BrowserDownloadTool(Tool):
    """Download a file from the web using Playwright."""

    def __init__(self):
        super().__init__("browser_download", "Download a file from the web", required_permission="B")

    def execute(self, **kwargs) -> dict:
        url = kwargs.get("url")
        destination = kwargs.get("destination")
        if not url:
            return {"status": "error", "error": "Missing required parameter: url"}
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                task = asyncio.ensure_future(self._browser_download_async(url, destination))
                return {"status": "started", "url": url}
            else:
                result = loop.run_until_complete(self._browser_download_async(url, destination))
                return result
        except Exception as e:
            logger.error(f"Browser download error: {e}")
            return {"status": "error", "error": str(e)}

    async def _browser_download_async(self, url: str, destination: Optional[str] = None) -> dict:
        try:
            from playwright.async_api import async_playwright
            from pathlib import Path

            if destination is None:
                destination = str(Path.home() / "Downloads" / url.split("/")[-1].split("?")[0])

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context()
                page = await context.new_page()

                async with page.expect_download() as download_info:
                    await page.goto(url)
                download = await download_info.value
                await download.save_as(destination)

                await browser.close()

                return {
                    "status": "success",
                    "action": "browser_download",
                    "url": url,
                    "path": destination,
                    "size": Path(destination).stat().st_size if Path(destination).exists() else 0,
                    "verification": {"file_exists": Path(destination).exists()},
                    "error": None
                }
        except ImportError:
            return {"status": "error", "error": "playwright not installed"}
        except Exception as e:
            logger.error(f"Browser download async error: {e}")
            return {"status": "error", "error": str(e)}


class BrowserScreenshotTool(Tool):
    """Take a screenshot of a web page using Playwright."""

    def __init__(self):
        super().__init__("browser_screenshot", "Take a screenshot of a web page", required_permission="A")

    def execute(self, **kwargs) -> dict:
        url = kwargs.get("url")
        full_page = kwargs.get("full_page", True)
        destination = kwargs.get("destination")
        visible = kwargs.get("visible", False)
        if not url:
            return {"status": "error", "error": "Missing required parameter: url"}
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                task = asyncio.ensure_future(self._browser_screenshot_async(url, full_page, destination, visible))
                return {"status": "started", "url": url}
            else:
                result = loop.run_until_complete(self._browser_screenshot_async(url, full_page, destination, visible))
                return result
        except Exception as e:
            logger.error(f"Browser screenshot error: {e}")
            return {"status": "error", "error": str(e)}

    async def _browser_screenshot_async(self, url: str, full_page: bool = True, destination: Optional[str] = None, visible: bool = False) -> dict:
        try:
            from playwright.async_api import async_playwright
            from pathlib import Path

            if destination is None:
                destination = str(Path.home() / "Downloads" / f"screenshot_{url.replace('https://', '').replace('/', '_')[:50]}.png")

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=not visible)
                context = await browser.new_context()
                page = await context.new_page()

                await page.goto(url)
                await page.wait_for_load_state("networkidle")

                await page.screenshot(path=destination, full_page=full_page)

                await browser.close()

                return {
                    "status": "success",
                    "action": "browser_screenshot",
                    "url": url,
                    "path": destination,
                    "full_page": full_page,
                    "size": Path(destination).stat().st_size if Path(destination).exists() else 0,
                    "verification": {"file_exists": Path(destination).exists()},
                    "error": None
                }
        except ImportError:
            return {"status": "error", "error": "playwright not installed"}
        except Exception as e:
            logger.error(f"Browser screenshot async error: {e}")
            return {"status": "error", "error": str(e)}


class CloseAllAppsTool(Tool):
    """Close all applications opened by ALICE."""

    def __init__(self):
        super().__init__("close_all_apps", "Close all applications opened by ALICE", required_permission="B")

    def execute(self, **kwargs) -> dict:
        try:
            from alice.core.application_owner import ApplicationOwner
            owner = ApplicationOwner.get_instance()
            results = owner.close_all_apps()
            return {
                "status": "success",
                "action": "close_all_apps",
                "message": f"Closed {results['total']} applications",
                "result": results,
                "verification": {"total_closed": results.get("total", 0)},
                "error": None
            }
        except Exception as e:
            logger.error(f"CloseAllAppsTool error: {e}")
            return {"status": "error", "error": str(e)}


class ListInstalledAppsTool(Tool):
    """List applications discovered on this Windows installation."""

    def __init__(self):
        super().__init__("list_installed_apps", "List installed applications on this PC", required_permission="A")

    def execute(self, **kwargs) -> dict:
        try:
            from alice.computer.engine import ComputerEngine
            apps = ComputerEngine().list_installed_apps()
            apps = sorted(apps, key=lambda app: str(app.get("name", "")).casefold())
            return {
                "status": "success",
                "action": "list_installed_apps",
                "message": f"Found {len(apps)} application entries.",
                "result": {"apps": apps[:500]},
                "verification": {"apps_count": len(apps)},
                "error": None,
            }
        except Exception as exc:
            logger.exception("ListInstalledAppsTool failed")
            return {"status": "error", "action": "list_installed_apps", "message": str(exc), "error": str(exc)}

 
class GetOpenAppsTool(Tool):
    """Get list of applications opened by ALICE."""

    def __init__(self):
        super().__init__("get_open_apps", "Get list of applications opened by ALICE", required_permission="A")

    def execute(self, **kwargs) -> dict:
        try:
            from alice.core.application_owner import ApplicationOwner
            owner = ApplicationOwner.get_instance()
            apps = owner.get_owned_apps()
            return {
                "status": "success",
                "action": "get_open_apps",
                "message": f"Found {len(apps)} opened applications",
                "result": {"apps": apps},
                "verification": {"apps_count": len(apps)},
                "error": None
            }
        except Exception as e:
            logger.error(f"GetOpenAppsTool error: {e}")
            return {"status": "error", "error": str(e)}


class GetAppStatusTool(Tool):
    """Get status of a specific application opened by ALICE."""

    def __init__(self):
        super().__init__("get_app_status", "Get status of a specific application", required_permission="A")

    def execute(self, **kwargs) -> dict:
        app_name = kwargs.get("app_name") or kwargs.get("app")
        if not app_name:
            return {"status": "error", "error": "Missing required parameter: app_name"}
        try:
            from alice.core.application_owner import ApplicationOwner
            owner = ApplicationOwner.get_instance()
            status = owner.get_status()
            app_info = owner.get_apps_by_name(app_name)
            return {
                "status": "success",
                "action": "get_app_status",
                "app": app_name,
                "message": f"Status for {app_name}",
                "result": {
                    "app": app_name,
                    "instances": app_info,
                    "total_owned": status["total_owned"]
                },
                "verification": {"has_instances": len(app_info) > 0},
                "error": None
            }
        except Exception as e:
            logger.error(f"GetAppStatusTool error: {e}")
            return {"status": "error", "error": str(e)}


class TypeTextTool(Tool):
    """Paste text into a deliberately focused target window."""

    def __init__(self):
        super().__init__("type_text", "Type text into the active window", required_permission="B")

    def execute(self, **kwargs) -> dict:
        text = kwargs.get("text", "")
        delay = max(0.0, float(kwargs.get("delay", 0) or 0))
        target_window = kwargs.get("target_window")
        preserve_focus = bool(kwargs.get("preserve_focus", False))
        if not isinstance(text, str) or not text:
            return {"status": "error", "action": "type_text", "error": "Missing required parameter: text"}

        try:
            import time
            from alice.computer.engine import ComputerEngine
            from alice.core.config import Config
            from alice.tools.clipboard_utils import set_text_to_clipboard

            config = Config.load()
            engine = ComputerEngine(config)
            if preserve_focus:
                # A preceding planner step already focused the target and may
                # have created a new document/tab. Do not refocus an older tab.
                focused = True
                focus_message = "Preserving the window focused by the preceding plan step"
            elif target_window:
                focused, focus_message = engine.focus_app(str(target_window))
            else:
                focused = engine.auto_focus_most_relevant()
                focus_message = "Focused the most recently relevant application" if focused else "No target window could be focused"

            # Never paste into an arbitrary foreground window after a failed focus.
            if not focused:
                return {
                    "status": "error",
                    "action": "type_text",
                    "target_window": target_window,
                    "message": focus_message,
                    "error": f"Could not focus the requested target window: {target_window or 'active application'}"
                }

            time.sleep(max(0.3, delay))
            result = set_text_to_clipboard(text, target_window=None if preserve_focus else target_window)
            if result.get("status") != "success":
                return {
                    "status": "error",
                    "action": "type_text",
                    "target_window": target_window,
                    "message": "Text was not pasted.",
                    "error": result.get("error", "Clipboard paste failed")
                }

            return {
                "status": "success",
                "action": "type_text",
                "target_window": target_window,
                "message": f"Sent the paste shortcut to the focused window{': ' + str(target_window) if target_window else ''}.",
                "result": {"characters": len(text), "method": "clipboard_paste"},
                "verification": {"focus_confirmed": True, "paste_shortcut_sent": True},
                "error": None
            }
        except ImportError as exc:
            return {"status": "error", "action": "type_text", "error": f"Missing automation dependency: {exc}"}
        except Exception as exc:
            logger.exception("TypeTextTool error")
            return {"status": "error", "action": "type_text", "error": str(exc)}


class KeyboardShortcutTool(Tool):
    """Execute a keyboard shortcut."""

    def __init__(self):
        super().__init__("keyboard_shortcut", "Execute a keyboard shortcut", required_permission="B")

    def execute(self, **kwargs) -> dict:
        keys = kwargs.get("keys", "")
        if not keys:
            return {"status": "error", "error": "Missing required parameter: keys"}
        try:
            import pyautogui
            pyautogui.hotkey(*keys.split('+'))
            return {
                "status": "success",
                "action": "keyboard_shortcut",
                "keys": keys,
                "message": f"Executed keyboard shortcut: {keys}",
                "result": {"executed": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"KeyboardShortcutTool error: {e}")
            return {"status": "error", "error": str(e)}


class MouseMoveTool(Tool):
    """Move mouse to coordinates."""

    def __init__(self):
        super().__init__("mouse_move", "Move mouse to coordinates", required_permission="B")

    def execute(self, **kwargs) -> dict:
        x = kwargs.get("x", 0)
        y = kwargs.get("y", 0)
        duration = kwargs.get("duration", 0)
        try:
            import pyautogui
            pyautogui.moveTo(x, y, duration=duration)
            return {
                "status": "success",
                "action": "mouse_move",
                "coordinates": {"x": x, "y": y},
                "message": f"Moved mouse to ({x}, {y})",
                "result": {"moved": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"MouseMoveTool error: {e}")
            return {"status": "error", "error": str(e)}


class MouseClickTool(Tool):
    """Click mouse."""

    def __init__(self):
        super().__init__("mouse_click", "Click mouse", required_permission="B")

    def execute(self, **kwargs) -> dict:
        x = kwargs.get("x")
        y = kwargs.get("y")
        button = kwargs.get("button", "left")
        clicks = kwargs.get("clicks", 1)
        try:
            import pyautogui
            if x is not None and y is not None:
                pyautogui.click(x, y, button=button, clicks=clicks)
            else:
                pyautogui.click(button=button, clicks=clicks)
            return {
                "status": "success",
                "action": "mouse_click",
                "button": button,
                "clicks": clicks,
                "message": f"Clicked {button} button {clicks} time(s)",
                "result": {"clicked": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"MouseClickTool error: {e}")
            return {"status": "error", "error": str(e)}


class MouseScrollTool(Tool):
    """Scroll mouse wheel."""

    def __init__(self):
        super().__init__("mouse_scroll", "Scroll mouse wheel", required_permission="B")

    def execute(self, **kwargs) -> dict:
        clicks = kwargs.get("clicks", 3)
        x = kwargs.get("x")
        y = kwargs.get("y")
        try:
            import pyautogui
            if x is not None and y is not None:
                pyautogui.scroll(clicks, x=x, y=y)
            else:
                pyautogui.scroll(clicks)
            return {
                "status": "success",
                "action": "mouse_scroll",
                "clicks": clicks,
                "message": f"Scrolled mouse wheel by {clicks}",
                "result": {"scrolled": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"MouseScrollTool error: {e}")
            return {"status": "error", "error": str(e)}


class SelectTextTool(Tool):
    """Select text."""

    def __init__(self):
        super().__init__("select_text", "Select text", required_permission="B")

    def execute(self, **kwargs) -> dict:
        method = kwargs.get("method", "all")
        try:
            import pyautogui
            if method == "all":
                pyautogui.hotkey('ctrl', 'a')
            elif method == "word":
                pyautogui.hotkey('ctrl', 'shift', 'right')
            elif method == "line":
                pyautogui.hotkey('ctrl', 'shift', 'down')
            elif method == "paragraph":
                pyautogui.hotkey('ctrl', 'shift', 'down')
            return {
                "status": "success",
                "action": "select_text",
                "method": method,
                "message": f"Selected text using {method} method",
                "result": {"selected": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"SelectTextTool error: {e}")
            return {"status": "error", "error": str(e)}


class CopyPasteTool(Tool):
    """Copy, cut, or paste text."""

    def __init__(self):
        super().__init__("copy_paste", "Copy, cut, or paste text", required_permission="B")

    def execute(self, **kwargs) -> dict:
        action = kwargs.get("action", "copy")
        if action not in ("copy", "cut", "paste"):
            return {"status": "error", "error": f"Invalid action: {action}. Must be copy, cut, or paste"}
        try:
            import pyautogui
            if action == "copy":
                pyautogui.hotkey('ctrl', 'c')
            elif action == "cut":
                pyautogui.hotkey('ctrl', 'x')
            elif action == "paste":
                pyautogui.hotkey('ctrl', 'v')
            return {
                "status": "success",
                "action": "copy_paste",
                "operation": action,
                "message": f"Performed {action} operation",
                "result": {"executed": True},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyautogui not installed"}
        except Exception as e:
            logger.error(f"CopyPasteTool error: {e}")
            return {"status": "error", "error": str(e)}


class GetClipboardTool(Tool):
    """Get clipboard content."""

    def __init__(self):
        super().__init__("get_clipboard", "Get clipboard content", required_permission="A")

    def execute(self, **kwargs) -> dict:
        try:
            import pyperclip
            content = pyperclip.paste()
            return {
                "status": "success",
                "action": "get_clipboard",
                "message": "Retrieved clipboard content",
                "result": {"content": content, "length": len(content)},
                "verification": {"has_content": bool(content)},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyperclip not installed"}
        except Exception as e:
            logger.error(f"GetClipboardTool error: {e}")
            return {"status": "error", "error": str(e)}


class SetClipboardTool(Tool):
    """Set clipboard content."""

    def __init__(self):
        super().__init__("set_clipboard", "Set clipboard content", required_permission="B")

    def execute(self, **kwargs) -> dict:
        content = kwargs.get("content", "")
        if not content:
            return {"status": "error", "error": "Missing required parameter: content"}
        try:
            import pyperclip
            pyperclip.copy(content)
            return {
                "status": "success",
                "action": "set_clipboard",
                "message": "Set clipboard content",
                "result": {"length": len(content)},
                "verification": {"success": True},
                "error": None
            }
        except ImportError:
            return {"status": "error", "error": "pyperclip not installed"}
        except Exception as e:
            logger.error(f"SetClipboardTool error: {e}")
            return {"status": "error", "error": str(e)}


class WriteFileTool(Tool):
    """Write content to a file with proper verification."""

    def __init__(self):
        super().__init__("write_file", "Write content to a file", required_permission="B")

    def execute(self, **kwargs) -> dict:
        """Write content to a file and verify the write was successful.

        Args:
            path: Full path to the file to write
            content: Content to write (string)
            encoding: File encoding (default: utf-8)

        Returns:
            Dict with status, verification info, and any error details
        """
        from alice.core.config import Config
        from alice.computer.file_operations import FileOperations
        from pathlib import Path

        path = kwargs.get("path")
        content = kwargs.get("content", "")
        encoding = kwargs.get("encoding", "utf-8")

        if not path:
            return {
                "status": "error",
                "action": "write_file",
                "message": "Missing required parameter: path",
                "error": "Missing required parameter: path",
                "verification": {"file_created": False}
            }

        try:
            # Load config to get allowed locations
            config = Config.load()
            access = ComputerAccessManager(config)
            file_path = Path(path).expanduser()
            resolved_path = file_path.resolve(strict=False)
            if not access.path_allowed(resolved_path):
                return {"status": "blocked", "action": "write_file", "path": str(resolved_path),
                        "error": f"Path is outside ALICE's enabled computer-access scope: {resolved_path}"}
            exists = resolved_path.exists()
            if exists and access.protected_destructive_path(resolved_path):
                return {"status": "blocked", "action": "write_file", "path": str(resolved_path),
                        "error": "Refusing to overwrite a protected Windows system file."}
            permission = "edit_files" if exists else "create_files_folders"
            setting = "allow_edit_files" if exists else "allow_create_files_folders"
            if not bool(getattr(config.automation, setting, True)):
                return {"status": "blocked", "action": "write_file", "path": str(resolved_path),
                        "error": f"{permission.replace('_', ' ').title()} permission is disabled."}

            # The application layer asks for confirmation before overwriting.
            # Continue only after that central approval has been granted.
            allowed_locations = [str(root) for root in access.roots()]

            # Check if path is in allowed locations
            if allowed_locations:
                is_allowed = any(
                    ComputerAccessManager(config).path_allowed(resolved_path)
                    for loc in allowed_locations
                )
                if not is_allowed:
                    # Also check if parent directory is in allowed locations
                    parent_allowed = any(
                        ComputerAccessManager(config).path_allowed(resolved_path.parent)
                        for loc in allowed_locations
                    )
                    if not parent_allowed:
                        return {
                            "status": "error",
                            "action": "write_file",
                            "path": str(file_path),
                            "message": f"Path not in allowed locations: {path}",
                            "error": f"Path not in allowed locations: {path}",
                            "verification": {"file_created": False, "allowed_locations": allowed_locations}
                        }

            # Ensure parent directory exists
            resolved_path.parent.mkdir(parents=True, exist_ok=True)

            # Write content to file
            resolved_path.write_text(content, encoding=encoding)

            # Small delay to ensure write completes
            import time
            time.sleep(0.1)

            # Verify file exists and has correct content
            if resolved_path.exists():
                # Read back and verify content
                verify_content = resolved_path.read_text(encoding=encoding)
                if verify_content == content:
                    return {
                        "status": "success",
                        "action": "write_file",
                        "path": str(file_path),
                        "message": f"Created file: {file_path}",
                        "result": {
                            "path": str(file_path),
                            "size": resolved_path.stat().st_size,
                            "lines": len(content.splitlines()) if content else 0
                        },
                        "verification": {
                            "file_created": True,
                            "content_match": True,
                            "file_size": resolved_path.stat().st_size
                        },
                        "error": None
                    }
                else:
                    return {
                        "status": "error",
                        "action": "write_file",
                        "path": str(file_path),
                        "message": f"File created but content verification failed",
                        "error": "Content mismatch after write",
                        "verification": {"file_created": True, "content_match": False}
                    }
            else:
                return {
                    "status": "error",
                    "action": "write_file",
                    "path": str(file_path),
                    "message": f"File was not created",
                    "error": "File not found after write operation",
                    "verification": {"file_created": False}
                }

        except PermissionError as e:
            return {
                "status": "error",
                "action": "write_file",
                "path": str(path),
                "message": f"Permission denied: {path}",
                "error": str(e),
                "verification": {"file_created": False}
            }
        except Exception as e:
            logger.error(f"WriteFileTool error: {e}")
            return {
                "status": "error",
                "action": "write_file",
                "path": str(path),
                "message": str(e),
                "error": str(e),
                "verification": {"file_created": False}
            }


class DeleteFileTool(Tool):
    """Delete a file from the filesystem."""

    def __init__(self):
        super().__init__("delete_file", "Delete a file", required_permission="B")

    def execute(self, **kwargs) -> dict:
        """Delete a file and verify the deletion.

        Args:
            path: Full path to the file to delete
            confirm: Whether to require confirmation (default: True, but auto-confirmed for B if configured)

        Returns:
            Dict with status and verification info
        """
        from alice.core.config import Config
        from alice.computer.file_operations import FileOperations
        from pathlib import Path

        path = kwargs.get("path")
        if not path:
            return {
                "status": "error",
                "action": "delete_file",
                "error": "Missing required parameter: path"
            }

        try:
            config = Config.load()
            access = ComputerAccessManager(config)
            file_path = Path(path).expanduser()
            resolved_path = file_path.resolve(strict=False)
            if not access.permission_enabled("delete_file"):
                return {"status": "blocked", "action": "delete_file", "error": "File deletion is disabled in ALICE settings."}
            allowed, reason = access.validate_path(resolved_path)
            if not allowed:
                return {"status": "blocked", "action": "delete_file", "error": reason}
            if access.protected_destructive_path(resolved_path):
                return {"status": "blocked", "action": "delete_file", "error": "Refusing to delete a protected Windows system location."}

            fo = FileOperations(config)
            success, message, details = fo.delete_file(str(file_path))

            if success:
                return {
                    "status": "success",
                    "action": "delete_file",
                    "path": str(file_path),
                    "message": message,
                    "result": details,
                    "verification": {"file_deleted": True}
                }
            else:
                return {
                    "status": "error",
                    "action": "delete_file",
                    "path": str(file_path),
                    "message": message,
                    "error": message,
                    "verification": {"file_deleted": False}
                }

        except Exception as e:
            logger.error(f"DeleteFileTool error: {e}")
            return {
                "status": "error",
                "action": "delete_file",
                "path": str(path),
                "message": str(e),
                "error": str(e),
                "verification": {"file_deleted": False}
            }


class DeleteFolderTool(Tool):
    """Delete a folder and its contents."""

    def __init__(self):
        super().__init__("delete_folder", "Delete a folder and its contents", required_permission="B")

    def execute(self, **kwargs) -> dict:
        """Delete a folder and verify the deletion.

        Args:
            path: Full path to the folder to delete
            recursive: Whether to delete contents recursively (default: True)

        Returns:
            Dict with status and verification info
        """
        from alice.core.config import Config
        from alice.computer.file_operations import FileOperations
        from pathlib import Path

        path = kwargs.get("path")
        recursive = kwargs.get("recursive", True)

        if not path:
            return {
                "status": "error",
                "action": "delete_folder",
                "error": "Missing required parameter: path"
            }

        try:
            config = Config.load()
            access = ComputerAccessManager(config)
            folder_path = Path(path).expanduser()
            resolved_path = folder_path.resolve(strict=False)
            if not access.permission_enabled("delete_folder"):
                return {"status": "blocked", "action": "delete_folder", "error": "Folder deletion is disabled in ALICE settings."}
            allowed, reason = access.validate_path(resolved_path)
            if not allowed:
                return {"status": "blocked", "action": "delete_folder", "error": reason}
            if access.protected_destructive_path(resolved_path):
                return {"status": "blocked", "action": "delete_folder", "error": "Refusing to delete a protected Windows system location."}

            fo = FileOperations(config)
            success, message, details = fo.delete_folder(str(folder_path), recursive=recursive)

            if success:
                return {
                    "status": "success",
                    "action": "delete_folder",
                    "path": str(folder_path),
                    "message": message,
                    "result": details,
                    "verification": {"folder_deleted": True}
                }
            else:
                return {
                    "status": "error",
                    "action": "delete_folder",
                    "path": str(folder_path),
                    "message": message,
                    "error": message,
                    "verification": {"folder_deleted": False}
                }

        except Exception as e:
            logger.error(f"DeleteFolderTool error: {e}")
            return {
                "status": "error",
                "action": "delete_folder",
                "path": str(path),
                "message": str(e),
                "error": str(e),
                "verification": {"folder_deleted": False}
            }


class SystemInfoTool(Tool):
    """Get system information (CPU, RAM, GPU usage)."""

    def __init__(self):
        super().__init__("system_info", "Get system information (CPU, RAM, GPU usage)", required_permission="A")

    def execute(self, **kwargs) -> dict:
        """Get system information and usage stats.

        Returns:
            Dict with CPU, RAM, GPU usage information
        """
        from alice.computer.engine import ComputerEngine

        engine = ComputerEngine()
        info = engine.get_system_info()

        return {
            "status": "success",
            "action": "system_info",
            "cpu_percent": info.get("cpu_percent", 0),
            "ram_percent": info.get("ram_percent", 0),
            "ram_used_gb": info.get("ram_used_gb", 0),
            "ram_total_gb": info.get("ram_total_gb", 0),
            "gpu_percent": info.get("gpu_percent", 0),
            "vram_mb": info.get("vram_mb", 0),
            "verification": {"success": True}
        }


class EmergencyStopTool(Tool):
    """Emergency stop all automation."""

    def __init__(self):
        super().__init__("emergency_stop", "Emergency stop all automation immediately", required_permission="B")

    def execute(self, **kwargs) -> dict:
        """Emergency stop all running automation tasks.

        This tool immediately cancels all ongoing automation and prevents
        further tool calls until explicitly reset by the user.

        Returns:
            Dict with status and confirmation message
        """
        import asyncio
        from alice.core.config import Config

        config = Config.load()
        config.emergency_stop_requested = True

        return {
            "status": "success",
            "action": "emergency_stop",
            "message": "Emergency stop activated. All automation has been halted.",
            "verification": {"stop_requested": True}
        }


class ToolDispatcher:
    """Central dispatcher for tool execution with async support."""

    def __init__(self, tool_registry: ToolRegistry, config: Any):
        self.tool_registry = tool_registry
        self.config = config
        automation = getattr(config, 'automation', None)
        self.max_tool_calls = getattr(automation, 'max_tool_calls', 5) or 5
        self.call_count = 0

    def execute(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a tool by name with arguments.

        Handles async tools by running them in an event loop if needed.
        """
        from alice.core.config import Config
        config = Config.load()
        self.call_count += 1
        if self.call_count > self.max_tool_calls:
            return {"status": "error", "error": f"Exceeded maximum tool calls ({self.max_tool_calls})"}

        tool = self.tool_registry.get(tool_name)
        if not tool:
            return {"status": "error", "error": f"Tool '{tool_name}' not found"}

        try:
            result = tool.execute(**arguments)
            return result
        except Exception as e:
            logger.error(f"Tool execution error for {tool_name}: {e}")
            return {"status": "error", "error": str(e)}

    async def execute_async(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a tool asynchronously without blocking the chat event loop."""
        tool = self.tool_registry.get(tool_name)
        if not tool:
            return {"status": "error", "error": f"Tool '{tool_name}' not found"}

        self.call_count += 1
        if self.call_count > self.max_tool_calls:
            return {"status": "error", "error": f"Exceeded maximum tool calls ({self.max_tool_calls})"}

        try:
            async_method = getattr(tool, "_execute_async", None)
            if callable(async_method):
                result = await async_method(**arguments)
            else:
                result = await asyncio.to_thread(tool.execute, **arguments)
            return result if isinstance(result, dict) else {"status": "success", "result": result}
        except Exception as exc:
            logger.exception("Async tool execution error for %s", tool_name)
            return {"status": "error", "error": str(exc)}



class RememberInformationTool(Tool):
    """Store a durable, useful, non-sensitive fact in ALICE local memory."""

    def __init__(self):
        super().__init__(
            "remember_information",
            "Save a useful, durable, non-sensitive preference, project detail, decision, or folder structure to ALICE local memory. Never store credentials or sensitive personal information.",
            required_permission="A",
        )

    def execute(self, **kwargs) -> dict:
        """Args:
            key: Short stable title for the memory (required).
            value: Durable, non-sensitive information to remember (required).
            category: Optional grouping such as project, preference, or workflow.
        """
        try:
            from alice.core.config import Config
            from alice.agent.memory import AgentMemory
            config = Config.load()
            memory = AgentMemory(
                config.data_dir,
                enabled=bool(getattr(config.privacy, "save_memory", True)),
            )
            return memory.remember(
                kwargs.get("key", ""),
                kwargs.get("value", ""),
                kwargs.get("category", "general"),
            )
        except Exception as exc:
            logger.exception("Could not save agent memory")
            return {"status": "error", "error": str(exc)}


class RecallInformationTool(Tool):
    """Retrieve matching non-sensitive facts from ALICE's local memory."""

    def __init__(self):
        super().__init__(
            "recall_information",
            "Search ALICE's local memory for a relevant previously saved preference or fact.",
            required_permission="A",
        )

    def execute(self, **kwargs) -> dict:
        """Args:
            query: Search phrase for relevant saved memories (required).
            limit: Maximum number of matching memories to return; defaults to 5.
        """
        try:
            from alice.core.config import Config
            from alice.agent.memory import AgentMemory
            config = Config.load()
            memory = AgentMemory(
                config.data_dir,
                enabled=bool(getattr(config.privacy, "save_memory", True)),
            )
            return memory.recall(kwargs.get("query", ""), kwargs.get("limit", 5))
        except Exception as exc:
            logger.exception("Could not recall agent memory")
            return {"status": "error", "error": str(exc), "memories": []}


class ListInformationTool(Tool):
    """List the user's saved local memories for inspection."""

    def __init__(self):
        super().__init__(
            "list_information",
            "List the user's saved ALICE memories so they can inspect what is stored.",
            required_permission="A",
        )

    def execute(self, **kwargs) -> dict:
        """Args:
            limit: Maximum number of memories to list; defaults to 100.
        """
        try:
            from alice.core.config import Config
            from alice.agent.memory import AgentMemory
            config = Config.load()
            memory = AgentMemory(
                config.data_dir,
                enabled=bool(getattr(config.privacy, "save_memory", True)),
            )
            return memory.list_memories(kwargs.get("limit", 100))
        except Exception as exc:
            logger.exception("Could not list ALICE memory")
            return {"status": "error", "error": str(exc), "memories": []}


class ForgetInformationTool(Tool):
    """Remove one saved memory by its exact title."""

    def __init__(self):
        super().__init__(
            "forget_information",
            "Delete one saved ALICE memory by its exact title when the user asks to forget it.",
            required_permission="A",
        )

    def execute(self, **kwargs) -> dict:
        """Args:
            key: Exact title of the memory to delete (required).
        """
        try:
            from alice.core.config import Config
            from alice.agent.memory import AgentMemory
            config = Config.load()
            memory = AgentMemory(
                config.data_dir,
                enabled=bool(getattr(config.privacy, "save_memory", True)),
            )
            return memory.forget(kwargs.get("key", ""))
        except Exception as exc:
            logger.exception("Could not delete ALICE memory")
            return {"status": "error", "error": str(exc)}


class InspectActiveWindowTool(Tool):
    """Read labels and control types from the currently focused Windows window."""

    def __init__(self):
        super().__init__(
            "inspect_active_window",
            "Inspect the active window title and visible UI Automation control labels. Does not read typed field contents.",
            required_permission="A",
        )

    def execute(self, **kwargs) -> dict:
        try:
            import win32gui
            from pywinauto import Application
            handle = int(win32gui.GetForegroundWindow() or 0)
            if not handle:
                return {"status": "error", "error": "There is no active foreground window."}
            window = Application(backend="uia").connect(handle=handle, timeout=5).window(handle=handle)
            title = str(window.window_text() or "")
            controls = []
            for control in window.descendants():
                try:
                    if not control.is_visible():
                        continue
                    info = control.element_info
                    control_type = str(getattr(info, "control_type", "") or "")
                    # Never expose the contents of edit controls, documents or password fields.
                    if control_type in {"Edit", "Document", "TextBox", "Password"}:
                        continue
                    name = str(getattr(info, "name", "") or "").strip()
                    if not name:
                        continue
                    controls.append({
                        "name": name[:180],
                        "control_type": control_type[:60],
                        "automation_id": str(getattr(info, "automation_id", "") or "")[:100],
                        "enabled": bool(control.is_enabled()),
                    })
                    if len(controls) >= 80:
                        break
                except Exception:
                    continue
            return {
                "status": "success",
                "window_title": title[:240],
                "control_count": len(controls),
                "controls": controls,
                "message": f"Inspected the active window '{title[:120]}' and found {len(controls)} labelled controls.",
            }
        except Exception as exc:
            logger.exception("Active window inspection failed")
            return {"status": "error", "error": f"Could not inspect the active window: {exc}"}


class ClickUIElementTool(Tool):
    """Click one uniquely matched control in the active window."""

    def __init__(self):
        super().__init__(
            "click_ui_element",
            "Click a visible enabled control in the active window by its exact accessible name and optional control type.",
            required_permission="B",
        )

    def execute(self, **kwargs) -> dict:
        requested_name = str(kwargs.get("name") or "").strip()
        requested_type = str(kwargs.get("control_type") or "").strip().casefold()
        if not requested_name:
            return {"status": "error", "error": "A control name is required."}
        try:
            import win32gui
            from pywinauto import Application
            handle = int(win32gui.GetForegroundWindow() or 0)
            if not handle:
                return {"status": "error", "error": "There is no active foreground window."}
            window = Application(backend="uia").connect(handle=handle, timeout=5).window(handle=handle)
            matches = []
            for control in window.descendants():
                try:
                    info = control.element_info
                    name = str(getattr(info, "name", "") or "").strip()
                    control_type = str(getattr(info, "control_type", "") or "")
                    if name.casefold() != requested_name.casefold():
                        continue
                    if requested_type and control_type.casefold() != requested_type:
                        continue
                    if not control.is_visible() or not control.is_enabled():
                        continue
                    if not callable(getattr(control, "click_input", None)):
                        continue
                    matches.append(control)
                    if len(matches) > 1:
                        break
                except Exception:
                    continue
            if not matches:
                return {
                    "status": "error",
                    "error": f"No visible enabled control exactly named '{requested_name}' was found in the active window.",
                    "verification": {"clicked": False},
                }
            if len(matches) != 1:
                return {
                    "status": "error",
                    "error": f"More than one active-window control is named '{requested_name}'. Inspect the window and specify a control type.",
                    "verification": {"clicked": False, "ambiguous": True},
                }
            matches[0].click_input()
            return {
                "status": "success",
                "message": f"Clicked '{requested_name}' in the active window.",
                "verification": {"clicked": True, "exact_name_match": True},
            }
        except Exception as exc:
            logger.exception("UI Automation click failed")
            return {"status": "error", "error": f"Could not click the requested UI control: {exc}"}


def create_default_tools() -> ToolRegistry:
    """Create and register all default tools."""
    registry = ToolRegistry()

    # App control tools
    registry.register(OpenAppTool())
    registry.register(CloseAppTool())
    registry.register(FocusAppTool())
    registry.register(ListInstalledAppsTool())

    # File and folder tools
    registry.register(CreateFolderTool())
    registry.register(SearchFilesTool())
    registry.register(ReadFileTool())
    registry.register(MoveFileTool())
    registry.register(WriteFileTool())
    registry.register(DeleteFileTool())
    registry.register(DeleteFolderTool())

    # Browser tools
    registry.register(BrowserOpenTool())
    registry.register(BrowserExtractTool())
    registry.register(BrowserDownloadTool())
    registry.register(BrowserScreenshotTool())

    # ALICE lifecycle tools
    registry.register(CloseAllAppsTool())
    registry.register(GetOpenAppsTool())
    registry.register(GetAppStatusTool())

    # Input simulation tools
    registry.register(TypeTextTool())
    registry.register(KeyboardShortcutTool())
    registry.register(MouseMoveTool())
    registry.register(MouseClickTool())
    registry.register(MouseScrollTool())
    registry.register(SelectTextTool())
    registry.register(CopyPasteTool())
    registry.register(GetClipboardTool())
    registry.register(SetClipboardTool())

    # Local memory tools (automatic curation is governed by the agent system prompt)
    registry.register(RememberInformationTool())
    registry.register(RecallInformationTool())
    registry.register(ListInformationTool())
    registry.register(ForgetInformationTool())

    # Semantic Windows UI Automation (read-only inspection + approved clicks)
    registry.register(InspectActiveWindowTool())
    registry.register(ClickUIElementTool())

    # System and emergency tools
    registry.register(SystemInfoTool())
    registry.register(EmergencyStopTool())

    return registry