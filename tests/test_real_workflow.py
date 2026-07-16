from __future__ import annotations

import json
import sys
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from scripts import real_workflow
from scripts.real_workflow import WorkflowError, _stream_sse, run_workflow


def test_stream_sse_ignores_heartbeats_and_decodes_persisted_events() -> None:
    payload = (
        ": heartbeat\n\n"
        "id: 1\n"
        "event: warning\n"
        'data: {"message":"currency warning"}\n\n'
        "id: 2\n"
        "event: complete\n"
        'data: {"message_id":"message-1"}\n\n'
    )
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=payload,
        )
    )

    with httpx.Client(transport=transport, base_url="http://test") as client:
        events = list(_stream_sse(client, "/api/turns/turn-1/events"))

    assert events == [
        {
            "id": "1",
            "event": "warning",
            "data": {"message": "currency warning"},
        },
        {
            "id": "2",
            "event": "complete",
            "data": {"message_id": "message-1"},
        },
    ]


def test_run_workflow_posts_and_verifies_the_exact_research_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[dict[str, Any]] = []
    transport = _workflow_transport(requests, returned_as_of="2026-07-01")
    _patch_live_dependencies(monkeypatch, transport)

    result = run_workflow(
        "http://test",
        "What applied in 2024?",
        date(2026, 7, 1),
        5.0,
    )

    assert requests == [
        {"question": "What applied in 2024?", "as_of": "2026-07-01"}
    ]
    assert result["as_of"] == "2026-07-01"


def test_run_workflow_rejects_a_turn_that_does_not_echo_the_research_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _workflow_transport([], returned_as_of="2026-07-02")
    _patch_live_dependencies(monkeypatch, transport)

    with pytest.raises(WorkflowError, match=r"did not echo.*2026-07-01"):
        run_workflow(
            "http://test",
            "Question",
            date(2026, 7, 1),
            5.0,
        )


def test_cli_defaults_research_date_from_the_local_calendar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, date, float]] = []

    class FixedDate(date):
        @classmethod
        def today(cls) -> FixedDate:
            return cls(2026, 7, 17)

    def fake_run_workflow(
        base_url: str,
        question: str,
        as_of: date,
        timeout: float,
    ) -> dict[str, object]:
        calls.append((base_url, question, as_of, timeout))
        return {"status": "ok"}

    monkeypatch.setattr(real_workflow, "date", FixedDate)
    monkeypatch.setattr(real_workflow, "run_workflow", fake_run_workflow)
    monkeypatch.setattr(sys, "argv", ["real_workflow.py"])

    assert real_workflow.main() == 0
    assert calls[0][2] == date(2026, 7, 17)


@pytest.mark.parametrize("raw_date", ["not-a-date", "20260701"])
def test_cli_rejects_invalid_research_dates_cleanly(
    raw_date: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["real_workflow.py", "--as-of", raw_date],
    )

    with pytest.raises(SystemExit) as raised:
        real_workflow.main()

    captured = capsys.readouterr()
    assert raised.value.code == 2
    assert captured.out == ""
    assert "YYYY-MM-DD" in captured.err


def _workflow_transport(
    turn_requests: list[dict[str, Any]],
    *,
    returned_as_of: str,
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.method == "POST" and request.url.path == "/api/conversations":
            return httpx.Response(201, json={"id": "conversation-1"})
        if request.method == "POST" and request.url.path.endswith("/turns"):
            payload = json.loads(request.content)
            assert isinstance(payload, dict)
            turn_requests.append(payload)
            return httpx.Response(
                202,
                json={"id": "turn-1", "as_of": returned_as_of},
            )
        if request.method == "GET" and request.url.path == "/api/turns/turn-1/events":
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text='id: 1\nevent: complete\ndata: {"message_id":"message-1"}\n\n',
            )
        if request.method == "GET" and request.url.path.endswith("/messages"):
            return httpx.Response(
                200,
                json=[
                    {
                        "role": "assistant",
                        "content": "Answer",
                        "structured_payload": {
                            "cannot_answer": False,
                            "warnings": [],
                        },
                        "citations": [
                            {
                                "chunk_id": "chunk-1",
                                "source_id": "source-1",
                                "pdf_page_start": 2,
                            }
                        ],
                    }
                ],
            )
        if request.method == "GET" and request.url.path == "/api/pdfs/source-1":
            return httpx.Response(206, content=b"%PDF")
        raise AssertionError(f"unexpected request: {request.method} {request.url.path}")

    return httpx.MockTransport(handle)


def _patch_live_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    transport: httpx.MockTransport,
) -> None:
    real_client = httpx.Client

    def client_factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    record = SimpleNamespace(title="Customs Act 1901", provision="71AAAI")
    repository = SimpleNamespace(
        get_chunk=lambda chunk_id: record if chunk_id == "chunk-1" else None
    )
    monkeypatch.setattr(real_workflow.httpx, "Client", client_factory)
    monkeypatch.setattr(
        real_workflow.CorpusRepository,
        "load",
        classmethod(lambda _cls, *_args: repository),
    )
