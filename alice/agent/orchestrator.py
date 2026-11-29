"""Goal-oriented task lifecycle, progress events, and optional local run history."""
from __future__ import annotations
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _short(value: Any, limit: int = 420) -> str:
    text = str(value if value is not None else "")
    return text if len(text) <= limit else text[:limit] + "…"

class AgentOrchestrator:
    """Track one bounded agent run around ALICE's permission-aware dispatcher.

    The orchestrator does not execute tools. It records lifecycle and tool
    outcomes while the existing planner and policy layer perform the work.
    """
    def __init__(self, data_dir: str | Path, *, persist: bool = True, max_runs: int = 40):
        self.run_dir = Path(data_dir).expanduser() / "agent_runs"
        self.persist = bool(persist)
        self.max_runs = max(5, int(max_runs))
        self.active_run: Optional[Dict[str, Any]] = None

    def start_task(self, goal: str) -> str:
        run_id = uuid.uuid4().hex
        self.active_run = {
            "run_id": run_id, "goal": _short(goal, 1400), "status": "running",
            "phase": "planning", "started_at": _now(), "updated_at": _now(),
            "finished_at": None, "tools": [], "events": [], "summary": "",
        }
        self._event("planning", "Understanding the request and selecting an execution path.")
        self._save()
        return run_id

    def set_phase(self, phase: str, detail: str = "") -> None:
        if not self.active_run:
            return
        self._event(str(phase or "working"), detail)
        self._save()

    def record_tool_result(self, tool_name: str, result: Any) -> None:
        if not self.active_run:
            return
        payload = result if isinstance(result, dict) else {"result": result}
        item = {
            "tool": str(tool_name), "status": str(payload.get("status", "unknown")),
            "detail": _short(payload.get("message") or payload.get("error") or payload.get("path") or payload.get("result") or "", 420),
            "recorded_at": _now(),
        }
        self.active_run["tools"].append(item)
        self._event("observing", f"{tool_name}: {item['status']}")
        if item["status"] not in {"success", "completed", "navigated", "search_completed"}:
            self._event("recovering", f"{tool_name} did not report success; inspect the result before deciding what to do next.")
        self._save()

    def finish_task(self, summary: str = "") -> Dict[str, Any]:
        if not self.active_run:
            return {}
        tools = self.active_run.get("tools", [])
        failed = any(item.get("status") not in {"success", "completed", "navigated", "search_completed"} for item in tools)
        self.active_run["status"] = "partial" if failed else "completed"
        self.active_run["summary"] = _short(summary, 1600)
        self.active_run["finished_at"] = _now()
        self._event("needs_attention" if failed else "completed", "Task execution finished; final status reflects recorded tool results.")
        self._save()
        return dict(self.active_run)

    def fail_task(self, error: str) -> None:
        if not self.active_run:
            return
        self.active_run["status"] = "failed"
        self.active_run["summary"] = _short(error, 1000)
        self.active_run["finished_at"] = _now()
        self._event("failed", _short(error, 300))
        self._save()

    def recent_runs(self) -> list[Dict[str, Any]]:
        if not self.persist or not self.run_dir.exists():
            return []
        runs = []
        for path in sorted(self.run_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(item, dict):
                    runs.append(item)
            except (OSError, json.JSONDecodeError):
                continue
            if len(runs) >= self.max_runs:
                break
        return runs

    def _event(self, phase: str, detail: str) -> None:
        if not self.active_run:
            return
        self.active_run["phase"] = phase
        self.active_run["updated_at"] = _now()
        events = self.active_run.setdefault("events", [])
        events.append({"phase": phase, "detail": _short(detail, 420), "at": _now()})
        if len(events) > 100:
            del events[:-100]

    def _save(self) -> None:
        if not self.persist or not self.active_run:
            return
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            destination = self.run_dir / f"{self.active_run['run_id']}.json"
            temporary = destination.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(self.active_run, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, destination)
            old = sorted(self.run_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for stale in old[self.max_runs:]:
                try:
                    stale.unlink()
                except OSError:
                    pass
        except OSError:
            # Run tracking must never block a real desktop task.
            pass
