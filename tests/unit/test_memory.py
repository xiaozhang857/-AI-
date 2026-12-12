from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

import pytest

from kama_claude.cli.commands.chat import Terminal, chat
from kama_claude.core.config import KamaConfig
from kama_claude.core.llm.types import LlmResponse, ToolCallBlock
from kama_claude.core.memory.revisions import MemoryReview
from kama_claude.core.runtime import open_runtime
from kama_claude.core.session.store import SessionStore

KEY = "project.test.command"
ROOT = "Remember: always use uv run pytest."
CHILD = "Remember: this branch should always use pytest -q."
UPDATE = "Remember: always use python -m pytest."


class Model:
    def __init__(self) -> None:
        self.candidate: tuple[str, str] | None = None
        self.fail_after_candidate = False
        self.prompts: list[str] = []

    async def chat(self, messages, tool_schemas, bus, run_id, *, step=0, system=None):
        self.prompts.append(system or "")
        if step == 1 and self.candidate is not None:
            assert any(item["name"] == "note_save" for item in tool_schemas)
            content, evidence = self.candidate
            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[
                    ToolCallBlock(
                        id="memory",
                        name="note_save",
                        input={"key": KEY, "content": content, "evidence": evidence},
                    )
                ],
            )
        if self.fail_after_candidate:
            raise RuntimeError("model stopped")
        return LlmResponse(stop_reason="end_turn", text="done")


async def observe(event: object) -> None:
    pass


def config() -> KamaConfig:
    result = KamaConfig()
    result.trace.enabled = False
    return result


async def test_branch_overrides_only_on_confirmation_and_preserves_snapshot(tmp_path: Path) -> None:
    model = Model()
    decisions: list[MemoryReview] = []

    async def confirm(review: MemoryReview) -> Literal["persist"]:
        decisions.append(review)
        return "persist"

    async with open_runtime(
        config(),
        observe,
        provider=model,
        data_dir=tmp_path,
        confirm_memory=confirm,
    ) as (sessions, _):
        parent_id = (await sessions.create("chat")).id
        parent = sessions.enter(parent_id)
        model.candidate = ("uv run pytest", ROOT)
        await sessions.send_message(parent, ROOT)
        assert parent.effective_memory()[KEY].content == "uv run pytest"

        child_id = (await sessions.create("chat", parent_id=parent_id)).id
        sibling_id = (await sessions.create("chat", parent_id=parent_id)).id
        child = sessions.enter(child_id)
        sibling = sessions.enter(sibling_id)
        model.candidate = ("pytest -q", CHILD)
        await sessions.send_message(child, CHILD)
        assert decisions[-1].previous is not None
        assert decisions[-1].previous.content == "uv run pytest"
        revision = child.effective_memory()[KEY]
        assert revision.replaces_id == parent.effective_memory()[KEY].id
        assert revision.session_id == child_id and revision.evidence == CHILD
        assert "project.test.command: pytest -q" in model.prompts[-1]
        assert "project.test.command: uv run pytest" not in model.prompts[-1]

        model.candidate = ("python -m pytest", UPDATE)
        await sessions.send_message(parent, UPDATE)
        assert sibling.effective_memory()[KEY].content == "uv run pytest"
        assert sessions.enter(sibling_id).effective_memory()[KEY].content == "python -m pytest"
        assert sessions.enter(child_id).effective_memory()[KEY].content == "pytest -q"


@pytest.mark.parametrize(
    "case", ["bad_evidence", "temporary_evidence", "keep", "failure", "timeout"]
)
async def test_unconfirmed_or_failed_memory_stays_out_of_sqlite(tmp_path: Path, case: str) -> None:
    model = Model()
    model.fail_after_candidate = case == "failure"
    prompt = "这次先用 pytest" if case == "temporary_evidence" else ROOT
    evidence = "forged evidence" if case == "bad_evidence" else prompt
    model.candidate = ("pytest", evidence)
    calls = 0
    settings = config()
    settings.permission.timeout_s = 0.02

    async def confirm(review: MemoryReview) -> Literal["persist", "keep"]:
        nonlocal calls
        calls += 1
        if case == "timeout":
            await asyncio.sleep(1)
        return "keep" if case == "keep" else "persist"

    async with open_runtime(
        settings,
        observe,
        provider=model,
        data_dir=tmp_path,
        confirm_memory=confirm,
    ) as (sessions, _):
        sid = (await sessions.create("chat")).id
        view = sessions.enter(sid)
        await sessions.send_message(view, prompt)
    assert calls == (0 if case in {"bad_evidence", "temporary_evidence"} else 1)
    assert SessionStore(tmp_path).load_chat_view(sid).effective_memory() == {}


async def test_duplicate_skips_confirmation_and_temporary_expires_on_reentry(
    tmp_path: Path,
) -> None:
    model = Model()
    replies = iter(("persist", "temporary"))

    async def confirm(review: MemoryReview):
        return next(replies)

    async with open_runtime(
        config(),
        observe,
        provider=model,
        data_dir=tmp_path,
        confirm_memory=confirm,
    ) as (sessions, _):
        sid = (await sessions.create("chat")).id
        view = sessions.enter(sid)
        model.candidate = ("uv run pytest", ROOT)
        await sessions.send_message(view, ROOT)
        await sessions.send_message(view, ROOT)
        assert sum(len(t.revisions) for t in view.turns) == 1

        model.candidate = ("pytest -q", CHILD)
        await sessions.send_message(view, CHILD)
        assert view.temporary_memory == {KEY: "pytest -q"}
        assert "project.test.command: pytest -q" in model.prompts[-1]
        assert sessions.enter(sid).temporary_memory == {}
        assert sessions.enter(sid).effective_memory()[KEY].content == "uv run pytest"


async def test_chat_displays_full_candidate_and_saved_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    content = "uv run pytest " + "x" * 90
    model = Model()
    model.candidate = (content, ROOT)
    inputs = iter([ROOT, "/memory", f"/memory show {KEY}", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))

    async def reply(self: Terminal, prompt: str) -> str:
        assert prompt == "[memory decision] "
        return "2"

    monkeypatch.setattr(Terminal, "_read_choice", reply)
    assert await chat(config(), provider=model) == 0
    output = capsys.readouterr().out
    assert content in output and ROOT in output and "候选规则" in output
    assert f"{KEY}  {content}" in output


async def test_legacy_notes_are_readable_but_not_injected(tmp_path: Path) -> None:
    model = Model()
    store = SessionStore(tmp_path)
    async with open_runtime(config(), observe, provider=model, data_dir=tmp_path) as (sessions, _):
        sid = (await sessions.create("chat")).id
        view = sessions.enter(sid)
        store.begin(view, "old-run", "old input", None)
        store.append_note(sid, "unconfirmed legacy note", "old-run")
        store.finish(sid, "old-run", [])
        reopened = sessions.enter(sid)
        assert "unconfirmed legacy note" in reopened.notes()
        await sessions.send_message(reopened, "continue")
        assert "unconfirmed legacy note" not in model.prompts[-1]
