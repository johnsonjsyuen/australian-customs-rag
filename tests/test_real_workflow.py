from __future__ import annotations

import httpx

from scripts.real_workflow import _stream_sse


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
