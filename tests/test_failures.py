import json

import httpx
import pytest

from app.config import load_config
from app.llm import LLM, ModelError, ModelLimit
from app.telemetry import RequestTrace


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, chunks, fail=False):
        self.chunks, self.fail = chunks, fail

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.fail:
            raise httpx.ReadError("Injected interrupted stream")


def event(text):
    return ("data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n").encode()


def configure_model(monkeypatch, handler):
    model = LLM()
    async def token():
        return "fake-test-token-never-sent-outside-mock"
    monkeypatch.setattr(model, "authorization", token)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler)))
    return model


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_bounded_provider_retry(monkeypatch, status):
    calls = []
    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(status, headers={"Retry-After": "0"})
        return httpx.Response(200, stream=BytesStream([event("Ответ"), b"data: [DONE]\n\n"]))
    model = configure_model(monkeypatch, handler)
    config = load_config()
    tr = RequestTrace("test", config)
    text = await model.complete([{"role": "user", "content": "test"}], config, tr)
    assert text == "Ответ"
    assert len(calls) == 2
    assert tr.data["llm"][0]["http_status"] == status
    assert tr.data["llm"][1]["state"] == "completed"


async def test_timeout_limit(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("Injected timeout")
    model = configure_model(monkeypatch, handler)
    config = {**load_config(), "retry_attempts": 0}
    tr = RequestTrace("test", config)
    with pytest.raises(ModelError):
        await model.complete([{"role": "user", "content": "test"}], config, tr)
    assert len(calls) == 1


async def test_partial_stream_is_not_restarted(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=BytesStream([event("Начало")], fail=True))
    model = configure_model(monkeypatch, handler)
    config = load_config()
    parts = []
    with pytest.raises(ModelError):
        async for part in model.stream([{"role": "user", "content": "test"}], config, RequestTrace("test", config), "answer"):
            parts.append(part)
    assert parts == ["Начало"]
    assert len(calls) == 1


async def test_input_budget_before_model_call(monkeypatch):
    def handler(request):
        pytest.fail("A model request must not be sent")
    model = configure_model(monkeypatch, handler)
    config = {**load_config(), "max_input_chars": 10}
    with pytest.raises(ModelLimit):
        await model.complete([{"role": "user", "content": "too long"}], config, RequestTrace("test", config))


def test_ttft_excludes_status_events():
    tr = RequestTrace("test", load_config())
    tr.event("search_started")
    assert tr.data["first_text_seconds"] is None
    tr.first_text()
    assert tr.data["first_text_seconds"] is not None
