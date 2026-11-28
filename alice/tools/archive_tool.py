"""Tool adapter for safe ZIP operations."""
from __future__ import annotations

from alice.tools.tools import Tool
from alice.computer.archive_manager import ArchiveManager, ArchiveError
from alice.core.config import Config
from alice.core.access_manager import ComputerAccessManager


class ArchiveFilesTool(Tool):
    def __init__(self):
        super().__init__(
            "archive_files",
            "Create ZIP archives, extract ZIP archives, or list ZIP contents. "
            "Use operation=create with sources and archive_path; operation=extract with archive_path and destination; "
            "operation=list with archive_path. Extraction never overwrites existing files.",
            required_permission="B",
        )

    def execute(self, **kwargs) -> dict:
        operation = str(kwargs.get("operation", "")).casefold().strip()
        archive_path = kwargs.get("archive_path")
        config = Config.load()
        access = ComputerAccessManager(config)
        manager = ArchiveManager()
        try:
            if operation == "create":
                sources = kwargs.get("sources") or []
                if isinstance(sources, str):
                    sources = [sources]
                output = archive_path
                if not output and sources:
                    first = __import__("pathlib").Path(sources[0]).expanduser()
                    output = str(first.with_suffix(".zip"))
                if not output:
                    raise ArchiveError("archive_path is required.")
                for source in sources:
                    allowed, reason = access.validate_path(source)
                    if not allowed:
                        return {"status": "blocked", "action": "archive_files", "error": reason}
                allowed, reason = access.validate_path(output)
                if not allowed:
                    return {"status": "blocked", "action": "archive_files", "error": reason}
                result = manager.create_zip(sources, output)
            elif operation == "extract":
                destination = kwargs.get("destination")
                if not archive_path or not destination:
                    raise ArchiveError("archive_path and destination are required for extraction.")
                for path in (archive_path, destination):
                    allowed, reason = access.validate_path(path)
                    if not allowed:
                        return {"status": "blocked", "action": "archive_files", "error": reason}
                result = manager.extract_zip(archive_path, destination)
            elif operation == "list":
                if not archive_path:
                    raise ArchiveError("archive_path is required for listing.")
                allowed, reason = access.validate_path(archive_path)
                if not allowed:
                    return {"status": "blocked", "action": "archive_files", "error": reason}
                result = {"entries": manager.list_zip(archive_path)}
            else:
                raise ArchiveError("operation must be create, extract, or list.")
            return {"status": "success", "action": "archive_files", "operation": operation,
                    "message": f"ZIP {operation} completed.", "result": result,
                    "verification": {"completed": True}}
        except (ArchiveError, OSError, zipfile.BadZipFile if False else ArchiveError) as exc:
            return {"status": "error", "action": "archive_files", "error": str(exc),
                    "verification": {"completed": False}}
        except Exception as exc:
            return {"status": "error", "action": "archive_files", "error": str(exc),
                    "verification": {"completed": False}}
