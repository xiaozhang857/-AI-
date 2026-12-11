from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from kama_claude.cli.commands import chat
from kama_claude.cli.commands.run import run
from kama_claude.core.config import KamaConfig
from kama_claude.core.llm.types import LlmResponse, ToolCallBlock
from kama_claude.core.session.model import Session
from kama_claude.core.session.store import SessionStore, now


class FakeModel:
    def __init__(self) -> None:
        self.inputs: list[list[str]] = []

    async def chat(self, messages, tool_schemas, bus, run_id, **kwargs) -> LlmResponse:
        users = [m["content"] for m in messages if isinstance(m["content"], str)]
        self.inputs.append(users)
        if messages[-1]["content"] == "create":
            return LlmResponse(
                stop_reason="tool_use",
                tool_calls=[
                    ToolCallBlock(
                        id="write-1",
                        name="write_file",
                        input={"path": "workspace/示例.py", "content": "print('hello')\n"},
                    )
                ],
            )
        return LlmResponse(stop_reason="end_turn", text="done")


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> KamaConfig:
    monkeypatch.chdir(tmp_path)
    config = KamaConfig()
    return config


@pytest.mark.parametrize("decision, result", [("y", "granted"), ("n", "denied"), ("", "denied")])
async def test_local_run_approval(
    settings: KamaConfig,
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    result: str,
) -> None:
    settings.permission.timeout_s = 0.03

    async def reply(_: chat.Terminal) -> str:
        if not decision:
            await asyncio.sleep(1)
        return decision

    monkeypatch.setattr(chat.Terminal, "_read_approval", reply)
    assert await run("create", settings, provider=FakeModel()) == 0
    assert Path("workspace/示例.py").is_file() == (decision == "y")
    events = next(Path(".kama/data/sessions").glob("*/runs/*/events.jsonl"))
    rows = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
    permission = next(row for row in rows if row["type"] == f"permission.{result}")
    assert permission["decision"] == (
        {"y": "allow_once", "n": "deny_once"}.get(decision, "timeout")
    )
    assert Path(".kama/data/traces/trace.jsonl").is_file()


async def test_chat_refreshes_ancestors_only_on_entry(
    settings: KamaConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = FakeModel()
    load_view = SessionStore.load_chat_view
    entries: list[str] = []

    def enter(store: SessionStore, sid: str):
        entries.append(sid)
        return load_view(store, sid)

    monkeypatch.setattr(SessionStore, "load_chat_view", enter)
    inputs = iter(
        [
            "invalid\udce9",
            "root first",
            "/fork child",
            "child first",
            "child second",
            "/switch parent",
            "root update",
            "/switch child",
            "child third",
            "/tree",
            "/exit",
        ]
    )

    def read(_: str) -> str:
        line = next(inputs)
        if line == "/switch parent":
            return "/switch " + entries[0]
        if line == "/switch child":
            return "/switch " + entries[1]
        return line

    monkeypatch.setattr("builtins.input", read)
    assert await chat.chat(settings, provider=model) == 0
    parent, child, _, _ = entries
    assert entries == [parent, child, parent, child]
    assert model.inputs == [
        ["root first"],
        ["root first", "child first"],
        ["root first", "child first", "child second"],
        ["root first", "root update"],
        ["root first", "child first", "child second", "root update", "child third"],
    ]
    captured = capsys.readouterr()
    assert "valid UTF-8" in captured.err
    assert f"  {child}" in captured.out
    export = Path(".kama/data/sessions") / child / "thread.jsonl"
    assert "root update" in export.read_text(encoding="utf-8")

    monkeypatch.setattr("builtins.input", lambda _: "/exit")
    assert await chat.chat(settings, resume=child, provider=model) == 0
    assert entries[-1] == child


@pytest.mark.parametrize("choice", ["1", "sess-existing", "0"])
async def test_start_menu_lists_first_question_and_selects_session(
    settings: KamaConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    choice: str,
) -> None:
    store = SessionStore(Path(".kama/data"))
    stamp = now()
    existing = Session("sess-existing", "chat", "closed", "A custom title", stamp, stamp)
    store.create(existing)
    view = store.load_chat_view(existing.id)
    store.begin(view, "first", "第一个问题：怎么给城市着色？", None)
    store.finish(existing.id, "first", [])
    store.begin(view, "second", "后续问题", None)
    store.finish(existing.id, "second", [])
    store.create(Session("sess-one-shot", "one_shot", "closed", "Single run", stamp, stamp))

    inputs = iter(["invalid", choice, "/exit"])
    monkeypatch.setattr("builtins.input", lambda _: next(inputs))
    model = FakeModel()
    assert await chat.chat(settings, provider=model) == 0
    output = capsys.readouterr().out
    assert "sess-existing  第一个问题：怎么给城市着色？" in output
    assert "后续问题" not in output
    assert "sess-one-shot" not in output
    assert "无效选择" in output
    assert ("[session: sess-existing]" in output) == (choice != "0")
    assert len(store.list_chats()) == (2 if choice == "0" else 1)
    assert not model.inputs
