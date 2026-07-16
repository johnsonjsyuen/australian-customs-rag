from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from customs_rag.codex_runner import (
    CodexCancelledError,
    CodexProtocolError,
    CodexRunner,
    CodexRunnerError,
    CodexTimeoutError,
    RunnerEvent,
    build_codex_argv,
)
from customs_rag.models import PromptContext
from customs_rag.settings import Settings

CHUNK_ID = "C1901A00006:71aaai:v1:c1"
SECOND_CHUNK_ID = "C1901A00006:71aaaj:v1:c1"
SESSION_ID = "0190-thread"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = PROJECT_ROOT / "src/customs_rag/resources/answer.schema.json"


def answer_payload(**updates: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "answer_markdown": "Section 71AAAI permits the Collector to grant an authority.",
        "citations": [
            {
                "chunk_id": CHUNK_ID,
                "label": "Customs Act 1901 s 71AAAI",
                "quote": "The Collector may grant an authority to deal",
                "note": None,
            }
        ],
        "warnings": [],
        "cannot_answer": False,
    }
    answer.update(updates)
    return answer


def codex_events(
    *,
    answer: dict[str, Any] | str | None = None,
    include_thread: bool = True,
    include_delta: bool = True,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if include_thread:
        events.append({"type": "thread.started", "thread_id": SESSION_ID})
    events.append({"type": "turn.started"})
    if include_delta:
        events.append(
            {
                "type": "item.delta",
                "item_id": "item-1",
                "delta": "Grounded answer draft",
            }
        )
    if answer is not None:
        text = answer if isinstance(answer, str) else json.dumps(answer)
        events.append(
            {
                "type": "item.completed",
                "item": {
                    "id": "item-1",
                    "type": "agent_message",
                    "text": text,
                },
            }
        )
    events.append({"type": "turn.completed", "usage": {"output_tokens": 42}})
    return events


class FakeStream:
    def __init__(self, lines: list[str] | None = None, *, eof: bool = True) -> None:
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._closed = False
        for line in lines or []:
            self.feed(line)
        if eof:
            self.close()

    def feed(self, line: str) -> None:
        self._queue.put_nowait(line.encode("utf-8") + b"\n")

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put_nowait(None)

    async def readline(self) -> bytes:
        line = await self._queue.get()
        return b"" if line is None else line


class FakeProcess:
    def __init__(
        self,
        *,
        events: list[dict[str, Any]] | None = None,
        raw_stdout: list[str] | None = None,
        stderr: list[str] | None = None,
        returncode: int = 0,
        running: bool = False,
        terminate_exits: bool = True,
    ) -> None:
        stdout_lines = raw_stdout or [json.dumps(event) for event in events or []]
        self.stdout = FakeStream(stdout_lines, eof=not running)
        self.stderr = FakeStream(stderr or [], eof=not running)
        self.returncode: int | None = None if running else returncode
        self._planned_returncode = returncode
        self._exited = asyncio.Event()
        if not running:
            self._exited.set()
        self.terminate_exits = terminate_exits
        self.terminate_calls = 0
        self.kill_calls = 0

    async def wait(self) -> int:
        await self._exited.wait()
        if self.returncode is None:
            self.returncode = self._planned_returncode
        return self.returncode

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.terminate_exits:
            self.release(returncode=-15)

    def kill(self) -> None:
        self.kill_calls += 1
        self.release(returncode=-9)

    def release(
        self,
        *,
        events: list[dict[str, Any]] | None = None,
        returncode: int = 0,
    ) -> None:
        for event in events or []:
            self.stdout.feed(json.dumps(event))
        self.stdout.close()
        self.stderr.close()
        self._planned_returncode = returncode
        self.returncode = returncode
        self._exited.set()


class FakeProcessFactory:
    def __init__(self, *processes: FakeProcess) -> None:
        self._processes = list(processes)
        self.calls: list[tuple[list[str], Path]] = []
        self.cwd_snapshots: list[list[Path]] = []

    async def __call__(self, argv: list[str], cwd: Path) -> FakeProcess:
        self.calls.append((list(argv), cwd))
        self.cwd_snapshots.append(list(cwd.iterdir()))
        if not self._processes:
            raise AssertionError("no fake process queued")
        return self._processes.pop(0)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return replace(
        Settings.from_root(tmp_path),
        answer_schema_path=SCHEMA_PATH,
        codex_concurrency=2,
    )


@pytest.fixture
def prompt_context() -> PromptContext:
    return PromptContext(
        rendered_context=(
            f"[LEGISLATION {CHUNK_ID}]\n"
            "Customs Act 1901 — section 71AAAI\n"
            "The Collector may grant an authority to deal.\n"
            f"[/LEGISLATION {CHUNK_ID}]"
        ),
        research_date=date(2026, 7, 1),
        allowed_chunk_ids={CHUNK_ID},
        warnings=["This is legal information, not legal advice."],
    )


async def collect(events: AsyncIterator[RunnerEvent]) -> list[RunnerEvent]:
    return [event async for event in events]


def test_answer_schema_requires_the_complete_closed_contract() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "answer_markdown",
        "citations",
        "warnings",
        "cannot_answer",
    }
    citation = schema["properties"]["citations"]["items"]
    assert citation["additionalProperties"] is False
    assert set(citation["required"]) == {"chunk_id", "label", "quote", "note"}
    assert citation["properties"]["quote"]["maxLength"] == 500


def test_build_codex_argv_matches_installed_initial_and_resume_syntax() -> None:
    assert build_codex_argv(SCHEMA_PATH, "initial prompt", None) == [
        "codex",
        "exec",
        "--json",
        "--sandbox",
        "read-only",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--output-schema",
        str(SCHEMA_PATH),
        "initial prompt",
    ]
    assert build_codex_argv(SCHEMA_PATH, "follow-up", SESSION_ID) == [
        "codex",
        "exec",
        "resume",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--output-schema",
        str(SCHEMA_PATH),
        SESSION_ID,
        "follow-up",
    ]


@pytest.mark.asyncio
async def test_initial_turn_streams_events_and_returns_valid_structured_answer(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(
        events=codex_events(answer=answer_payload()),
        stderr=["diagnostic text that must not be parsed as JSONL"],
    )
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)

    events = await collect(runner.run("What is section 71AAAI?", prompt_context, None))

    argv, cwd = factory.calls[0]
    assert argv[:-1] == [
        "codex",
        "exec",
        "--json",
        "--sandbox",
        "read-only",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--output-schema",
        str(SCHEMA_PATH),
    ]
    prompt = argv[-1]
    assert "What is section 71AAAI?" in prompt
    assert prompt_context.rendered_context in prompt
    assert prompt_context.warnings[0] in prompt
    assert CHUNK_ID in prompt
    assert "only the supplied legislation" in prompt.casefold()
    assert "short, distinctive, verbatim" in prompt.casefold()
    assert "single authorised pdf page" in prompt.casefold()
    assert factory.cwd_snapshots == [[]]
    assert not cwd.exists()

    assert [event.type for event in events].count("delta") == 1
    delta = next(event for event in events if event.type == "delta")
    assert delta.payload["text"] == "Grounded answer draft"
    complete = next(event for event in events if event.type == "complete")
    assert complete.payload["session_id"] == SESSION_ID
    answer = complete.payload["answer"]
    assert isinstance(answer, dict)
    assert answer["citations"][0]["chunk_id"] == CHUNK_ID
    assert answer["warnings"] == prompt_context.warnings
    assert runner.active_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("required_warnings", "model_warnings"),
    [
        ([], ["None"]),
        (["Read the commenced amendment with the compilation."], ["Invented warning"]),
    ],
    ids=["empty", "required-only"],
)
async def test_backend_required_warnings_are_exact_and_model_cannot_invent_them(
    settings: Settings,
    prompt_context: PromptContext,
    required_warnings: list[str],
    model_warnings: list[str],
) -> None:
    context = prompt_context.model_copy(update={"warnings": required_warnings})
    process = FakeProcess(
        events=codex_events(
            answer=answer_payload(warnings=model_warnings),
            include_delta=False,
        )
    )
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)

    events = await collect(runner.run("What applies?", context, None))

    complete = next(event for event in events if event.type == "complete")
    answer = complete.payload["answer"]
    assert isinstance(answer, dict)
    assert answer["warnings"] == required_warnings
    prompt = factory.calls[0][0][-1]
    assert f"<required_warnings>\n{json.dumps(required_warnings)}\n" in prompt
    assert "Return exactly that warning array and do not add warnings" in prompt


@pytest.mark.asyncio
async def test_prompt_marks_the_exact_research_date_as_authoritative_outside_question(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(events=codex_events(answer=answer_payload(), include_delta=False))
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)

    await collect(runner.run("What applied on 2024-01-01?", prompt_context, None))

    prompt = factory.calls[0][0][-1]
    assert "<question>\nWhat applied on 2024-01-01?\n</question>" in prompt
    assert "<research_date>2026-07-01</research_date>" in prompt
    assert prompt.index("</question>") < prompt.index("<research_date>")
    assert "research date is authoritative" in prompt.casefold()


@pytest.mark.asyncio
async def test_follow_up_uses_exact_resume_argv(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(events=codex_events(answer=answer_payload(), include_delta=False))
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)

    await collect(runner.run("What about subsection 2?", prompt_context, SESSION_ID))

    argv, _ = factory.calls[0]
    assert argv[:-1] == [
        "codex",
        "exec",
        "resume",
        "--json",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--output-schema",
        str(SCHEMA_PATH),
        SESSION_ID,
    ]
    assert "What about subsection 2?" in argv[-1]
    assert "--sandbox" not in argv
    assert "--skip-git-repo-check" in argv


@pytest.mark.asyncio
async def test_complete_event_is_delivered_after_process_and_temp_cwd_cleanup(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(events=codex_events(answer=answer_payload()))
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)
    stream = runner.run("question", prompt_context, None)

    while True:
        event = await anext(stream)
        if event.type == "complete":
            break

    run_id = event.payload["run_id"]
    assert isinstance(run_id, str)
    assert runner.active_count == 0
    assert not factory.calls[0][1].exists()
    assert await runner.cancel(run_id) is False
    await stream.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_line",
    ["not-json", "[]", '{"thread_id":"missing-type"}'],
    ids=["malformed-json", "non-object", "missing-type"],
)
async def test_malformed_stdout_jsonl_is_rejected(
    settings: Settings, prompt_context: PromptContext, bad_line: str
) -> None:
    process = FakeProcess(raw_stdout=[bad_line])
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="Codex JSONL"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_nonzero_exit_reports_stderr_without_parsing_it(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(
        events=[{"type": "thread.started", "thread_id": SESSION_ID}],
        stderr=["authentication failed"],
        returncode=7,
    )
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexRunnerError, match=r"exit code 7.*authentication failed"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_missing_thread_started_is_rejected(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(events=codex_events(answer=answer_payload(), include_thread=False))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match=r"missing thread\.started"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_missing_final_agent_message_is_rejected(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(events=codex_events(answer=None))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="final agent_message"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_answer",
    [
        "not-json",
        {"answer_markdown": "missing required members"},
        answer_payload(unexpected="forbidden"),
        answer_payload(cannot_answer="no"),
        answer_payload(
            citations=[
                {
                    "chunk_id": CHUNK_ID,
                    "label": "Customs Act 1901 s 71AAAI",
                    "quote": "The Collector may grant an authority to deal",
                }
            ]
        ),
    ],
    ids=[
        "malformed-json",
        "missing-required",
        "extra-member",
        "wrong-type",
        "missing-nullable-note",
    ],
)
async def test_invalid_final_answer_schema_is_rejected(
    settings: Settings,
    prompt_context: PromptContext,
    invalid_answer: dict[str, Any] | str,
) -> None:
    process = FakeProcess(events=codex_events(answer=invalid_answer))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="structured answer"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_citation_outside_retrieval_allow_list_is_rejected(
    settings: Settings, prompt_context: PromptContext
) -> None:
    outside = answer_payload(
        citations=[
            {
                "chunk_id": "C1901A00006:wrong:v1:c1",
                "label": "unsupported",
                "quote": "unsupported",
                "note": None,
            }
        ]
    )
    process = FakeProcess(events=codex_events(answer=outside))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="outside supplied context"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_citation_quote_must_be_verbatim_in_its_cited_context_block(
    settings: Settings, prompt_context: PromptContext
) -> None:
    invented_quote = answer_payload()
    invented_quote["citations"][0]["quote"] = "The Minister approved this invented wording"
    process = FakeProcess(events=codex_events(answer=invented_quote))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="quote is absent from cited context"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_citation_quote_cannot_leak_from_a_later_legislation_block(
    settings: Settings,
) -> None:
    quote = "The Comptroller-General may revoke the authority"
    context = PromptContext(
        rendered_context=(
            f"[LEGISLATION {CHUNK_ID}]\n"
            "Customs Act 1901 — section 71AAAI\n"
            "The Collector may grant an authority to deal.\n"
            f"[LEGISLATION {SECOND_CHUNK_ID}]\n"
            "Customs Act 1901 — section 71AAAJ\n"
            f"{quote}.\n"
            f"[/LEGISLATION {SECOND_CHUNK_ID}]"
        ),
        research_date=date(2026, 7, 1),
        allowed_chunk_ids={CHUNK_ID, SECOND_CHUNK_ID},
        warnings=[],
    )
    cross_block = answer_payload()
    cross_block["citations"][0]["quote"] = quote
    process = FakeProcess(events=codex_events(answer=cross_block))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="quote is absent from cited context"):
        await collect(runner.run("question", context, None))


@pytest.mark.asyncio
async def test_citation_quote_must_not_normalize_to_empty(
    settings: Settings, prompt_context: PromptContext
) -> None:
    empty_after_normalization = answer_payload()
    empty_after_normalization["citations"][0]["quote"] = "\u00ad\u00ad"
    process = FakeProcess(events=codex_events(answer=empty_after_normalization))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="quote is absent from cited context"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_answerable_response_requires_at_least_one_citation(
    settings: Settings, prompt_context: PromptContext
) -> None:
    uncited = answer_payload(citations=[])
    process = FakeProcess(events=codex_events(answer=uncited))
    runner = CodexRunner(settings, process_factory=FakeProcessFactory(process))

    with pytest.raises(CodexProtocolError, match="answerable response has no citations"):
        await collect(runner.run("question", prompt_context, None))


@pytest.mark.asyncio
async def test_timeout_terminates_process_and_cleans_active_run(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(running=True)
    factory = FakeProcessFactory(process)
    runner = CodexRunner(
        settings,
        process_factory=factory,
        timeout_seconds=0.01,
        cancel_grace_seconds=0.01,
    )

    with pytest.raises(CodexTimeoutError, match="timed out"):
        await collect(runner.run("question", prompt_context, None))

    assert process.terminate_calls == 1
    assert process.kill_calls == 0
    assert runner.active_count == 0
    assert not factory.calls[0][1].exists()


@pytest.mark.asyncio
async def test_cancel_uses_term_then_kill_after_grace_period(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(running=True, terminate_exits=False)
    runner = CodexRunner(
        settings,
        process_factory=FakeProcessFactory(process),
        cancel_grace_seconds=0.01,
    )
    stream = runner.run("question", prompt_context, None)
    started = await anext(stream)
    run_id = started.payload["run_id"]
    assert isinstance(run_id, str)

    assert await runner.cancel(run_id) is True
    assert process.terminate_calls == 1
    assert process.kill_calls == 1
    with pytest.raises(CodexCancelledError, match="cancelled"):
        await anext(stream)
    await stream.aclose()

    assert runner.active_count == 0
    assert await runner.cancel("missing-run") is False


@pytest.mark.asyncio
async def test_semaphore_allows_only_two_live_codex_processes(
    settings: Settings, prompt_context: PromptContext
) -> None:
    processes = [FakeProcess(running=True) for _ in range(3)]
    factory = FakeProcessFactory(*processes)
    runner = CodexRunner(settings, process_factory=factory)
    streams = [runner.run(f"question {index}", prompt_context, None) for index in range(3)]
    starts = [asyncio.create_task(anext(stream)) for stream in streams]

    done, pending = await asyncio.wait(starts, timeout=0.05)
    assert len(done) == 2
    assert len(pending) == 1
    assert len(factory.calls) == 2
    assert runner.active_count == 2

    first_started = next(iter(done)).result()
    first_run_id = first_started.payload["run_id"]
    assert isinstance(first_run_id, str)
    assert await runner.cancel(first_run_id) is True
    first_index = next(
        index
        for index, task in enumerate(starts)
        if task in done and task.result() == first_started
    )
    await streams[first_index].aclose()

    newly_done, still_pending = await asyncio.wait(pending, timeout=0.05)
    assert len(newly_done) == 1
    assert not still_pending
    assert len(factory.calls) == 3

    for index, task in enumerate(starts):
        if index == first_index:
            continue
        event = task.result()
        run_id = event.payload["run_id"]
        assert isinstance(run_id, str)
        assert await runner.cancel(run_id) is True
        await streams[index].aclose()
    assert runner.active_count == 0


@pytest.mark.asyncio
async def test_closing_consumer_stream_terminates_process_and_removes_temp_cwd(
    settings: Settings, prompt_context: PromptContext
) -> None:
    process = FakeProcess(running=True)
    factory = FakeProcessFactory(process)
    runner = CodexRunner(settings, process_factory=factory)
    stream = runner.run("question", prompt_context, None)

    await anext(stream)
    cwd = factory.calls[0][1]
    assert cwd.exists()
    await stream.aclose()

    assert process.terminate_calls == 1
    assert runner.active_count == 0
    assert not cwd.exists()
