from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from alice.ai.openai_compatible_adapter import OpenAICompatibleAdapter
from alice.ai.provider_factory import create_ai_adapter


class _ProviderHandler(BaseHTTPRequestHandler):
    requests = []
    expected_key = "test-secret"

    def log_message(self, *_args):
        return

    def _send(self, code, payload, content_type="application/json"):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.__class__.requests.append(("GET", self.path, self.headers.get("Authorization")))
        expected_auth = f"Bearer {self.expected_key}" if self.expected_key else None
        if self.headers.get("Authorization") != expected_auth:
            return self._send(401, {"error": {"message": "invalid API key"}})
        if self.path == "/v1/models":
            return self._send(200, {"data": [{"id": "free-model:latest", "object": "model"}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.__class__.requests.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != f"Bearer {self.expected_key}":
            return self._send(401, {"error": {"message": "invalid API key"}})
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        if body.get("tools"):
            message = {
                "content": None,
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "open_app", "arguments": {"app_name": "notepad"}},
                }],
            }
        else:
            message = {"content": "API response from test model"}
        return self._send(200, {"choices": [{"message": message, "finish_reason": "stop"}]})


@pytest.fixture
def provider_server():
    _ProviderHandler.requests = []
    _ProviderHandler.expected_key = "test-secret"
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def _config(base_url, model="free-model:latest", *, key="test-secret", tools=True):
    ai = SimpleNamespace(
        api_base_url=base_url,
        api_model=model,
        api_timeout=5,
        api_key_protected="",
        api_supports_tools=tools,
        temperature=0.2,
        max_tokens=128,
    )
    return SimpleNamespace(ai=ai)


def test_api_provider_connection_and_text_chat(provider_server):
    adapter = OpenAICompatibleAdapter(_config(provider_server), api_key_override="test-secret")

    assert adapter.start_runtime() is True
    assert adapter.load_model("free-model:latest") is True
    answer = adapter.chat([{"role": "user", "content": "hello"}])

    assert answer == "API response from test model"
    assert adapter.get_runtime_status()["runtime"] == "api"


def test_api_provider_preserves_native_tool_calls(provider_server):
    adapter = OpenAICompatibleAdapter(_config(provider_server), api_key_override="test-secret")
    assert adapter.start_runtime() is True
    assert adapter.load_model("free-model:latest") is True

    response = json.loads(adapter.chat(
        [{"role": "user", "content": "open notepad"}],
        tools=[{
            "type": "function",
            "function": {
                "name": "open_app",
                "description": "Open an application",
                "parameters": {"type": "object", "properties": {"app_name": {"type": "string"}}},
            },
        }],
    ))
    assert response["has_tool_calls"] is True
    assert response["tool_calls"][0]["function"]["name"] == "open_app"
    assert json.loads(response["tool_calls"][0]["function"]["arguments"]) == {"app_name": "notepad"}


def test_api_provider_rejects_insecure_remote_http():
    config = _config("http://api.example.com/v1")
    adapter = OpenAICompatibleAdapter(config, api_key_override="key")
    assert adapter.start_runtime() is False
    assert "HTTPS" in adapter.last_error


def test_api_provider_requires_exact_model_id(provider_server):
    adapter = OpenAICompatibleAdapter(
        _config(provider_server, model="not-a-real-model"),
        api_key_override="test-secret",
    )
    assert adapter.start_runtime() is False
    assert "not-a-real-model" in adapter.last_error


def test_provider_factory_selects_api_without_local_fallback(provider_server):
    config = _config(provider_server)
    config.ai.provider_mode = "api"
    previous_key = _ProviderHandler.expected_key
    try:
        # Exercise the no-auth variant of an OpenAI-compatible free endpoint.
        _ProviderHandler.expected_key = ""
        adapter = create_ai_adapter(config)
        assert isinstance(adapter, OpenAICompatibleAdapter)
        assert adapter.start_runtime() is True
    finally:
        _ProviderHandler.expected_key = previous_key


def test_provider_factory_keeps_offline_default(monkeypatch):
    from alice.ai.lmstudio_adapter import LMStudioAdapter
    from alice.core.config import Config

    config = Config()
    assert config.ai.provider_mode == "offline"
    assert isinstance(create_ai_adapter(config), LMStudioAdapter)


def test_dpapi_secret_store_encrypts_and_decrypts_on_windows(monkeypatch):
    from alice.ai import secret_store

    class FakeWin32Crypt:
        @staticmethod
        def CryptProtectData(data, *_args):
            return ("ALICE API credential", b"encrypted:" + data)

        @staticmethod
        def CryptUnprotectData(data, *_args):
            return ("ALICE API credential", data.removeprefix(b"encrypted:"))

    monkeypatch.setattr(secret_store, "_is_windows", lambda: True)
    monkeypatch.setitem(sys.modules, "win32crypt", FakeWin32Crypt)
    protected = secret_store.protect_secret("do-not-store-in-plain-text")

    assert protected.startswith("dpapi:v1:")
    assert "do-not-store-in-plain-text" not in protected
    assert secret_store.unprotect_secret(protected) == "do-not-store-in-plain-text"


def test_default_api_endpoint_is_freellmapi_local_gateway():
    from alice.core.config import Config

    config = Config()
    assert config.ai.api_base_url == "http://localhost:3001/v1"
    assert config.ai.api_model == "auto"


def test_legacy_openrouter_config_migrates_to_freellmapi(tmp_path):
    import json
    from alice.core.config import Config

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "ai": {
            "provider_mode": "api",
            "api_base_url": "https://openrouter.ai/api/v1",
            "api_model": "openrouter/free",
            "api_key_protected": "encrypted-existing-key"
        }
    }), encoding="utf-8")

    migrated = Config.load(config_path)
    assert migrated.ai.api_base_url == "http://localhost:3001/v1"
    assert migrated.ai.api_model == "auto"
    # Keep the encrypted value so the user can replace it from Settings if needed.
    assert migrated.ai.api_key_protected == "encrypted-existing-key"
