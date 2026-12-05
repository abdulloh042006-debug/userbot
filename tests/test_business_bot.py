from abdulloh_assistant.business_bot import TelegramBusinessBot


class FakeAutoReplyState:
    def is_enabled(self) -> bool:
        return True


def test_business_bot_reports_free_api_configuration():
    configured = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="https://bymuslim.shop/API/deepseek-v4.1-flash-1017-fast.php",
    )
    unconfigured = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="",
    )

    assert configured.ai_configured is True
    assert unconfigured.ai_configured is False


def test_business_bot_keeps_separate_bounded_context_per_chat():
    bot = TelegramBusinessBot(
        "telegram-token",
        12345,
        180,
        FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="https://bymuslim.shop/API/deepseek-v4.1-flash-1017-fast.php",
    )

    for index in range(25):
        bot._append_history(100, "user", f"message {index}")
    bot._append_history(200, "user", "private conversation")

    assert len(bot._history[100]) == 20
    assert bot._history[100][0]["content"] == "message 5"
    assert bot._history[100][-1]["content"] == "message 24"
    assert bot._history[200] == [{"role": "user", "content": "private conversation"}]


def test_free_api_response_parser_accepts_plain_text():
    bot = TelegramBusinessBot(
        "telegram-token", 12345, 180, FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="https://bymuslim.shop/API/deepseek-v4.1-flash-1017-fast.php",
    )
    assert bot._extract_api_answer("  Salom, yaxshimisiz?  ") == "Salom, yaxshimisiz?"


def test_free_api_response_parser_accepts_common_json_shapes():
    bot = TelegramBusinessBot(
        "telegram-token", 12345, 180, FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="https://bymuslim.shop/API/deepseek-v4.1-flash-1017-fast.php",
    )
    assert bot._extract_api_answer('{"answer":"Salom!"}') == "Salom!"
    assert bot._extract_api_answer(
        '{"choices":[{"message":{"content":"Va alaykum assalom!"}}]}'
    ) == "Va alaykum assalom!"


def test_free_api_response_parser_rejects_html_error_page():
    bot = TelegramBusinessBot(
        "telegram-token", 12345, 180, FakeAutoReplyState(),  # type: ignore[arg-type]
        ai_api_url="https://bymuslim.shop/API/deepseek-v4.1-flash-1017-fast.php",
    )
    assert bot._extract_api_answer("<!doctype html><html>error</html>") == ""
