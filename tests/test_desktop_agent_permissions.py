from __future__ import annotations

from types import SimpleNamespace

import pytest

from alice.ai.runtime_manager import RuntimeManager
from alice.core.application import AliceApplication
from alice.core.config import Config


class FakeProvider:
    def __init__(self):
        self.current_model = None
        self.loaded_model = None

    def start_runtime(self):
        return True

    def load_model(self, model):
        self.loaded_model = model
        self.current_model = model
        return True

    def unload_model(self):
        self.current_model = None
        return True

    def stop_runtime(self):
        return True


@pytest.mark.asyncio
async def test_runtime_manager_loads_api_model_not_local_model():
    config = SimpleNamespace(ai=SimpleNamespace(
        provider_mode="api",
        api_model="remote/free-model",
        model_name="local-gemma",
        idle_timeout=300,
        auto_load=False,
    ))
    provider = FakeProvider()
    manager = RuntimeManager(provider, config)

    assert await manager.load_model() is True
    assert provider.loaded_model == "remote/free-model"


@pytest.mark.asyncio
async def test_semantic_ui_click_always_requires_explicit_confirmation(tmp_path):
    config = Config()
    config.data_dir = str(tmp_path)
    app = AliceApplication(config)
    tool = SimpleNamespace(name="click_ui_element", required_permission="B")
    approvals = []
    app.permission_confirmation_callback = lambda name, summary: approvals.append(name) or False

    allowed = await app._is_action_permitted(tool, "Click the Save button", {"name": "Save"})

    assert allowed is False
    assert approvals == ["click_ui_element"]


@pytest.mark.asyncio
async def test_semantic_ui_click_requires_live_callback(tmp_path):
    config = Config()
    config.data_dir = str(tmp_path)
    app = AliceApplication(config)
    tool = SimpleNamespace(name="click_ui_element", required_permission="B")
    app.permission_confirmation_callback = None

    assert await app._is_action_permitted(tool, "Click Save", {"name": "Save"}) is False
