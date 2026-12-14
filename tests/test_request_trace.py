import json
import logging

from abdulloh_assistant.configuration.logging_setup import JsonFormatter
from abdulloh_assistant.request_trace import RequestTraces


def test_trace_budget_reserves_owner_control_space(monkeypatch, caplog):
    now = 10.0
    monkeypatch.setattr("abdulloh_assistant.request_trace.time.monotonic", lambda: now)
    traces = RequestTraces()
    with caplog.at_level(logging.INFO, logger="abdulloh_assistant.request_trace"):
        refs = {traces.begin("business").ref for _ in range(120)}
        assert len(refs) == 120
        assert traces.begin("business") is None
        assert traces.begin("control") is not None
        now += 61
        assert traces.begin("business") is not None


def test_structured_output_has_timestamp_and_no_telegram_fields(caplog):
    with caplog.at_level(logging.INFO, logger="abdulloh_assistant.request_trace"):
        trace = RequestTraces().begin("control")
        assert trace is not None
        trace.mark("reply_sent")
    for record in caplog.records:
        data = json.loads(JsonFormatter().format(record))
        assert set(data) == {
            "ts", "level", "logger", "message", "request_ref", "request_route", "request_stage"
        }
        assert data["ts"].endswith("+00:00")
        assert data["request_ref"] == trace.ref
