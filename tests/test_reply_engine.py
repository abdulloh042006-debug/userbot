import json

import aiohttp
import pytest
from cryptography.fernet import Fernet

from abdulloh_assistant import reply_memory
from abdulloh_assistant.reply_memory import ReplyMemory
from abdulloh_assistant.reply_policy import Decision, parse_decision, requires_review
from abdulloh_assistant.reply_provider import OllamaProvider, ProviderUnavailable


def test_context_encrypted_scoped_bounded_persisted_and_expiring(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode()
    path = tmp_path / "private" / "state"
    mem = ReplyMemory(path, key)
    assert not mem.agree("x:1")
    mem.notice("x:1")
    assert mem.agree("x:1")
    for i in range(1, 16):
        mem.add("x:1", i, "contact", f"private Uzbek phrase {i}")
    mem.add("x:2", 1, "contact", "consent missing")
    second = ReplyMemory(path, key)
    assert second.allowed("x:1")
    assert len(second.history("x:1")) == 12
    assert second.history("x:1")[0]["text"] == "private Uzbek phrase 4"
    assert not second.history("x:2")
    assert b"private Uzbek phrase" not in path.read_bytes()
    now = reply_memory.time.time()
    monkeypatch.setattr(reply_memory.time, "time", lambda: now + 8 * 86400)
    second.prune()
    assert second.allowed("x:1") and not second.history("x:1")
    monkeypatch.setattr(reply_memory.time, "time", lambda: now + 31 * 86400)
    second.prune()
    assert not second.allowed("x:1")


def test_duplicate_cooldown_and_two_turn_loop_guard(tmp_path, monkeypatch):
    now = 10000.0
    monkeypatch.setattr(reply_memory.time, "time", lambda: now)
    mem = ReplyMemory(tmp_path / "state", Fernet.generate_key().decode())
    assert mem.reserve("x:1", 100, "salom")
    assert not mem.reserve("x:1", 101, "boshqa")
    now += 601
    assert not mem.reserve("x:1", 100, "boshqa")
    assert not mem.reserve("x:1", 102, "salom")
    assert mem.reserve("x:1", 103, "boshqa")
    now += 601
    assert not mem.reserve("x:1", 104, "qalaysiz")
    mem.mark_owner_reply("x:1")
    assert mem.reserve("x:1", 105, "qalaysiz")
    assert mem.reserve("x:2", 100, "salom")


@pytest.mark.parametrize("text", ["parolim", "SMS kod: 123456", "to‘lov", "Мой пароль",
                                  "https://example.org", "Телефон: +998 90 123 45 67"])
def test_local_sensitive_variants(text):
    assert requires_review(text)


@pytest.mark.parametrize("raw", [
    "salom", "null", '{"action":"reply","text":"<html>salom"}',
    '{"action":"reply","text":"Men Abdulloh"}', '{"action":"reply","text":"token 123456"}',
    '{"action":"skip","text":"extra"}', '{"action":"reply","text":"https://example.org"}',
])
def test_malformed_or_unsafe_output_never_sent(raw):
    assert parse_decision(raw) == Decision("review")


def test_valid_model_decisions():
    assert parse_decision('{"action":"reply","text":"Хўп, қайси рангни ёқтирасиз?"}') == Decision(
        "reply", "Хўп, қайси рангни ёқтирасиз?"
    )
    assert parse_decision('{"action":"skip","text":""}') == Decision("skip")


@pytest.mark.parametrize("origin,token", [
    ("http://example.com", ""), ("https://example.com", ""), ("http://192.168.1.1", "token"),
    ("https://name@secure.example", "token"), ("http://127.0.0.1:11434/path", ""),
    ("https://secure.example?secret=x", "token"),
])
def test_unsafe_or_legacy_provider_configuration_rejected(origin, token):
    with pytest.raises(ValueError, match="Ollama requires"):
        OllamaProvider(origin, "test-model", token)


async def test_ollama_wire_contract_and_failure(monkeypatch):
    provider = OllamaProvider("https://test.invalid", "test-model", "fictional-token")
    captured = {}
    status = 200

    class Response:
        async def __aenter__(self):
            self.status = status
            self.content = self
            return self

        async def __aexit__(self, *exc):
            pass

        async def iter_chunked(self, size):
            yield json.dumps({"done": True, "done_reason": "stop", "message": {
                "content": '{"action":"reply","text":"Salom! Nima haqida gaplashamiz?"}'
            }}).encode()

    def fake_post(self, url, **kwargs):
        captured.update(url=str(url), **kwargs)
        return Response()

    monkeypatch.setattr(aiohttp.ClientSession, "post", fake_post)
    async with aiohttp.ClientSession() as session:
        data = [{"role": "contact", "text": "Salom, kechagi mavzuda savolim bor."}]
        result = await provider.decide(session, data)
        assert result.action == "reply"
        assert captured["url"] == "https://test.invalid/api/chat"
        assert captured["headers"] == {"Authorization": "Bearer fictional-token"}
        assert not captured["allow_redirects"]
        assert captured["json"]["stream"] is False
        assert json.loads(captured["json"]["messages"][1]["content"]) == data
        status = 429
        with pytest.raises(ProviderUnavailable, match="429"):
            await provider.decide(session, data)
