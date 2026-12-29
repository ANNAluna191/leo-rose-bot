from dataclasses import replace
from types import SimpleNamespace

from config import load_settings
from llm import LLMClient


def _client() -> LLMClient:
    settings = replace(
        load_settings(require_credentials=False),
        proxyapi_key="test-key",
        proxyapi_base_url="https://example.invalid/v1",
    )
    return LLMClient(settings)


def _completion(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def test_vision_json_is_parsed(monkeypatch):
    client = _client()
    payload = (
        '{"is_rose": true, "image_quality": "good", '
        '"top": [{"class": "rust", "confidence": 0.7, "evidence": "пустулы"}], '
        '"severity": "mild", "affected_area_percent": 10}'
    )
    monkeypatch.setattr(
        client.client.chat.completions,
        "create",
        lambda **kwargs: _completion(payload),
    )

    result = client.analyze_photo(b"fake-image")

    assert result["is_rose"] is True
    assert result["top"][0]["class"] == "rust"
    assert result["severity"] == "mild"


def test_text_reply_is_returned(monkeypatch):
    client = _client()
    monkeypatch.setattr(
        client.client.chat.completions,
        "create",
        lambda **kwargs: _completion("  Короткий ответ.  "),
    )

    assert client.generate_reply("system", "user") == "Короткий ответ."
