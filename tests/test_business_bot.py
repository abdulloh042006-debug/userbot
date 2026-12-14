import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from cryptography.fernet import Fernet

from abdulloh_assistant.business_bot import TelegramBusinessBot
from abdulloh_assistant.reply_memory import ReplyMemory
from abdulloh_assistant.reply_policy import DISCLOSURE, Decision
from abdulloh_assistant.reply_provider import OllamaProvider, ProviderUnavailable


class FakeAutoReplyState:
    enabled = True

    def is_enabled(self) -> bool:
        return self.enabled


def incoming(text: str, mid: int, chat: int = 100, **extras: Any) -> dict[str, Any]:
    return {
        "chat": {"type": "private", "id": chat}, "from": {"id": chat},
        "message_id": mid, "date": int(time.time()), "text": text,
        "business_connection_id": "c", **extras,
    }


@pytest.fixture
async def bridge(tmp_path: Path):
    mem = ReplyMemory(tmp_path / "memory.sqlite3", Fernet.generate_key().decode())
    provider = OllamaProvider("http://127.0.0.1:11434", "qwen3:4b")
    provider.decide = AsyncMock(return_value=Decision("reply", "Albatta, qanday yordam beray?"))
    state = FakeAutoReplyState()
    bot = TelegramBusinessBot("telegram-token", 99, 180, state, memory=mem, provider=provider)
    bot._connections["c"] = {"user": {"id": 99}, "is_enabled": True, "rights": {"can_reply": True}}
    bot._call = AsyncMock(return_value={"message_id": 50})
    bot.reply_manager._delay_seconds = 0.015
    original_schedule = bot.reply_manager.schedule
    bot.reply_manager.schedule = lambda item, **kw: original_schedule(item)
    async with aiohttp.ClientSession() as session:
        bot._http = session
        yield bot, mem, provider.decide, bot._call, state
        bot.reply_manager.close()
        await asyncio.sleep(0)


async def agree(bot: TelegramBusinessBot, chat: int = 100) -> None:
    await bot._handle_update({"business_message": incoming("/ai info", 1, chat)})
    await bot._handle_update({"business_message": incoming("/ai agree", 2, chat)})
    bot._call.reset_mock()


async def test_consent_then_contextual_delayed_reply(bridge):
    bot, mem, decide, send, _ = bridge
    await bot._handle_update({"business_message": incoming("Buni eslab qol", 1)})
    await bot._handle_update({"business_message": incoming("/ai agree", 2)})
    await asyncio.sleep(0.03)
    assert not mem.allowed("c:100")
    assert decide.await_count == send.await_count == 0
    await agree(bot)
    await bot._handle_update({"business_message": incoming("Menda ikkita variant bor", 3)})
    await bot._handle_update({"business_message": incoming("Yana qanaqa variantlar bor?", 4)})
    await asyncio.sleep(0.05)
    assert decide.await_args.args[1] == [
        {"role": "contact", "text": "Menda ikkita variant bor"},
        {"role": "contact", "text": "Yana qanaqa variantlar bor?"},
    ]
    assert send.await_count == 1
    method, body = send.await_args.args
    assert method == "sendMessage" and body["text"].startswith(DISCLOSURE)
    assert body["reply_parameters"]["message_id"] == 4
    assert mem.history("c:101") == []
    assert mem.history("c:100")[-1]["role"] == "bot"


async def test_sensitive_message_requests_owner_review_without_transcript(bridge):
    bot, mem, decide, send, _ = bridge
    await agree(bot)
    await bot._handle_update({"business_message": incoming("Karta raqami 111122223333", 3)})
    await asyncio.sleep(0.03)
    assert mem.history("c:100") == []
    assert decide.await_count == 0
    assert send.await_count == 1
    assert send.await_args.args[1]["chat_id"] == 99
    assert "111122223333" not in send.await_args.args[1]["text"]


async def test_owner_reply_cancels_inflight_generation(bridge):
    bot, _, decide, send, _ = bridge
    await agree(bot)
    entered, released = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        entered.set()
        await released.wait()
        return Decision("reply", "Ha, tushundim.")

    decide.side_effect = slow
    await bot._handle_update({"business_message": incoming("Qiziq ekan, yana bormi?", 3)})
    await asyncio.wait_for(entered.wait(), 1)
    await bot._handle_update({"business_message": incoming(
        "O‘zim javob beraman", 4, **{"from": {"id": 99}}
    )})
    released.set()
    await asyncio.sleep(0.03)
    assert send.await_count == 0


async def test_revocation_erases_and_cancels(bridge):
    bot, mem, decide, send, _ = bridge
    await agree(bot)
    await bot._handle_update({"business_message": incoming("Qalaysiz?", 3)})
    await bot._handle_update({"business_message": incoming("/ai stop", 4)})
    await asyncio.sleep(0.03)
    assert not mem.allowed("c:100") and not mem.history("c:100")
    assert decide.await_count == 0
    assert send.await_count == 1 and "Rozilik bekor qilindi." in send.await_args.args[1]["text"]


async def test_no_reply_for_low_signal_or_bot_and_no_fallback_on_failure(bridge):
    bot, _, decide, send, _ = bridge
    await agree(bot)
    for mid, phrase in enumerate(["👍", "Rahmat!", "xo‘p"], 3):
        await bot._handle_update({"business_message": incoming(phrase, mid)})
    await bot._handle_update({"business_message": incoming(
        "Qalaysiz?", 6, sender_business_bot={"id": 222}
    )})
    await asyncio.sleep(0.03)
    assert send.await_count == decide.await_count == 0
    decide.side_effect = ProviderUnavailable()
    await bot._handle_update({"business_message": incoming("Savolim bor?", 7)})
    await asyncio.sleep(0.05)
    assert decide.await_count == 1 and send.await_count == 0


async def test_model_can_choose_skip_or_review(bridge):
    bot, _, decide, send, _ = bridge
    await agree(bot)
    decide.return_value = Decision("skip")
    await bot._handle_update({"business_message": incoming("Suhbat tugadi.", 3)})
    await asyncio.sleep(0.03)
    assert decide.await_count == 1 and send.await_count == 0
    decide.return_value = Decision("review")
    await bot._handle_update({"business_message": incoming("Buni qabul qilasizmi?", 4)})
    await asyncio.sleep(0.03)
    assert send.await_args.args[1]["chat_id"] == 99


async def test_deletion_cancels_even_if_previous_context_is_deleted(bridge):
    bot, mem, decide, send, _ = bridge
    await agree(bot)
    first = incoming("Shu yerdan boshlaymizmi?", 3)
    await bot._handle_update({"business_message": first})
    await bot._handle_update({"business_message": incoming("Boshqa fikr bormi?", 4)})
    await bot._handle_update({"deleted_business_messages": {
        "business_connection_id": "c", "chat": first["chat"], "message_ids": [3]
    }})
    await asyncio.sleep(0.03)
    assert mem.history("c:100") == [{"role": "contact", "text": "Boshqa fikr bormi?"}]
    assert decide.await_count == send.await_count == 0


async def test_no_provider_never_automatically_sends(bridge):
    bot, _, decide, send, _ = bridge
    bot._provider = None
    await bot._handle_update({"business_message": incoming("/ai info", 1)})
    await bot._handle_update({"business_message": incoming("Salom", 2)})
    await asyncio.sleep(0.03)
    assert send.await_count == decide.await_count == 0


async def test_stale_nonprivate_and_wrong_owner_connections_do_not_process(bridge):
    bot, _, decide, send, _ = bridge
    await agree(bot)
    old = incoming("Qalaysiz?", 3)
    old["date"] -= 300
    group = incoming("Qalaysiz?", 4)
    group["chat"]["type"] = "group"
    await bot._handle_update({"business_message": old})
    await bot._handle_update({"business_message": group})
    bot._connections["c"]["user"]["id"] = 98
    await bot._handle_update({"business_message": incoming("Qalaysiz?", 5)})
    await asyncio.sleep(0.03)
    assert send.await_count == decide.await_count == 0


async def test_live_update_passes_only_relevant_older_notes_and_deletes_them(bridge):
    bot, mem, decide, send, _ = bridge
    await agree(bot)
    mem.add("c:100", 3, "owner", "Registon me'morchiligi dizaynga ilhom bo‘lgan.")
    mem.add("c:100", 4, "contact", "Buxoro adabiyoti mavzusi alohida turadi.")
    for i in range(5, 17):
        mem.add("c:100", i, "contact", "Rahmat.")
    await bot._handle_update({"business_message": incoming("Registon dizayni qanday edi?", 30)})
    await asyncio.sleep(0.05)
    assert decide.await_args.kwargs["older_notes"] == [
        {"role": "owner", "text": "Registon me'morchiligi dizaynga ilhom bo‘lgan."},
    ]
    assert len(decide.await_args.args[1]) == 12
    assert send.await_count == 1
    await bot._handle_update({"deleted_business_messages": {
        "business_connection_id": "c", "chat": {"id": 100}, "message_ids": [3],
    }})
    assert not mem.relevant_notes("c:100", "Registon dizayni?")
    await bot._handle_update({"business_connection": {
        "id": "c", "is_enabled": True, "user": {"id": 99}, "rights": {"can_reply": False},
    }})
    assert not mem.relevant_notes("c:100", "Buxoro adabiyoti?")
    assert not mem.allowed("c:100")


def owner_control(text: str, **extras: Any) -> dict[str, Any]:
    return {
        "from": {"id": 99}, "chat": {"id": 99, "type": "private"},
        "text": text, "date": int(time.time()), **extras,
    }


async def test_owner_readiness_distinguishes_switch_configuration_and_verification(bridge):
    bot, _, decide, send, state = bridge
    assert bot._provider is not None
    bot._provider.check = AsyncMock(return_value=True)
    check = bot._provider.check
    state.enabled = False
    await bot._handle_update({"message": owner_control("/auto status")})
    text = send.await_args.args[1]["text"]
    assert "o‘chirilgan" in text and "sozlangan" in text and "tasdiqlanmagan" in text
    await bot._handle_update({"message": owner_control("/auto check", date=int(time.time()) - 999)})
    await bot._handle_update({"message": owner_control("/auto check", **{"from": {"id": 1}})})
    assert check.await_count == 0
    await bot._handle_update({"message": owner_control("/auto check")})
    assert check.await_count == 1 and decide.await_count == 0
    assert "Hech qanday Telegram suhbati" in send.await_args.args[1]["text"]
    await bot._handle_update({"message": owner_control("/auto status")})
    assert "sintetik sinovdan o‘tgan" in send.await_args.args[1]["text"]
    assert "Haqiqiy chatda ishlashi tekshirilmagan" in send.await_args.args[1]["text"]
    await bot._handle_update({"message": owner_control("/auto check")})
    assert check.await_count == 1 and "bir daqiqa" in send.await_args.args[1]["text"]
    check.side_effect = ProviderUnavailable()
    assert bot._last_health_attempt is not None
    bot._last_health_attempt -= 61
    await bot._handle_update({"message": owner_control("/auto check")})
    assert check.await_count == 2 and "tasdiqlanmadi" in send.await_args.args[1]["text"]
    assert bot._health_verified is None
    bot._provider = None
    await bot._handle_update({"message": owner_control("/auto status")})
    assert "sozlanmagan" in send.await_args.args[1]["text"]
    assert "AI javob yuborilmaydi" in send.await_args.args[1]["text"]


async def test_expired_health_check_not_advertised_as_verified(bridge):
    bot, _, _, _, _ = bridge
    bot._health_verified = time.monotonic() - 901
    assert "tasdiqlanmagan" in bot._readiness_status()


async def test_consent_acknowledges_only_real_changes_once(bridge):
    bot, mem, decide, send, _ = bridge
    for mid, phrase in enumerate(
        ["/ai agree", "/ai info", "/ai agree", "/ai agree", "/ai stop", "/ai stop"], 1,
    ):
        await bot._handle_update({"business_message": incoming(phrase, mid)})
    assert not mem.allowed("c:100")
    assert decide.await_count == 0
    assert send.await_count == 3
    payloads = [call.args[1] for call in send.await_args_list]
    assert "Rozilik saqlandi." in payloads[1]["text"]
    assert "Rozilik bekor qilindi." in payloads[2]["text"]
    assert [payload["reply_parameters"]["message_id"] for payload in payloads] == [2, 3, 5]


async def test_revocation_erases_even_when_ack_fails_or_cannot_send(bridge):
    from abdulloh_assistant.business_bot import TelegramBotAPIError

    bot, mem, decide, send, state = bridge
    await agree(bot)
    mem.add("c:100", 3, "contact", "Remove this from local memory.")
    send.side_effect = TelegramBotAPIError("sendMessage", 403)
    await bot._handle_update({"business_message": incoming("/ai stop", 4)})
    assert not mem.allowed("c:100") and not mem.history("c:100")
    assert send.await_count == 1
    await bot._handle_update({"business_message": incoming("/ai stop", 5)})
    assert send.await_count == 1

    mem.notice("c:100")
    assert mem.agree("c:100")
    mem.add("c:100", 6, "contact", "Remove this from local memory.")
    state.enabled = False
    bot._provider = None
    await bot._handle_update({"business_message": incoming("/ai stop", 7)})
    assert not mem.allowed("c:100") and not mem.history("c:100")
    assert send.await_count == 1 and decide.await_count == 0


async def test_stale_revocation_erases_without_confirmation(bridge):
    bot, mem, _, send, _ = bridge
    await agree(bot)
    await bot._handle_update({"business_message": incoming(
        "/ai stop", 3, date=int(time.time()) - 999,
    )})
    assert not mem.allowed("c:100") and send.await_count == 0


def recorded_stages(caplog, route):
    records = [r for r in caplog.records if getattr(r, "request_route", None) == route]
    return [r.request_stage for r in records], {r.request_ref for r in records}


async def test_received_without_provider_and_owner_control_are_separate(bridge, caplog):
    bot, _, decide, send, _ = bridge
    bot._provider = None
    with caplog.at_level("INFO", logger="abdulloh_assistant.request_trace"):
        await bot._handle_update({"business_message": incoming("private-blue-phrase", 3)})
        await bot._handle_update({"message": incoming("/auto status", 4, chat=99)})
    business, first = recorded_stages(caplog, "business")
    controls, second = recorded_stages(caplog, "control")
    assert business == ["received", "ai_not_configured"]
    assert controls == ["received", "reply_sent"]
    assert len(first) == len(second) == 1 and first.isdisjoint(second)
    assert decide.await_count == 0 and send.await_count == 1
    assert "sozlanmagan" in send.await_args.args[1]["text"]
    assert "private-blue-phrase" not in repr([r.__dict__ for r in caplog.records])


async def test_traced_business_routes_include_consent_and_actual_send(bridge, caplog):
    bot, _, _, send, _ = bridge
    with caplog.at_level("INFO", logger="abdulloh_assistant.request_trace"):
        await bot._handle_update({"business_message": incoming("Salom, ranglar bormi?", 8, 200)})
    ignored, ignored_refs = recorded_stages(caplog, "business")
    assert ignored == ["received", "consent_missing"] and send.await_count == 0
    caplog.clear()
    await agree(bot)
    with caplog.at_level("INFO", logger="abdulloh_assistant.request_trace"):
        await bot._handle_update({"business_message": incoming("Sariq rang ham bormi?", 9)})
        await asyncio.sleep(0.07)
    trace, sent_refs = recorded_stages(caplog, "business")
    assert trace == ["received", "scheduled", "ai_requested", "reply_sent"]
    assert len(sent_refs) == 1 and sent_refs.isdisjoint(ignored_refs)
    assert send.await_count == 1


async def test_traced_provider_failure_does_not_log_input_or_reply(bridge, caplog):
    bot, _, decide, send, _ = bridge
    await agree(bot)
    decide.side_effect = ProviderUnavailable("private-provider-error-detail")
    with caplog.at_level("INFO", logger="abdulloh_assistant.request_trace"):
        await bot._handle_update({"business_message": incoming("dummy private phrase", 11)})
        await asyncio.sleep(0.06)
    trace, refs = recorded_stages(caplog, "business")
    assert trace == ["received", "scheduled", "ai_requested", "ai_failed"]
    assert len(refs) == 1 and send.await_count == 0
    log_records = repr([r.__dict__ for r in caplog.records])
    assert "dummy private phrase" not in log_records
    assert "private-provider-error-detail" not in log_records


async def test_control_failure_is_traced_without_claiming_delivery(bridge, caplog):
    bot, _, _, send, _ = bridge
    send.side_effect = TimeoutError("dummy-timeout-contains-token")
    with caplog.at_level("INFO", logger="abdulloh_assistant.request_trace"):
        with pytest.raises(TimeoutError):
            await bot._handle_update({"message": incoming("/auto status", 12, chat=99)})
    trace, refs = recorded_stages(caplog, "control")
    assert trace == ["received", "handler_failed"] and len(refs) == 1
    assert "dummy-timeout-contains-token" not in repr([r.__dict__ for r in caplog.records])
