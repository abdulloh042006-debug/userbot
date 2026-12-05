"""Telegram Bot API bridge for official Telegram Business / Secretary Mode."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import aiohttp

from abdulloh_assistant.auto_reply import (
    AutoReplyState,
    DelayedAutoReplyManager,
    PendingAutoReply,
)

logger = logging.getLogger(__name__)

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
        ai_api_url: str,
    ) -> None:
        self._token = token
        self._owner_id = owner_telegram_id
        self._delay_seconds = delay_seconds
        self._state = auto_reply_state
        self._ai_api_url = ai_api_url.strip()
        self._history: dict[int, list[dict[str, str]]] = {}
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
        return bool(self._ai_api_url)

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
            # Long polling and a webhook cannot be used at the same time.
            await self._call("deleteWebhook", {"drop_pending_updates": False})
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
                    except Exception:
                        logger.exception("Could not process Telegram Business update")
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
                if connection.get("is_enabled", False):
                    self._connections[connection_id] = connection
                else:
                    self._connections.pop(connection_id, None)
                    self.reply_manager.cancel_connection(connection_id)
            return

        message = update.get("business_message") or update.get("edited_business_message")
        if isinstance(message, dict):
            await self._handle_business_message(message)
            return

        deleted = update.get("deleted_business_messages")
        if isinstance(deleted, dict):
            chat = deleted.get("chat") or {}
            chat_id = chat.get("id")
            message_ids = {int(value) for value in (deleted.get("message_ids") or [])}
            if isinstance(chat_id, int):
                # Only cancel if the deleted message is the latest one awaiting a reply.
                self.reply_manager.cancel_if_deleted(chat_id, message_ids)
            return

        control_message = update.get("message")
        if isinstance(control_message, dict):
            await self._handle_control_message(control_message)

    async def _get_connection(self, connection_id: str) -> dict[str, Any] | None:
        cached = self._connections.get(connection_id)
        if cached is not None:
            return cached
        result = await self._call(
            "getBusinessConnection",
            {"business_connection_id": connection_id},
        )
        if isinstance(result, dict):
            self._connections[connection_id] = result
            return result
        return None

    async def _handle_business_message(self, message: dict[str, Any]) -> None:
        if not self._state.is_enabled():
            return
        connection_id = str(message.get("business_connection_id", ""))
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = chat.get("id")
        sender_id = sender.get("id")
        if (
            not connection_id
            or chat.get("type") != "private"
            or not isinstance(chat_id, int)
            or not isinstance(sender_id, int)
        ):
            return

        text = str(message.get("text") or message.get("caption") or "").strip()
        if sender_id == self._owner_id:
            # A manual owner reply must cancel the pending AI response for this chat.
            self.reply_manager.cancel(chat_id)
            if text:
                self._append_history(chat_id, "assistant", text)
            return
        if sender.get("is_bot", False) or message.get("sender_business_bot"):
            return
        if not text or not self._ai_api_url:
            return

        connection = await self._get_connection(connection_id)
        if (
            connection is None
            or not connection.get("is_enabled", False)
            or not (connection.get("rights") or {}).get("can_reply", False)
        ):
            return

        message_date = int(message.get("date") or time.time())
        remaining = self._delay_seconds - (time.time() - message_date)
        # Do not send late replies for messages which were already old at startup.
        if remaining <= 0:
            return

        sender_name = " ".join(
            str(part).strip()
            for part in (sender.get("first_name"), sender.get("last_name"))
            if part
        )
        self._append_history(chat_id, "user", text)
        item = PendingAutoReply(
            connection_id=connection_id,
            chat_id=chat_id,
            message_id=int(message.get("message_id", 0)),
            sender_name=sender_name or "Telegram foydalanuvchisi",
            sender_username=str(sender["username"]) if sender.get("username") else None,
            text=text[:4000],
        )
        self.reply_manager.schedule(item, delay_seconds=remaining)

    async def _send_business_reply(self, item: PendingAutoReply) -> None:
        if not self._state.is_enabled():
            return
        connection = await self._get_connection(item.connection_id)
        if (
            connection is None
            or not connection.get("is_enabled", False)
            or not (connection.get("rights") or {}).get("can_reply", False)
        ):
            return
        await self._call(
            "sendMessage",
            {
                "business_connection_id": item.connection_id,
                "chat_id": item.chat_id,
                "text": await self._generate_reply(item.chat_id),
            },
        )
        logger.info(
            "Business auto-reply sent",
            extra={"chat_id": item.chat_id, "message_id": item.message_id},
        )

    async def _generate_reply(self, chat_id: int) -> str:
        """Use the owner's free text= endpoint with this chat's recent context."""
        if self._http is None or not self._ai_api_url:
            raise RuntimeError("AI API endpoint is not configured")

        history = self._history.get(chat_id, [])[-8:]
        lines = [
            "Sen Abdulloh uchun Telegram xabarlariga javob tayyorlaydigan yordamchisan.",
            "Suhbatdagi oxirgi xabarlar mazmunini hisobga ol.",
            "Suhbatdosh qaysi tilda yozsa, o‘sha tilda javob ber.",
            "Tabiiy, aniq va qisqa yoz; odatda 1-3 gap yetarli.",
            "O‘zingni Abdulloh deb tanishtirma, bilmagan narsangni to‘qima,",
            "bajarilmagan ishni bajardim deb aytma va asossiz va'da berma.",
            "Faqat yuboriladigan javob matnini qaytar.",
            "\nSUHBAT TARIXI:",
        ]
        for entry in history:
            role = "Abdulloh" if entry["role"] == "assistant" else "Suhbatdosh"
            content = " ".join(entry["content"].split())[:400]
            lines.append(f"{role}: {content}")
        prompt = "\n".join(lines)
        # The provided API accepts a GET ?text= parameter; keep the URL bounded.
        prompt = prompt[-5000:]
        try:
            async with self._http.get(
                self._ai_api_url,
                params={"text": prompt},
                headers={"Accept": "application/json, text/plain, */*"},
            ) as response:
                body = await response.text()
                if response.status != 200:
                    logger.error(
                        "User-provided AI API request failed",
                        extra={"status": response.status},
                    )
                    raise RuntimeError(f"AI API request failed ({response.status})")
        except (TimeoutError, aiohttp.ClientError) as exc:
            logger.warning("User-provided AI API connection failed: %s", type(exc).__name__)
            raise RuntimeError("AI API is temporarily unavailable") from None

        answer = self._extract_api_answer(body)
        if not answer:
            raise RuntimeError("AI API returned an empty or unrecognised response")
        answer = answer[:4000]
        self._append_history(chat_id, "assistant", answer)
        return answer

    @staticmethod
    def _extract_api_answer(body: str) -> str:
        """Accept plain text or common JSON response shapes from the free endpoint."""
        raw = body.strip()
        if not raw:
            return ""
        try:
            payload: Any = json.loads(raw)
        except json.JSONDecodeError:
            looks_like_html = raw.startswith("<") and (
                "<html" in raw[:500].lower() or "<!doctype" in raw[:500].lower()
            )
            if looks_like_html:
                return ""
            return raw

        def extract(value: Any) -> str:
            if isinstance(value, str):
                return value.strip()
            if isinstance(value, list):
                for item in value:
                    found = extract(item)
                    if found:
                        return found
            if isinstance(value, dict):
                choices = value.get("choices")
                if isinstance(choices, list) and choices:
                    first = choices[0]
                    if isinstance(first, dict):
                        message = first.get("message")
                        if isinstance(message, dict):
                            found = extract(message.get("content"))
                            if found:
                                return found
                        found = extract(first.get("text"))
                        if found:
                            return found
                response_keys = (
                    "answer", "response", "reply", "text", "output",
                    "content", "result", "data",
                )
                for key in response_keys:
                    if key in value:
                        found = extract(value[key])
                        if found:
                            return found
            return ""

        return extract(payload)

    def _append_history(self, chat_id: int, role: str, text: str) -> None:
        history = self._history.setdefault(chat_id, [])
        history.append({"role": role, "content": text[:4000]})
        if len(history) > 20:
            del history[:-20]

    async def _handle_control_message(self, message: dict[str, Any]) -> None:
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
                "/auto status — holatni tekshirish"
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
                status = "ON" if self._state.is_enabled() else "OFF"
                ai_status = (
                    "Bepul AI API manzili sozlangan"
                    if self.ai_configured
                    else "AI API manzili yo‘q"
                )
                reply = (
                    f"Avtomatik javob: {status}. {ai_status}. "
                    f"Kechikish: {self._delay_seconds // 60} daqiqa."
                )
            else:
                reply = "Buyruqlar: /auto on, /auto off, /auto status"
        else:
            return
        await self._call(
            "sendMessage",
            {"chat_id": chat["id"], "text": reply},
        )
