"""Groq 429 自動重試與錯誤遮罩回歸測試。

重點：聊天室绝不能出現 'Error code: 429' 或 SDK 的原始 JSON。
"""
from types import SimpleNamespace

import pytest

from marketing_system.ai import generator
from marketing_system.ai.groq_retry import BUSY_MESSAGE, call_with_retry, is_rate_limit


class RateLimitError(Exception):
    status_code = 429


def _response(text="嗨，有什麼可以幫你？"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


def test_is_rate_limit_detects_status_and_message():
    assert is_rate_limit(RateLimitError("Error code: 429"))
    assert is_rate_limit(RuntimeError("429 Too Many Requests"))
    assert not is_rate_limit(ValueError("bad prompt"))


def test_call_with_retry_success_no_sleep():
    sleeps = []
    result = call_with_retry(lambda: _response("OK"), sleep=sleeps.append)
    assert result == "OK"
    assert sleeps == []


def test_call_with_retry_backs_off_on_429_then_succeeds():
    calls = {"n": 0}
    sleeps = []

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RateLimitError("Error code: 429 - {'error': {'message': 'Rate limit'}}")
        return _response("成功了")

    assert call_with_retry(flaky, sleep=sleeps.append) == "成功了"
    assert calls["n"] == 3
    assert sleeps == [1.0, 2.0]


def test_call_with_retry_respects_retry_after_header():
    sleeps = []

    def limited():
        err = RateLimitError("429")
        err.response = SimpleNamespace(status_code=429, headers={"retry-after": "3"})
        raise err

    assert call_with_retry(limited, max_retries=2, sleep=sleeps.append) is None
    assert sleeps == [3.0]


def test_call_with_retry_exhausted_returns_none_not_raw_error():
    sleeps = []

    def always_limited():
        raise RateLimitError("Error code: 429 - {'error': {'message': 'Upgrade to Developer plan'}}")

    assert call_with_retry(always_limited, sleep=sleeps.append) is None
    assert sleeps == [1.0, 2.0]


def test_call_with_retry_non_429_does_not_retry():
    sleeps = []

    def broken():
        raise RuntimeError("model unavailable")

    assert call_with_retry(broken, sleep=sleeps.append) is None
    assert sleeps == []


def test_generator_masks_429_and_returns_friendly_message(monkeypatch):
    gen = generator.AIContentGenerator(max_retries=2)
    monkeypatch.setattr(gen, "client", SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_always_429))
    ))
    monkeypatch.setattr(generator, "call_with_retry",
                        lambda fn, **kw: call_with_retry(fn, max_retries=2, sleep=lambda _: None))
    result = gen.generate("", {"prompt": "你好"})
    assert result == BUSY_MESSAGE
    for secret in ("Error code: 429", "Upgrade to Developer", "{'error'", "gsk_"):
        assert secret not in result


def test_generator_uses_default_1024_tokens(monkeypatch):
    assert generator._groq_kwargs()["max_tokens"] == 1024
    monkeypatch.setattr(generator.cfg, "GROQ_MAX_TOKENS", "16")
    assert generator._groq_kwargs()["max_tokens"] == 128  # 下限
    monkeypatch.setattr(generator.cfg, "GROQ_MAX_TOKENS", "99999")
    assert generator._groq_kwargs()["max_tokens"] == 2048  # 上限


def test_catalog_exposes_groq_tuning_keys():
    from marketing_system.services.credential_catalog import credential_status

    keys = {it["key"] for g in credential_status()["groups"] for it in g["items"]}
    assert {"GROQ_MODEL", "GROQ_MAX_TOKENS"} <= keys


def _always_429(**kwargs):
    raise RateLimitError("Error code: 429 - {'error': {'message': 'Upgrade to Developer plan'}}")
