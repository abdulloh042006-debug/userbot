from abdulloh_assistant.business_bot import TelegramBusinessBot


class FakeAutoReplyState:
    def is_enabled(self) -> bool:
        return True


def test_business_bot_reports_deepseek_configuration():
    configured = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        deepseek_api_key="deepseek-key",
        deepseek_model="deepseek-flash",
    )
    unconfigured = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        deepseek_api_key=None,
        deepseek_model="deepseek-flash",
    )

    assert configured.ai_configured is True
    assert unconfigured.ai_configured is False


def test_business_bot_keeps_separate_bounded_context_per_chat():
    bot = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        deepseek_api_key="deepseek-key",
        deepseek_model="deepseek-flash",
    )

    for index in range(25):
        bot._append_history(100, "user", f"message {index}")
    bot._append_history(200, "user", "private conversation")

    assert len(bot._history[100]) == 20
    assert bot._history[100][0]["content"] == "message 5"
    assert bot._history[100][-1]["content"] == "message 24"
    assert bot._history[200] == [{"role": "user", "content": "private conversation"}]
