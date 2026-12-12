from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import kama_claude.core.tools.invocation as invocation
from kama_claude.core.bus.events import ToolCallFailedEvent
from kama_claude.core.events.bus import EventBus
from kama_claude.core.llm.types import ToolCallBlock
from kama_claude.core.memory.revisions import MemoryRun
from kama_claude.core.tools.base import BaseTool, ToolResult
from kama_claude.core.tools.builtin.list_dir import ListDirTool
from kama_claude.core.tools.builtin.note_save import NoteSaveTool
from kama_claude.core.tools.builtin.powershell import PowerShellTool
from kama_claude.core.tools.builtin.read_file import ReadFileTool
from kama_claude.core.tools.builtin.write_file import WriteFileTool
from kama_claude.core.tools.errors import RateLimitedError
from kama_claude.core.tools.registry import ToolRegistry


async def execute(tool: BaseTool, **params: Any) -> tuple[ToolResult, list[ToolCallFailedEvent]]:
    registry = ToolRegistry()
    registry.register(tool)
    bus = EventBus()
    failures: list[ToolCallFailedEvent] = []

    async def collect(event: object) -> None:
        if isinstance(event, ToolCallFailedEvent):
            failures.append(event)

    bus.subscribe(collect)
    result = await invocation.invoke_tool(
        registry,
        ToolCallBlock(id="t1", name=tool.name, input=params),
        bus,
        run_id="r",
    )
    return result, failures


@pytest.mark.parametrize(
    ("tool", "method", "path"),
    [
        (ReadFileTool(), "read_bytes", "sample.txt"),
        (ListDirTool(), "iterdir", "."),
    ],
)
@pytest.mark.parametrize("failures_before_success", [1, 2])
async def test_read_only_sharing_violation_retries_at_most_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: BaseTool,
    method: str,
    path: str,
    failures_before_success: int,
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("sample.txt").write_text("ok", encoding="utf-8")
    monkeypatch.setattr(invocation, "_RETRY_DELAY_S", 0)
    original = getattr(Path, method)
    calls = 0

    def operation(target: Path):
        nonlocal calls
        calls += 1
        if calls <= failures_before_success:
            raise OSError(0, "file busy", str(target), 32)
        return original(target)

    monkeypatch.setattr(Path, method, operation)
    result, failures = await execute(tool, path=path)
    assert calls == 2
    assert result.is_error == (failures_before_success == 2)
    assert [event.attempt for event in failures] == list(range(1, failures_before_success + 1))
    assert all(event.error_class == "temporary_lock" for event in failures)


@pytest.mark.parametrize("winerror", [2, 5])
async def test_read_permanent_failure_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    winerror: int,
) -> None:
    read = Mock(side_effect=OSError(0, "read failed", "sample.txt", winerror))
    monkeypatch.setattr(Path, "read_bytes", read)
    result, failures = await execute(ReadFileTool(), path="sample.txt")
    assert result.is_error
    read.assert_called_once()
    assert [event.attempt for event in failures] == [1]


async def test_write_failure_is_not_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("partial.txt")
    calls = 0

    def partial_write(target: Path, content: str, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        with target.open("a", encoding="utf-8") as stream:
            stream.write(content[:1])
        raise OSError(0, "file busy after partial write", str(target), 33)

    monkeypatch.setattr(Path, "write_text", partial_write)
    result, failures = await execute(WriteFileTool(), path=str(path), content="hello")
    assert result.is_error and calls == 1
    assert path.read_text(encoding="utf-8") == "h"
    assert [event.attempt for event in failures] == [1]


async def test_note_failure_is_not_retried(tmp_path: Path) -> None:
    memory = Mock(spec=MemoryRun)
    path = tmp_path / "note.txt"

    async def partial_save(key: str, content: str, evidence: str) -> None:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(content)
        raise RuntimeError("failed after writing")

    memory.propose.side_effect = partial_save
    result, failures = await execute(
        NoteSaveTool(memory, EventBus(), "r"),
        key="rule.test",
        content="saved",
        evidence="Remember this.",
    )
    assert result.is_error
    memory.propose.assert_awaited_once_with("rule.test", "saved", "Remember this.")
    assert path.read_text(encoding="utf-8") == "saved"
    assert [event.attempt for event in failures] == [1]


async def test_powershell_failure_is_not_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    result, failures = await execute(
        PowerShellTool(),
        command="Add-Content -Path 'effects.txt' -Value 'once'; exit 7",
    )
    assert result.is_error
    assert "[exit 7]" in result.content
    assert Path("effects.txt").read_text().splitlines() == ["once"]
    assert [event.attempt for event in failures] == [1]


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (RuntimeError("unknown failure"), "runtime_error"),
        (RateLimitedError("rate limited"), "rate_limited"),
        (TimeoutError(), "timeout"),
    ],
)
async def test_read_other_errors_do_not_trigger_retry(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    category: str,
) -> None:
    read = Mock(side_effect=error)
    monkeypatch.setattr(Path, "read_bytes", read)
    result, failures = await execute(ReadFileTool(), path="sample.txt")
    assert result.error_type == category
    read.assert_called_once()
    assert [event.attempt for event in failures] == [1]
