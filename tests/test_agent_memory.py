from __future__ import annotations

import json

import pytest

from alice.agent.memory import AgentMemory


def test_explicit_memory_is_saved_locally_and_recalled(tmp_path):
    memory = AgentMemory(tmp_path)
    saved = memory.remember("Preferred editor", "Use Visual Studio Code for Python projects.", "preference")

    assert saved["status"] == "success"
    recalled = memory.recall("Python editor preference")
    assert recalled["status"] == "success"
    assert recalled["memories"][0]["key"] == "Preferred editor"
    assert recalled["memories"][0]["value"] == "Use Visual Studio Code for Python projects."
    payload = json.loads((tmp_path / "agent_memory.json").read_text(encoding="utf-8"))
    assert payload["version"] == 1


def test_memory_is_disabled_by_privacy_setting(tmp_path):
    memory = AgentMemory(tmp_path, enabled=False)

    assert memory.remember("Editor", "VS Code")["status"] == "blocked"
    assert memory.recall("editor")["status"] == "blocked"
    assert not (tmp_path / "agent_memory.json").exists()


@pytest.mark.parametrize("value", [
    "my password is example123",
    "my API key is abc123",
    "save this one-time-password",
    "my home address is 123 Main Street",
    "my bank account number is 123456",
])
def test_memory_refuses_secrets_and_sensitive_details(tmp_path, value):
    memory = AgentMemory(tmp_path)

    with pytest.raises(ValueError):
        memory.remember("Private detail", value)


def test_memory_update_replaces_existing_key_without_duplicates(tmp_path):
    memory = AgentMemory(tmp_path)
    memory.remember("Theme", "Dark")
    memory.remember("theme", "Light")

    result = memory.recall("theme")
    assert len(result["memories"]) == 1
    assert result["memories"][0]["value"] == "Light"


def test_starter_profile_is_seeded_only_once_and_stays_local(tmp_path):
    memory = AgentMemory(tmp_path)

    first = memory.seed_starter_profile()
    second = memory.seed_starter_profile()

    assert first["status"] == "success"
    assert first["count"] >= 3
    assert second["status"] == "skipped"
    listed = memory.list_memories()
    assert listed["status"] == "success"
    assert listed["count"] == first["count"]
    assert any(item["key"] == "Ongoing projects" for item in listed["memories"])


def test_starter_profile_respects_disabled_memory(tmp_path):
    memory = AgentMemory(tmp_path, enabled=False)

    assert memory.seed_starter_profile()["status"] == "blocked"
    assert not (tmp_path / "agent_memory.json").exists()


def test_memory_can_be_inspected_updated_and_forgotten(tmp_path):
    memory = AgentMemory(tmp_path)
    memory.remember("Project tree", "ALICE project folders live under Desktop/ALICE.", "projects")

    assert memory.list_memories()["count"] == 1
    memory.remember("Project tree", "ALICE now uses Desktop/ALICE with app, docs, and tests.", "projects")
    assert memory.recall("ALICE project tree")["memories"][0]["value"].endswith("app, docs, and tests.")

    forgotten = memory.forget("Project tree")
    assert forgotten["status"] == "success"
    assert memory.list_memories()["count"] == 0
    assert memory.forget("Project tree")["status"] == "not_found"
