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
        older = [{"role": "owner", "text": "Avval Registon suratlarini tanlagandik."}]
        await provider.decide(session, data, older_notes=older)
        assert json.loads(captured["json"]["messages"][1]["content"]) == {
            "recent_dialogue": data, "older_unverified_excerpts": older,
        }
        status = 429
        with pytest.raises(ProviderUnavailable, match="429"):
            await provider.decide(session, data)


def test_older_notes_are_short_encrypted_scoped_and_expire(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(reply_memory.time, "time", lambda: now)
    path = tmp_path / "notes.sqlite3"
    key = Fernet.generate_key().decode()
    mem = ReplyMemory(path, key)
    for scope in ("c:100", "c:101"):
        mem.notice(scope)
        assert mem.agree(scope)
    old = "Registon fotosuratlari kuzgi sayohat mavzusiga mos. Keyin boshqa gap yozildi."
    mem.add("c:100", 1, "owner", old)
    mem.add("c:100", 2, "contact", "Registon uchun shaxsiy parolim bahorgi sayohat.")
    mem.add("c:100", 3, "bot", "Registon uchun avtomatik eslatma tayyorladim.")
    mem.add("c:100", 4, "contact", "Registon tug‘ilgan kun ma’lumotlarini yashiring.")
    now += 2 * 86400
    for i in range(5, 17):
        mem.add("c:100", i, "contact", f"Yangi mavzu raqami: {i}")
    mem = ReplyMemory(path, key)
    assert len(mem.history("c:100")) == 12
    assert mem.relevant_notes("c:100", "Registon haqida nima degandik?") == [
        {"role": "owner", "text": old.split(". ")[0] + "."},
    ]
    assert mem.relevant_notes("c:100", "Samarqand mehmonxonalari qanday?") == []
    assert mem.relevant_notes("c:101", "Registon fotosuratlari?") == []
    assert b"Registon" not in path.read_bytes()
    now += 5 * 86400 + 1
    assert not mem.relevant_notes("c:100", "Registon fotosuratlari?")
    mem.prune()
    with mem._db() as db:
        assert db.execute("SELECT count(*) FROM notes").fetchone() == (0,)


def test_older_note_bound_deletion_optout_and_connection_revocation(tmp_path):
    mem = ReplyMemory(tmp_path / "notes.sqlite3", Fernet.generate_key().decode())
    for scope in ("prefix:100", "prefix:101", "prefix2:1"):
        mem.notice(scope)
        assert mem.agree(scope)
        for i in range(1, 39):
            label = chr(ord("a") + i % 26)
            mem.add(scope, i, "contact", f"Registon haqida izoh {label}: tarixiy me'morchilik.")
    for scope in ("prefix:100", "prefix:101", "prefix2:1"):
        assert len(mem.relevant_notes(scope, "Registon tarixiy me'morchilik?")) == 3
    with mem._db() as db:
        assert db.execute("SELECT count(*) FROM notes WHERE scope='prefix:100'").fetchone() == (24,)
    prior = mem.relevant_notes("prefix:100", "Registon tarixiy me'morchilik?")[0]
    mem.delete("prefix:100", {26})
    mem.add("prefix:100", 26, "contact", prior["text"])  # Simulate Telegram redelivery.
    assert prior not in mem.relevant_notes("prefix:100", "Registon tarixiy me'morchilik?")
    mem.erase("prefix:100")
    assert not mem.relevant_notes("prefix:100", "Registon tarixiy me'morchilik?")
    mem.erase_connection("prefix")
    assert not mem.relevant_notes("prefix:101", "Registon tarixiy me'morchilik?")
    assert mem.relevant_notes("prefix2:1", "Registon tarixiy me'morchilik?")
    with mem._db() as db:
        assert db.execute("SELECT DISTINCT scope FROM notes").fetchall() == [("prefix2:1",)]


def test_existing_consent_and_preconsent_messages_do_not_carry_forward(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(reply_memory.time, "time", lambda: now)
    key = Fernet.generate_key().decode()
    path = tmp_path / "notes.sqlite3"
    mem = ReplyMemory(path, key)
    mem.notice("c:100")
    assert mem.agree("c:100")
    mem.add("c:100", 4, "contact", "Bu eski rozilik bilan saqlangan.")
    with mem._db() as db:
        db.execute("PRAGMA user_version=0")
    new = ReplyMemory(path, key)
    assert not new.allowed("c:100")
    assert not new.history("c:100")
    assert not new.agree("c:100")
    new.notice("c:100")
    assert new.agree("c:100")
    new.add("c:100", 5, "contact", "Queued before consent", sent_at=now-1)
    assert not new.history("c:100")
    new.add("c:100", 6, "contact", "After new consent", sent_at=now)
    assert ReplyMemory(path, key).history("c:100") == [
        {"role": "contact", "text": "After new consent"},
    ]


def test_renewing_after_expiry_does_not_recover_unpruned_notes(tmp_path, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(reply_memory.time, "time", lambda: now)
    mem = ReplyMemory(tmp_path / "notes.sqlite3", Fernet.generate_key().decode())
    mem.notice("c:100")
    assert mem.agree("c:100")
    now += 29 * 86400
    for i in range(1, 15):
        mem.add("c:100", i, "contact", "Registon qadimiy me'morchilikka boy.")
    assert mem.relevant_notes("c:100", "Registon qadimiy me'morchilik?")
    now += 2 * 86400
    mem.notice("c:100")
    assert mem.agree("c:100")
    assert not mem.relevant_notes("c:100", "Registon qadimiy me'morchilik?")
    assert not mem.history("c:100")


async def test_synthetic_probe_uses_only_fixed_payload_and_rejects_malformed_reply(monkeypatch):
    provider = OllamaProvider("https://test.invalid", "test-model", "synthetic-token")
    request = {}
    output = '{"action":"skip","text":""}'

    class Response:
        status = 200

        async def __aenter__(self):
            self.content = self
            return self

        async def __aexit__(self, *exc):
            pass

        async def iter_chunked(self, size):
            yield json.dumps({
                "done": True, "done_reason": "stop", "message": {"content": output},
            }).encode()

    def fake_post(self, url, **kwargs):
        request.update(kwargs)
        return Response()

    monkeypatch.setattr(aiohttp.ClientSession, "post", fake_post)
    async with aiohttp.ClientSession() as session:
        assert await provider.check(session)
        assert request["json"]["messages"] == [
            {
                "role": "system",
                "content": "Synthetic health check: return action skip and empty text.",
            },
            {"role": "user", "content": "SELF_TEST_SYNTHETIC"},
        ]
        assert not request["allow_redirects"]
        output = '{"action":"reply","text":"Unexpected"}'
        assert not await provider.check(session)
        output = "not json"
        assert not await provider.check(session)
