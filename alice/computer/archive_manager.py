"""Safe ZIP creation, inspection, and extraction for ALICE."""
from __future__ import annotations

import os
import stat
import zipfile
from pathlib import Path, PurePosixPath


class ArchiveError(ValueError):
    pass


class ArchiveManager:
    """ZIP operations with path traversal, symlink, and overwrite safeguards."""

    MAX_FILES = 100_000
    MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024

    @staticmethod
    def _path(value: str | Path) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(str(value)))).resolve(strict=False)

    def create_zip(self, sources: list[str | Path], archive_path: str | Path) -> dict:
        if not sources:
            raise ArchiveError("Provide at least one file or folder to compress.")
        output = self._path(archive_path)
        if output.exists():
            raise ArchiveError(f"Archive already exists; refusing to overwrite: {output}")
        resolved_sources = [self._path(item) for item in sources]
        for source in resolved_sources:
            if not source.exists():
                raise ArchiveError(f"Source does not exist: {source}")
            if source == output or (source.is_dir() and self._within(output, source)):
                raise ArchiveError("The output ZIP cannot be inside a source folder.")
        output.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        try:
            with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for source in resolved_sources:
                    base = source.parent
                    if source.is_file():
                        zf.write(source, source.relative_to(base).as_posix())
                        count += 1
                    else:
                        for item in sorted(source.rglob("*")):
                            if item.is_symlink():
                                continue
                            arcname = item.relative_to(base).as_posix()
                            if item.is_dir():
                                zf.write(item, arcname.rstrip("/") + "/")
                            elif item.is_file():
                                zf.write(item, arcname)
                                count += 1
            with zipfile.ZipFile(output, "r") as check:
                bad = check.testzip()
                if bad:
                    raise ArchiveError(f"ZIP verification failed at: {bad}")
            return {"archive": str(output), "files": count, "size_bytes": output.stat().st_size}
        except Exception:
            output.unlink(missing_ok=True)
            raise

    def list_zip(self, archive_path: str | Path) -> list[dict]:
        archive = self._path(archive_path)
        if not archive.is_file():
            raise ArchiveError(f"ZIP file not found: {archive}")
        with zipfile.ZipFile(archive, "r") as zf:
            return [{"name": i.filename, "size": i.file_size, "compressed_size": i.compress_size,
                     "is_directory": i.is_dir()} for i in zf.infolist()]

    @staticmethod
    def _within(path: Path, root: Path) -> bool:
        try:
            return os.path.commonpath([str(path), str(root)]) == str(root)
        except ValueError:
            return False

    def extract_zip(self, archive_path: str | Path, destination: str | Path) -> dict:
        archive = self._path(archive_path)
        target = self._path(destination)
        if not archive.is_file():
            raise ArchiveError(f"ZIP file not found: {archive}")
        with zipfile.ZipFile(archive, "r") as zf:
            infos = zf.infolist()
            if len(infos) > self.MAX_FILES:
                raise ArchiveError("Archive contains too many entries.")
            total = sum(i.file_size for i in infos)
            if total > self.MAX_UNCOMPRESSED_BYTES:
                raise ArchiveError("Archive expands beyond ALICE's 2 GB safety limit.")
            safe_entries = []
            for info in infos:
                raw = info.filename.replace("\\", "/")
                name = PurePosixPath(raw)
                mode = (info.external_attr >> 16) & 0xFFFF
                if name.is_absolute() or any(part in ("..", "") for part in name.parts):
                    raise ArchiveError(f"Unsafe archive path rejected: {info.filename}")
                if stat.S_ISLNK(mode):
                    raise ArchiveError(f"Symbolic links are not extracted: {info.filename}")
                destination_path = (target / Path(*name.parts)).resolve(strict=False)
                if not self._within(destination_path, target):
                    raise ArchiveError(f"Unsafe archive path rejected: {info.filename}")
                safe_entries.append((info, destination_path))
            conflicts = [str(path) for info, path in safe_entries if not info.is_dir() and path.exists()]
            if conflicts:
                raise ArchiveError("Extraction would overwrite existing files: " + ", ".join(conflicts[:5]))
            target.mkdir(parents=True, exist_ok=True)
            extracted = 0
            for info, path in safe_entries:
                if info.is_dir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, path.open("xb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                extracted += 1
            return {"destination": str(target), "files_extracted": extracted}
