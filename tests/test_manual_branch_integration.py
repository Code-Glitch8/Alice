"""Focused regressions for manually integrated ALICE branch features."""

import asyncio
from unittest.mock import AsyncMock

from alice.core.application import AliceApplication
from alice.core.config import Config
from alice.planner.legacy_planner import TaskPlanner
from alice.tools.tools import BrowserOpenTool, Tool


def test_plain_unquoted_notepad_text_is_planned_as_literal_text():
    steps = TaskPlanner(tool_registry=None).plan(
        "open notepad and write my favourite color"
    )

    assert [step.tool_name for step in steps] == [
        "open_app", "focus_app", "keyboard_shortcut", "type_text"
    ]
    assert steps[-1].parameters["text"] == "my favourite color"
    assert steps[-1].parameters["target_window"] == "notepad"
    assert steps[-1].parameters["preserve_focus"] is True


def test_short_note_request_still_uses_local_content_generation():
    steps = TaskPlanner(tool_registry=None).plan(
        "open notepad and write a short note about cows"
    )

    assert steps[-1].tool_name == "type_text"
    assert steps[-1].parameters["generate_topic"] == "cows"
    assert "text" not in steps[-1].parameters


def test_alice_chrome_uses_its_own_profile_even_when_user_profile_exists(
    monkeypatch, tmp_path
):
    local_app_data = tmp_path / "AppData" / "Local"
    user_chrome_profile = local_app_data / "Google" / "Chrome" / "User Data"
    user_chrome_profile.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))

    profile = BrowserOpenTool._resolve_profile_dir()

    assert profile == local_app_data / "ALICE" / "ChromeProfile"
    assert profile != user_chrome_profile


class _CategoryBProbe(Tool):
    def __init__(self):
        super().__init__("category_b_probe", "test permission", required_permission="B")

    def execute(self, **_kwargs):
        return {"status": "success"}


def test_category_b_requires_explicit_frontend_approval():
    config = Config()
    config.automation.require_confirm_category_b = True
    app = AliceApplication.__new__(AliceApplication)
    app.config = config
    app.automation_config = config.automation
    app.permission_confirmation_callback = AsyncMock(return_value=True)

    permitted = asyncio.run(
        app._is_action_permitted(_CategoryBProbe(), "Perform a protected action")
    )

    assert permitted is True
    app.permission_confirmation_callback.assert_awaited_once_with(
        "category_b_probe", "Perform a protected action"
    )


def test_category_b_is_denied_when_frontend_does_not_confirm():
    config = Config()
    config.automation.require_confirm_category_b = True
    app = AliceApplication.__new__(AliceApplication)
    app.config = config
    app.automation_config = config.automation
    app.permission_confirmation_callback = None

    permitted = asyncio.run(
        app._is_action_permitted(_CategoryBProbe(), "Perform a protected action")
    )

    assert permitted is False
