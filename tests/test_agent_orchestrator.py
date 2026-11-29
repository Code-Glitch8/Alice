from __future__ import annotations

import json

from alice.agent.orchestrator import AgentOrchestrator


def test_agent_run_records_goal_phases_and_successful_tool(tmp_path):
    agent = AgentOrchestrator(tmp_path)
    run_id = agent.start_task("Open Notepad and type a note")
    agent.set_phase("acting", "Opening Notepad")
    agent.record_tool_result("open_app", {"status": "success", "message": "Notepad opened"})
    finished = agent.finish_task("Notepad is open.")

    assert finished["run_id"] == run_id
    assert finished["status"] == "completed"
    assert finished["tools"][0]["tool"] == "open_app"
    assert [event["phase"] for event in finished["events"]][:2] == ["planning", "acting"]
    saved = json.loads((tmp_path / "agent_runs" / f"{run_id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "completed"


def test_agent_run_marks_blocked_or_failed_tool_as_partial(tmp_path):
    agent = AgentOrchestrator(tmp_path)
    agent.start_task("Move a file")
    agent.record_tool_result("move_file", {"status": "blocked", "error": "Approval required"})
    finished = agent.finish_task("The move was not approved.")

    assert finished["status"] == "partial"
    assert finished["phase"] == "needs_attention"


def test_agent_run_can_be_non_persistent(tmp_path):
    agent = AgentOrchestrator(tmp_path, persist=False)
    agent.start_task("Answer a question")
    agent.finish_task("Answered.")

    assert not (tmp_path / "agent_runs").exists()
    assert agent.recent_runs() == []


def test_agent_failure_is_recorded(tmp_path):
    agent = AgentOrchestrator(tmp_path)
    agent.start_task("Complete a task")
    agent.fail_task("Provider unavailable")

    assert agent.active_run["status"] == "failed"
    assert agent.active_run["summary"] == "Provider unavailable"
