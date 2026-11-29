"""OpenAI-compatible remote LLM adapter for opt-in API mode.

Only model inference is remote. Desktop tools remain registered and execute
locally through ALICE's permission-aware dispatcher.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from typing import Any, AsyncGenerator, Dict, Iterator, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .adapter import AIProvider
from .secret_store import unprotect_secret

logger = logging.getLogger(__name__)


class OpenAICompatibleError(RuntimeError):
    """Raised when an OpenAI-compatible provider cannot serve a request."""


class OpenAICompatibleAdapter(AIProvider):
    """Client for providers exposing /models and /chat/completions."""

    def __init__(self, config: Any, api_key_override: Optional[str] = None):
        self.config = config
        ai = getattr(config, "ai", config)
        self.base_url = str(getattr(ai, "api_base_url", "") or "").strip().rstrip("/")
        self.model_name = str(getattr(ai, "api_model", "") or "").strip()
        self.request_timeout = int(getattr(ai, "api_timeout", 45) or 45)
        self.temperature = float(getattr(ai, "temperature", 0.7))
        self.max_tokens = int(getattr(ai, "max_tokens", 1024) or 1024)
        self.tools_enabled = bool(getattr(ai, "api_supports_tools", True))
        self.credential_error: Optional[str] = None
        try:
            self.api_key = (
                str(api_key_override) if api_key_override is not None
                else unprotect_secret(getattr(ai, "api_key_protected", "") or "")
            )
        except Exception as exc:
            # Keep the dashboard launchable; surface the error when API mode is tested.
            self.api_key = ""
            self.credential_error = str(exc)
        self.runtime_running = False
        self.model_loaded = False
        self.current_model: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_activity = time.time()
        self._model_cache: List[Dict[str, Any]] = []
        # Defer connection validation until the provider is tested/started so a
        # missing or mistyped URL does not crash the dashboard at construction.

    def _validate_base_url(self) -> None:
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ValueError("API Base URL must be a valid https:// URL.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("API Base URL must not contain credentials, a query, or a fragment.")
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("API keys may only be sent over HTTPS, except to localhost.")

    def _headers(self, *, stream: bool = False) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            "User-Agent": "ALICE-Windows-Agent/1.0",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request(self, method: str, path: str, payload: Optional[dict] = None,
                 timeout: Optional[int] = None) -> Any:
        self._validate_base_url()
        if not self.base_url:
            raise OpenAICompatibleError("API Base URL is empty.")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = Request(
            f"{self.base_url}{path}", data=body, headers=self._headers(), method=method.upper()
        )
        try:
            with urlopen(request, timeout=timeout or self.request_timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
            if not raw:
                return {}
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise OpenAICompatibleError("Provider returned invalid JSON.") from exc
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:900]
            self.last_error = f"Provider HTTP {exc.code}: {detail or exc.reason}"
            raise OpenAICompatibleError(self.last_error) from exc
        except (URLError, TimeoutError, OSError) as exc:
            self.last_error = f"Cannot reach API provider at {self.base_url}: {exc}"
            raise OpenAICompatibleError(self.last_error) from exc

    def start_runtime(self) -> bool:
        """Verify credentials and model catalogue without generating tokens."""
        try:
            if self.credential_error:
                raise OpenAICompatibleError(self.credential_error)
            if not self.model_name:
                raise OpenAICompatibleError("Enter an API model ID in ALICE Settings.")
            self._validate_base_url()
            models = self.list_models()
            self._resolve_model(self.model_name, models=models)
            self.runtime_running = True
            self.last_error = None
            return True
        except Exception as exc:
            self.runtime_running = False
            self.last_error = str(exc)
            logger.warning("API provider connection check failed: %s", exc)
            return False

    def stop_runtime(self, *, stop_server: bool = False) -> bool:
        """Disconnect ALICE; the provider's remote service is not shut down."""
        self.model_loaded = False
        self.current_model = None
        self.runtime_running = False
        self.last_error = None
        return True

    def list_models(self) -> List[Dict[str, Any]]:
        data = self._request("GET", "/models")
        raw_models = data.get("data", data.get("models", [])) if isinstance(data, dict) else []
        if not isinstance(raw_models, list):
            raise OpenAICompatibleError("Provider /models response did not contain a model list.")
        normalized: List[Dict[str, Any]] = []
        for item in raw_models:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or item.get("name") or "").strip()
            if not model_id:
                continue
            is_loaded = bool(self.model_loaded and model_id == self.current_model)
            normalized.append({
                "id": model_id,
                "name": str(item.get("name") or model_id),
                "loaded": is_loaded,
                "loaded_instances": [{"id": model_id}] if is_loaded else [],
                "supports_tool_calling": self.tools_enabled,
                "raw": item,
            })
        self._model_cache = normalized
        self.last_activity = time.time()
        return normalized

    def _resolve_model(self, requested: str, models: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        available = models if models is not None else self.list_models()
        target = str(requested or "").strip().casefold()
        exact = next((item for item in available if item["id"].casefold() == target), None)
        if exact:
            return exact
        # OpenRouter documents openrouter/free as a virtual router alias; it
        # need not appear as an ordinary catalogue model ID.
        hostname = (urlparse(self.base_url).hostname or "").lower()
        if target == "openrouter/free" and hostname.endswith("openrouter.ai"):
            return {
                "id": requested,
                "name": "OpenRouter Free Models Router",
                "loaded": False,
                "loaded_instances": [],
                "supports_tool_calling": self.tools_enabled,
                "raw": {"virtual_alias": True},
            }
        if not available:
            raise OpenAICompatibleError("The provider returned no available models from /models.")
        choices = ", ".join(item["id"] for item in available[:12])
        raise OpenAICompatibleError(
            f"Model '{requested}' was not returned by the provider. Available model IDs: {choices}"
        )

    def load_model(self, model_name: str) -> bool:
        try:
            if not self.runtime_running and not self.start_runtime():
                return False
            requested = str(model_name or self.model_name).strip()
            item = self._resolve_model(requested)
            self.current_model = item["id"]
            self.model_loaded = True
            self.last_activity = time.time()
            self.last_error = None
            return True
        except Exception as exc:
            self.model_loaded = False
            self.current_model = None
            self.last_error = str(exc)
            logger.warning("Could not select API model: %s", exc)
            return False

    def unload_model(self) -> bool:
        self.model_loaded = False
        self.current_model = None
        self.last_activity = time.time()
        return True

    def _completion_payload(self, messages: List[Dict[str, Any]], **kwargs) -> dict:
        if not self.model_loaded or not self.current_model:
            raise OpenAICompatibleError("No API model is selected. Connect and select a model first.")
        payload: Dict[str, Any] = {
            "model": self.current_model,
            "messages": messages,
            "temperature": kwargs.pop("temperature", self.temperature),
            "max_tokens": kwargs.pop("max_tokens", self.max_tokens),
        }
        if not self.tools_enabled:
            kwargs.pop("tools", None)
            kwargs.pop("tool_choice", None)
        for key in ("tools", "tool_choice", "response_format", "stop", "top_p", "seed"):
            if key in kwargs and kwargs[key] is not None:
                payload[key] = kwargs.pop(key)
        payload.update(kwargs)
        return payload

    @staticmethod
    def _content_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") in ("text", "output_text"):
                    value = item.get("text")
                    if isinstance(value, str):
                        parts.append(value)
            return "\n".join(part for part in parts if part.strip())
        return ""

    def chat(self, messages: List[Dict[str, Any]], **kwargs) -> str:
        payload = self._completion_payload(messages, **kwargs)
        data = self._request("POST", "/chat/completions", payload)
        choices = data.get("choices") or []
        if not choices:
            raise OpenAICompatibleError("Provider returned no chat completion choices.")
        choice = choices[0] or {}
        message = choice.get("message") or {}
        tool_calls = message.get("tool_calls")
        content = self._content_text(message.get("content"))
        if isinstance(tool_calls, list) and tool_calls:
            normalized = []
            for index, call in enumerate(tool_calls):
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                name = function.get("name")
                if not name:
                    continue
                arguments = function.get("arguments", {})
                if isinstance(arguments, dict):
                    arguments = json.dumps(arguments, ensure_ascii=False)
                elif not isinstance(arguments, str):
                    arguments = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
                normalized.append({
                    "id": call.get("id") or f"api_tool_{index}",
                    "type": "function",
                    "function": {"name": str(name), "arguments": arguments},
                })
            if normalized:
                result = {"content": content or None, "tool_calls": normalized, "has_tool_calls": True}
                self.last_activity = time.time()
                self.last_error = None
                return json.dumps(result, ensure_ascii=False)
        if not content.strip():
            refusal = message.get("refusal")
            detail = str(refusal).strip() if refusal else "The provider returned an empty response."
            raise OpenAICompatibleError(detail)
        self.last_activity = time.time()
        self.last_error = None
        return content.strip()

    def _iter_stream(self, payload: dict) -> Iterator[str]:
        request_payload = dict(payload)
        request_payload["stream"] = True
        request = Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(request_payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(stream=True),
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.request_timeout) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        text = self._content_text(delta.get("content"))
                        if text:
                            yield text
            self.last_activity = time.time()
            self.last_error = None
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            self.last_error = f"API streaming request failed: {exc}"
            raise OpenAICompatibleError(self.last_error) from exc

    async def stream_chat(self, messages: List[Dict[str, Any]], **kwargs) -> AsyncGenerator[str, None]:
        payload = self._completion_payload(messages, **kwargs)
        iterator = iter(self._iter_stream(payload))
        sentinel = object()
        while True:
            def next_item():
                try:
                    return next(iterator)
                except StopIteration:
                    return sentinel
            item = await asyncio.to_thread(next_item)
            if item is sentinel:
                break
            yield item

    def supports_tool_calling(self) -> bool:
        return self.tools_enabled

    def get_runtime_status(self) -> Dict[str, Any]:
        return {
            "runtime": "api",
            "base_url": self.base_url,
            "runtime_running": self.runtime_running,
            "model_loaded": self.model_loaded,
            "current_model": self.current_model,
            "idle_time": max(0.0, time.time() - self.last_activity),
            "last_error": self.last_error,
        }

    def health_check(self) -> Dict[str, str]:
        try:
            models = self.list_models()
            self._resolve_model(self.model_name, models=models)
            return {
                "runtime": "ok",
                "api": "ok",
                "model": "selected" if self.model_loaded else "available",
                "available_models": str(len(models)),
            }
        except Exception as exc:
            self.last_error = str(exc)
            return {"runtime": "unavailable", "api": "unavailable", "model": "unknown", "error": str(exc)}

    def test_connection(self) -> List[Dict[str, Any]]:
        """Validate authentication and ensure the configured model is listed."""
        models = self.list_models()
        self._resolve_model(self.model_name, models=models)
        return models

    @classmethod
    def probe_connection(cls, base_url: str, model_name: str, api_key: str,
                         timeout: int = 30) -> List[Dict[str, Any]]:
        """Settings-dialog probe using unsaved values; does not send a prompt."""
        config = SimpleNamespace(ai=SimpleNamespace(
            api_base_url=base_url, api_model=model_name, api_timeout=timeout,
            api_key_protected="", temperature=0.2, max_tokens=32,
            api_supports_tools=True,
        ))
        client = cls(config, api_key_override=api_key)
        return client.test_connection()
