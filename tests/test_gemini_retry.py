from types import SimpleNamespace

import pytest

from app import config


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(f"error {code}")
        self.code = code


def _client(handler):
    return SimpleNamespace(models=SimpleNamespace(generate_content=handler))


def test_retries_then_succeeds(monkeypatch):
    calls = []

    def handler(model, contents, **kwargs):
        calls.append(model)
        if len(calls) < 3:
            raise FakeError(503)
        return SimpleNamespace(text="ok")

    monkeypatch.setattr(config, "get_genai_client", lambda: _client(handler))
    monkeypatch.setattr(config.time, "sleep", lambda *_: None)
    assert config.generate_content("hi").text == "ok"
    assert len(calls) == 3


def test_falls_back_to_backup_model(monkeypatch):
    calls = []

    def handler(model, contents, **kwargs):
        calls.append(model)
        if model == config.GEMINI_MODEL:
            raise FakeError(503)
        return SimpleNamespace(text="fallback")

    monkeypatch.setattr(config, "get_genai_client", lambda: _client(handler))
    monkeypatch.setattr(config.time, "sleep", lambda *_: None)
    assert config.generate_content("hi").text == "fallback"
    assert calls[-1] == config.GEMINI_FALLBACK_MODEL


def test_non_transient_error_raises_immediately(monkeypatch):
    calls = []

    def handler(model, contents, **kwargs):
        calls.append(model)
        raise FakeError(401)

    monkeypatch.setattr(config, "get_genai_client", lambda: _client(handler))
    monkeypatch.setattr(config.time, "sleep", lambda *_: None)
    with pytest.raises(FakeError):
        config.generate_content("hi")
    assert len(calls) == 1
