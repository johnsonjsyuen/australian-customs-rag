"""Exercise one authenticated, citation-bearing research turn through HTTP."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from customs_rag.repository import CorpusRepository
from customs_rag.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_QUESTION = (
    "Under section 71AAAI of the Customs Act 1901, when must a Collector "
    "communicate an authority to deal with goods?"
)


class WorkflowError(RuntimeError):
    """Raised when the live acceptance workflow violates a grounding invariant."""


def run_workflow(
    base_url: str,
    question: str,
    timeout: float,
) -> dict[str, object]:
    settings = Settings.from_root(PROJECT_ROOT)
    repository = CorpusRepository.load(
        settings.normalized_path,
        settings.alignment_path,
    )
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout) as client:
        health = client.get("/api/health")
        _require_status(health, 200, "health check")
        conversation = _json_object(
            client.post(
                "/api/conversations",
                json={"title": "Authenticated acceptance workflow"},
            ),
            201,
            "conversation creation",
        )
        conversation_id = _required_string(conversation, "id")
        turn = _json_object(
            client.post(
                f"/api/conversations/{conversation_id}/turns",
                json={"question": question},
            ),
            202,
            "turn creation",
        )
        turn_id = _required_string(turn, "id")
        returned_as_of = _required_string(turn, "as_of")
        events = list(_stream_sse(client, f"/api/turns/{turn_id}/events"))
        if not events or events[-1]["event"] != "complete":
            terminal = events[-1]["event"] if events else "no event"
            raise WorkflowError(f"turn did not complete successfully: {terminal}")

        warning_events = {
            str(event["data"].get("message"))
            for event in events
            if event["event"] == "warning" and isinstance(event["data"], dict)
        }
        messages_response = client.get(f"/api/conversations/{conversation_id}/messages")
        messages = _json_list(messages_response, 200, "message retrieval")
        assistants = [item for item in messages if item.get("role") == "assistant"]
        if not assistants:
            raise WorkflowError("completed turn has no assistant message")
        assistant = assistants[-1]
        structured = assistant.get("structured_payload")
        if not isinstance(structured, dict):
            raise WorkflowError("assistant message has no structured payload")
        answer_as_of = _required_string(structured, "research_date")
        if answer_as_of != returned_as_of:
            raise WorkflowError(
                "answer research date does not match turn date "
                f"{returned_as_of}: {answer_as_of}"
            )
        if structured.get("cannot_answer") is True:
            raise WorkflowError("Codex reported that the supplied sources could not answer")
        stored_warnings = structured.get("warnings")
        if not isinstance(stored_warnings, list) or not warning_events.issubset(
            {str(item) for item in stored_warnings}
        ):
            raise WorkflowError("stored answer omitted a retrieval warning")
        citations = assistant.get("citations")
        if not isinstance(citations, list) or not citations:
            raise WorkflowError("completed answer has no citations")

        validated: list[dict[str, object]] = []
        for raw_citation in citations:
            if not isinstance(raw_citation, dict):
                raise WorkflowError("assistant citation is not an object")
            chunk_id = _required_string(raw_citation, "chunk_id")
            source_id = _required_string(raw_citation, "source_id")
            record = repository.get_chunk(chunk_id)
            if record is None:
                raise WorkflowError(f"citation is absent from the corpus: {chunk_id}")
            page = raw_citation.get("pdf_page_start")
            if not isinstance(page, int) or page < 1:
                raise WorkflowError(f"citation has no mapped PDF page: {chunk_id}")
            pdf = client.get(
                f"/api/pdfs/{quote(source_id, safe='')}",
                headers={"Range": "bytes=0-3"},
            )
            _require_status(pdf, 206, f"PDF range for {source_id}")
            if pdf.content != b"%PDF":
                raise WorkflowError(f"source {source_id} did not return a PDF header")
            validated.append(
                {
                    "chunk_id": chunk_id,
                    "title": record.title,
                    "provision": record.provision,
                    "source_id": source_id,
                    "page": page,
                }
            )

    return {
        "conversation_id": conversation_id,
        "turn_id": turn_id,
        "as_of": returned_as_of,
        "answer": assistant.get("content", ""),
        "warnings": sorted(warning_events),
        "citations": validated,
    }


def _stream_sse(client: httpx.Client, path: str) -> Iterator[dict[str, Any]]:
    with client.stream("GET", path, headers={"Accept": "text/event-stream"}) as response:
        _require_status(response, 200, "turn event stream")
        current: dict[str, str] = {}
        for line in response.iter_lines():
            if not line:
                if current:
                    event_type = current.get("event", "message")
                    data_text = current.get("data", "{}")
                    try:
                        data = json.loads(data_text)
                    except json.JSONDecodeError as error:
                        raise WorkflowError(f"SSE {event_type} contained invalid JSON") from error
                    yield {
                        "id": current.get("id"),
                        "event": event_type,
                        "data": data,
                    }
                    current = {}
                continue
            if line.startswith(":") or ":" not in line:
                continue
            field, value = line.split(":", 1)
            current[field] = value.lstrip()


def _json_object(response: httpx.Response, expected: int, action: str) -> dict[str, Any]:
    _require_status(response, expected, action)
    payload = response.json()
    if not isinstance(payload, dict):
        raise WorkflowError(f"{action} returned a non-object response")
    return payload


def _json_list(response: httpx.Response, expected: int, action: str) -> list[dict[str, Any]]:
    _require_status(response, expected, action)
    payload = response.json()
    if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
        raise WorkflowError(f"{action} returned a non-object list")
    return payload


def _required_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise WorkflowError(f"response is missing {key}")
    return value


def _require_status(response: httpx.Response, expected: int, action: str) -> None:
    if response.status_code != expected:
        detail = response.text.strip()[:500]
        raise WorkflowError(
            f"{action} returned HTTP {response.status_code}, expected {expected}: {detail}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    parser.add_argument("--timeout", type=float, default=180.0)
    arguments = parser.parse_args()
    try:
        result = run_workflow(
            arguments.base_url,
            arguments.question,
            arguments.timeout,
        )
    except (WorkflowError, httpx.HTTPError, OSError) as error:
        print(f"workflow failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
