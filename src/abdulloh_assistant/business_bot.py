"""Telegram Bot API bridge for official Telegram Business / Secretary Mode."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

import aiohttp

from abdulloh_assistant.auto_reply import (
    AutoReplyState,
    DelayedAutoReplyManager,
    PendingAutoReply,
)
from abdulloh_assistant.reply_memory import ReplyMemory
from abdulloh_assistant.reply_policy import (
    DISCLOSURE,
    NOTICE,
    no_reply_needed,
    normalized,
    requires_review,
)
from abdulloh_assistant.reply_provider import OllamaProvider, ProviderUnavailable
from abdulloh_assistant.request_trace import RequestTrace, RequestTraces, mark

logger = logging.getLogger(__name__)

_HEALTH_TTL = 900
_HEALTH_COOLDOWN = 60

_ALLOWED_UPDATES = [
    "message",
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
]


class TelegramBotAPIError(RuntimeError):
    def __init__(self, method: str, error_code: int) -> None:
        super().__init__(f"Telegram Bot API method {method} failed ({error_code})")
        self.method = method
        self.error_code = error_code


class TelegramBusinessBot:
    """Long-poll Business updates and reply through the owner's connected account."""

    def __init__(
        self,
        token: str,
        owner_telegram_id: int,
        delay_seconds: int,
        auto_reply_state: AutoReplyState,
        *,
        memory: ReplyMemory,
        provider: OllamaProvider | None = None,
    ) -> None:
        self._token = token
        self._owner_id = owner_telegram_id
        self._delay_seconds = delay_seconds
        self._state = auto_reply_state
        self._provider = provider
        self._memory = memory
        self._attempts: deque[float] = deque(maxlen=20)
        self._notices: deque[float] = deque(maxlen=10)
        self._reviewed: dict[str, float] = {}
        self._last_prune = 0.0
        self._traces = RequestTraces()
        self._last_health_attempt: float | None = None
        self._health_verified: float | None = None
        self._http: aiohttp.ClientSession | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._closed = False
        self._connections: dict[str, dict[str, Any]] = {}
        self.reply_manager = DelayedAutoReplyManager(
            delay_seconds,
            self._send_business_reply,
            self._state.is_enabled,
        )

    @property
    def ai_configured(self) -> bool:
        return self._provider is not None

    async def start(self) -> None:
        timeout = aiohttp.ClientTimeout(total=35, connect=10)
        self._http = aiohttp.ClientSession(timeout=timeout)
        try:
            me = await self._call("getMe")
            if not isinstance(me, dict) or not me.get("id"):
                raise RuntimeError("Telegram Bot API returned an invalid bot identity")
            logger.info(
                "Telegram Business bot authenticated",
                extra={"bot_username": me.get("username", "unknown")},
            )
            webhook = await self._call("getWebhookInfo")
            if not isinstance(webhook, dict) or webhook.get("url"):
                raise RuntimeError("An active or unrecognized Telegram webhook prevents polling")
            self._poll_task = asyncio.create_task(
                self._poll_updates(), name="telegram-business-poll"
            )
        except Exception:
            await self._http.close()
            self._http = None
            raise

    async def close(self) -> None:
        self._closed = True
        self.reply_manager.close()
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        if self._http is not None:
            await self._http.close()
            self._http = None

    async def _call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        if self._http is None:
            raise RuntimeError("Telegram Business bot is not started")
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        async with self._http.post(url, json=params or {}) as response:
            payload = await response.json(content_type=None)
        if response.status != 200 or not isinstance(payload, dict) or not payload.get("ok"):
            if isinstance(payload, dict):
                code = int(payload.get("error_code", response.status))
            else:
                code = response.status
            raise TelegramBotAPIError(method, code)
        return payload.get("result")

    async def _poll_updates(self) -> None:
        offset: int | None = None
        while not self._closed:
            try:
                if time.monotonic() - self._last_prune >= 3600 or not self._last_prune:
                    self._memory.prune()
                    self._last_prune = time.monotonic()
                params: dict[str, Any] = {
                    "timeout": 25,
                    "allowed_updates": _ALLOWED_UPDATES,
                }
                if offset is not None:
                    params["offset"] = offset
                updates = await self._call("getUpdates", params)
                if not isinstance(updates, list):
                    await asyncio.sleep(2)
                    continue
                for update in updates:
                    if not isinstance(update, dict):
                        continue
                    offset = int(update.get("update_id", 0)) + 1
                    try:
                        await self._handle_update(update)
                    except TelegramBotAPIError as exc:
                        logger.warning(
                            "Telegram Business update was not processed",
                            extra={"method": exc.method, "error_code": exc.error_code},
                        )
                    except Exception as exc:
                        logger.warning("Telegram update failed: %s", type(exc).__name__)
            except asyncio.CancelledError:
                raise
            except TelegramBotAPIError as exc:
                logger.warning(
                    "Telegram Business polling failed",
                    extra={"method": exc.method, "error_code": exc.error_code},
                )
                await asyncio.sleep(3)
            except (TimeoutError, aiohttp.ClientError):
                logger.warning("Telegram Business network connection interrupted")
                await asyncio.sleep(3)

    async def _handle_update(self, update: dict[str, Any]) -> None:
        connection = update.get("business_connection")
        if isinstance(connection, dict):
            connection_id = str(connection.get("id", ""))
            if connection_id:
                if self._can_reply(connection):
                    self._connections[connection_id] = connection
                else:
                    self._connections.pop(connection_id, None)
                    self.reply_manager.cancel_connection(connection_id)
                    self._memory.erase_connection(connection_id)
            return

        message = update.get("business_message") or update.get("edited_business_message")
        if isinstance(message, dict):
            edited = "edited_business_message" in update
            sender = message.get("from") or {}
            chat = message.get("chat") or {}
            trace = (
                self._traces.begin("business")
                if not edited and isinstance(message.get("text"), str)
                and chat.get("type") == "private" and sender.get("id") != self._owner_id
                and not sender.get("is_bot") and not message.get("sender_business_bot")
                else None
            )
            try:
                await self._handle_business_message(message, edited=edited, trace=trace)
            except Exception:
                mark(trace, "handler_failed")
                raise
            return

        deleted = update.get("deleted_business_messages")
        if isinstance(deleted, dict):
            chat = deleted.get("chat") or {}
            chat_id = chat.get("id")
            message_ids = {int(value) for value in (deleted.get("message_ids") or [])}
            if isinstance(chat_id, int):
                # Only cancel if the deleted message is the latest one awaiting a reply.
                # Cancel on any deletion: an earlier deleted turn may be in-flight.
                self.reply_manager.cancel(chat_id)
                scope = self._scope(str(deleted.get("business_connection_id", "")), chat_id)
                self._memory.delete(scope, message_ids)
            return

        control_message = update.get("message")
        if isinstance(control_message, dict):
            sender = control_message.get("from") or {}
            chat = control_message.get("chat") or {}
            text = control_message.get("text")
            tokens = text.strip().split(maxsplit=1) if isinstance(text, str) else []
            trace = (
                self._traces.begin("control")
                if sender.get("id") == self._owner_id and chat.get("type") == "private"
                and tokens and tokens[0].split("@", maxsplit=1)[0].lower() == "/auto"
                else None
            )
            try:
                await self._handle_control_message(control_message, trace=trace)
            except Exception:
                mark(trace, "handler_failed")
                raise

    async def _get_connection(self, connection_id: str) -> dict[str, Any] | None:
        cached = self._connections.get(connection_id)
        if cached is not None:
            return cached
        result = await self._call(
            "getBusinessConnection",
            {"business_connection_id": connection_id},
        )
        if isinstance(result, dict) and result.get("id") == connection_id:
            self._connections[connection_id] = result
            return result
        return None

    @staticmethod
    def _scope(connection_id: str, chat_id: int) -> str:
        return f"{connection_id}:{chat_id}"

    def _can_reply(self, connection: dict[str, Any] | None) -> bool:
        return bool(
            connection and connection.get("is_enabled") is True
            and (connection.get("user") or {}).get("id") == self._owner_id
            and (connection.get("rights") or {}).get("can_reply") is True
        )

    async def _handle_business_message(
        self, message: dict[str, Any], *, edited: bool = False, trace: RequestTrace | None = None
    ) -> None:
        connection_id = str(message.get("business_connection_id", ""))
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id, sender_id = chat.get("id"), sender.get("id")
        ident, date = message.get("message_id"), message.get("date")
        if (
            not connection_id or chat.get("type") != "private" or not isinstance(chat_id, int)
            or not isinstance(sender_id, int) or not isinstance(ident, int) or ident <= 0
            or not isinstance(date, int) or date > time.time() + 30
            or sender.get("is_bot") or message.get("sender_business_bot")
            or message.get("via_bot") or message.get("via_business_bot")
        ):
            mark(trace, "ignored_invalid_update")
            return
        scope = self._scope(connection_id, chat_id)
        text = str(message.get("text") or "").strip()
        if sender_id == self._owner_id:
            self.reply_manager.cancel(chat_id)
            if edited:
                self._memory.delete(scope, {ident})
            else:
                self._memory.mark_owner_reply(scope)
            if (
                not edited and 0 <= time.time() - date < self._delay_seconds
                and text and not message.get("forward_origin")
                and not requires_review(text) and not text.startswith(("/", "🤖"))
                and self._provider is not None and self._state.is_enabled()
                and self._memory.allowed(scope)
                and self._can_reply(await self._get_connection(connection_id))
            ):
                self._memory.add(scope, ident, "owner", text, sent_at=date)
            return
        if sender_id != chat_id:
            mark(trace, "ignored_sender")
            return
        command = normalized(text)
        remaining = self._delay_seconds - (time.time() - date)
        if not edited and command == "/ai stop":
            self.reply_manager.cancel(chat_id)
            changed = self._memory.erase(scope)
            mark(trace, "consent_revoked" if changed else "nothing_to_revoke")
            # Removal never depends on a provider, Telegram connection, or successful ack.
            if (
                changed and remaining > 0
                and self._provider is not None and self._state.is_enabled()
            ):
                try:
                    if self._can_reply(await self._get_connection(connection_id)):
                        await self._ack_consent(connection_id, chat_id, ident, enabled=False)
                except (TelegramBotAPIError, TimeoutError, aiohttp.ClientError):
                    logger.warning("Consent confirmation unavailable")
            return
        if edited:
            self.reply_manager.cancel(chat_id)
            self._memory.delete(scope, {ident})
            return
        if remaining <= 0:
            mark(trace, "stale")
            return
        if not self._state.is_enabled():
            mark(trace, "disabled")
            return
        if self._provider is None:
            mark(trace, "ai_not_configured")
            return
        if not self._can_reply(await self._get_connection(connection_id)):
            mark(trace, "missing_reply_right")
            return
        if command == "/ai info":
            now = time.monotonic()
            if (len(self._notices) == self._notices.maxlen and now - self._notices[0] < 3600
                    or self._memory.noticed(scope) or self._memory.allowed(scope)):
                return
            self._notices.append(now)
            await self._send_text(connection_id, chat_id, NOTICE, ident)
            self._memory.notice(scope)
            mark(trace, "consent_notice_sent")
            return
        if command == "/ai agree":
            if self._memory.agree(scope):
                mark(trace, "consent_recorded")
                await self._ack_consent(connection_id, chat_id, ident, enabled=True)
            return
        if not self._memory.allowed(scope):
            mark(trace, "consent_missing")
            return
        self.reply_manager.cancel(chat_id)
        if not text or text.startswith(("/", "🤖")):
            mark(trace, "ignored_non_conversation")
            return
        item = PendingAutoReply(connection_id, chat_id, ident, "", None, text[:600], trace)
        if message.get("forward_origin") or requires_review(text):
            await self._request_review(item)
            return
        self._memory.add(scope, ident, "contact", text, sent_at=date)
        if no_reply_needed(text):
            mark(trace, "reply_not_needed")
            return
        if self._memory.recently_replied(scope, ident):
            mark(trace, "duplicate_or_rate_limited")
            return
        self.reply_manager.schedule(item, delay_seconds=remaining)

    async def _ack_consent(
        self, connection_id: str, chat_id: int, ident: int, *, enabled: bool,
    ) -> None:
        text = (
            "Rozilik saqlandi. Bekor qilish uchun /ai stop yozing."
            if enabled else "Rozilik bekor qilindi. Bu chatning bot xotirasi o‘chirildi."
        )
        try:
            await self._send_text(connection_id, chat_id, f"{DISCLOSURE}\n{text}", ident)
        except (TelegramBotAPIError, TimeoutError, aiohttp.ClientError):
            logger.warning("Consent confirmation unavailable")

    def _readiness_status(self) -> str:
        switch = "yoqilgan" if self._state.is_enabled() else "o‘chirilgan"
        configured = "sozlangan" if self.ai_configured else "sozlanmagan"
        verified = (
            self.ai_configured and self._health_verified is not None
            and time.monotonic() - self._health_verified < _HEALTH_TTL
        )
        check = "sintetik sinovdan o‘tgan" if verified else "tasdiqlanmagan"
        delivery = (
            "Haqiqiy chatda ishlashi tekshirilmagan."
            if self.ai_configured else "AI javob yuborilmaydi."
        )
        return (f"Avtomatik javob: {switch}. Xususiy AI: {configured}. "
                f"AI ulanishi: {check}. {delivery}")

    async def _run_synthetic_check(self) -> str:
        if self._provider is None or self._http is None:
            return "Xususiy AI sozlanmagan yoki xizmat ulanmagan; sinov bajarilmadi."
        now = time.monotonic()
        if (
            self._last_health_attempt is not None
            and now - self._last_health_attempt < _HEALTH_COOLDOWN
        ):
            return "Sinovlar orasida kamida bir daqiqa kuting."
        self._last_health_attempt = now
        self._health_verified = None
        try:
            passed = await self._provider.check(self._http)
        except ProviderUnavailable:
            passed = False
        if not passed:
            return "Sintetik sinov o‘tmadi. AI ulanishi tasdiqlanmadi."
        self._health_verified = time.monotonic()
        return "Sintetik sinov o‘tdi. Hech qanday Telegram suhbati AI serveriga yuborilmadi."

    async def _request_review(self, item: PendingAutoReply) -> None:
        scope = self._scope(item.connection_id, item.chat_id)
        mark(item.trace, "owner_review_required")
        now = time.monotonic()
        self._reviewed = {k: t for k, t in self._reviewed.items() if now - t < 3600}
        if scope in self._reviewed or len(self._reviewed) >= 10:
            return
        self._reviewed[scope] = now
        try:
            await self._call("sendMessage", {
                "chat_id": self._owner_id,
                "text": (
                    f"AI javob yubormadi. Chat ID: {item.chat_id}, "
                    f"xabar: {item.message_id}. Xabarni Telegramda ko‘rib, "
                    "shu suhbatda o‘zingiz javob berishingizni so‘rayman."
                ),
                "reply_markup": {"inline_keyboard": [[{
                    "text": "Suhbatdoshni ochish", "url": f"tg://user?id={item.chat_id}",
                }]]},
            })
        except (TelegramBotAPIError, TimeoutError, aiohttp.ClientError):
            logger.warning("Owner review notice could not be delivered; reply not sent")

    async def _send_text(self, connection_id: str, chat_id: int, text: str, ident: int) -> Any:
        return await self._call("sendMessage", {
            "business_connection_id": connection_id, "chat_id": chat_id, "text": text,
            "reply_parameters": {"message_id": ident, "allow_sending_without_reply": False},
            "link_preview_options": {"is_disabled": True},
        })

    async def _send_business_reply(self, item: PendingAutoReply) -> None:
        scope = self._scope(item.connection_id, item.chat_id)
        if (
            self._http is None or self._provider is None or not self._state.is_enabled()
            or not self._memory.allowed(scope)
            or self._memory.recently_replied(scope, item.message_id)
            or not self._can_reply(await self._get_connection(item.connection_id))
        ):
            return
        history = self._memory.history(scope)
        if not history or history[-1] != {"role": "contact", "text": item.text}:
            mark(item.trace, "no_current_context")
            return
        now = time.monotonic()
        if len(self._attempts) == self._attempts.maxlen and now - self._attempts[0] < 3600:
            mark(item.trace, "ai_rate_limit")
            return
        self._attempts.append(now)
        mark(item.trace, "ai_requested")
        try:
            notes = self._memory.relevant_notes(scope, item.text)
            if notes:
                decision = await self._provider.decide(self._http, history, older_notes=notes)
            else:
                decision = await self._provider.decide(self._http, history)
        except ProviderUnavailable:
            mark(item.trace, "ai_failed")
            logger.warning("AI unavailable; automatic reply skipped")
            return
        if (
            not self._state.is_enabled() or not self._memory.allowed(scope)
            or not self._can_reply(await self._get_connection(item.connection_id))
        ):
            return
        if decision.action == "review":
            await self._request_review(item)
            return
        if decision.action != "reply":
            mark(item.trace, "model_skipped")
            return
        if not self._memory.reserve(scope, item.message_id, normalized(decision.text)):
            mark(item.trace, "duplicate_or_rate_limited")
            return
        result = await self._send_text(
            item.connection_id, item.chat_id, f"{DISCLOSURE}\n{decision.text}", item.message_id
        )
        if isinstance(result, dict) and isinstance(result.get("message_id"), int):
            mark(item.trace, "reply_sent")
            self._memory.add(scope, result["message_id"], "bot", decision.text)
            logger.info("Disclosed business auto-reply sent")
        else:
            mark(item.trace, "reply_unconfirmed")

    async def _handle_control_message(
        self, message: dict[str, Any], *, trace: RequestTrace | None = None,
    ) -> None:
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        if (
            sender.get("id") != self._owner_id
            or chat.get("type") != "private"
            or not isinstance(chat.get("id"), int)
        ):
            return
        text = str(message.get("text") or "").strip()
        if not text:
            return
        command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0].lower()
        if command in {"/start", "/help"}:
            status = "ON" if self._state.is_enabled() else "OFF"
            reply = (
                "Abdulloh Assistant boshqaruvi\n"
                f"Avtomatik javob: {status}\n"
                f"Kechikish: {self._delay_seconds // 60} daqiqa\n\n"
                "/auto on — yoqish\n"
                "/auto off — o‘chirish\n"
                "/auto status — holatni ko‘rish\n"
                "/auto check — sun’iy ma’lumot bilan AI ulanishini sinash"
            )
        elif command == "/auto":
            parts = text.split()
            action = parts[1].lower() if len(parts) > 1 else "status"
            if action == "on":
                await self._state.set_enabled(True)
                reply = "Avtomatik javob YOQILDI."
            elif action == "off":
                await self._state.set_enabled(False)
                self.reply_manager.clear()
                reply = "Avtomatik javob O‘CHIRILDI. Kutilayotgan javoblar bekor qilindi."
            elif action == "status":
                reply = f"{self._readiness_status()} Kechikish: {self._delay_seconds // 60} daqiqa."
            elif action == "check":
                date = message.get("date")
                if not isinstance(date, int) or not -30 <= time.time() - date < self._delay_seconds:
                    return
                reply = await self._run_synthetic_check()
            else:
                reply = "Buyruqlar: /auto on, /auto off, /auto status, /auto check"
        else:
            return
        result = await self._call(
            "sendMessage",
            {"chat_id": chat["id"], "text": reply},
        )
        mark(trace, "reply_sent" if isinstance(result, dict)
             and isinstance(result.get("message_id"), int) else "reply_unconfirmed")
