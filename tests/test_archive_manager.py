from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from alice.computer.archive_manager import ArchiveManager, ArchiveError


def test_create_list_and_extract_zip_round_trip(tmp_path: Path):
    source = tmp_path / "Project"
    source.mkdir()
    (source / "main.py").write_text("print('hello')", encoding="utf-8")
    (source / "README.md").write_text("# Project", encoding="utf-8")
    archive = tmp_path / "Project.zip"

    created = ArchiveManager().create_zip([source], archive)
    assert created["files"] == 2
    entries = ArchiveManager().list_zip(archive)
    assert {item["name"] for item in entries if not item["is_directory"]} == {
        "Project/main.py", "Project/README.md"
    }

    destination = tmp_path / "extracted"
    result = ArchiveManager().extract_zip(archive, destination)
    assert result["files_extracted"] == 2
    assert (destination / "Project" / "main.py").read_text(encoding="utf-8") == "print('hello')"


def test_extract_rejects_zip_slip(tmp_path: Path):
    archive = tmp_path / "malicious.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../outside.txt", "bad")
    with pytest.raises(ArchiveError, match="Unsafe archive path"):
        ArchiveManager().extract_zip(archive, tmp_path / "out")
    assert not (tmp_path / "outside.txt").exists()


def test_extract_refuses_to_overwrite_existing_files(tmp_path: Path):
    archive = tmp_path / "data.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("note.txt", "new")
    destination = tmp_path / "out"
    destination.mkdir()
    (destination / "note.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ArchiveError, match="overwrite"):
        ArchiveManager().extract_zip(archive, destination)
    assert (destination / "note.txt").read_text(encoding="utf-8") == "keep"


def test_create_refuses_to_overwrite_existing_archive(tmp_path: Path):
    source = tmp_path / "a.txt"
    source.write_text("x", encoding="utf-8")
    archive = tmp_path / "a.zip"
    archive.write_text("existing", encoding="utf-8")
    with pytest.raises(ArchiveError, match="overwrite"):
        ArchiveManager().create_zip([source], archive)
