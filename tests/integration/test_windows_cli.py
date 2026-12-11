from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_MODEL = """
from kama_claude.cli.main import main
from kama_claude.core import runtime
from kama_claude.core.llm.types import LlmResponse, ToolCallBlock

class FixtureModel:
    def __init__(self, model):
        pass

    async def chat(self, messages, tool_schemas, bus, run_id, **kwargs):
        if messages[-1]["content"] == "create fixture":
            return LlmResponse(stop_reason="tool_use", tool_calls=[
                ToolCallBlock(id="fixture-write", name="write_file",
                              input={"path": "workspace/fixture.py", "content": "print(42)"}),
            ])
        return LlmResponse(stop_reason="end_turn", text="done")

runtime.AnthropicProvider = FixtureModel
main()
"""


def _cli(root: Path, *args: str, stdin: str = "") -> str:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("KAMA_", "ANTHROPIC_"))
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", _MODEL, *args],
        cwd=root,
        input=stdin,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=12,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_windows_process_can_approve_write_and_resume_branch(tmp_path: Path) -> None:
    assert sys.platform == "win32"
    out = _cli(
        tmp_path, "chat", stdin="root request\n/fork alternative\ncreate fixture\ny\n/tree\n/exit\n"
    )
    session_ids = [
        line.split("[session: ", 1)[1].split("]", 1)[0]
        for line in out.splitlines()
        if "[session: " in line
    ]
    parent, branch = session_ids
    assert "[approval]" in out and parent != branch
    assert (tmp_path / "workspace/fixture.py").read_text(encoding="utf-8") == "print(42)"
    _cli(tmp_path, "chat", "--resume", parent, stdin="new parent requirement\n/exit\n")
    resumed = _cli(tmp_path, "chat", "--resume", branch, stdin="/history\n/exit\n")
    assert "root request" in resumed
    assert "new parent requirement" in resumed
    assert "create fixture" in resumed
    root = tmp_path / ".kama/data"
    assert (root / "logs/kama.log").is_file()
    assert (root / "traces/trace.jsonl").is_file()
    event_log = next((root / "sessions" / branch).glob("runs/*/events.jsonl"))
    events = [json.loads(line) for line in event_log.read_text(encoding="utf-8").splitlines()]
    assert any(e["type"] == "permission.granted" and e["decision"] == "allow_once" for e in events)
    assert any(e["type"] == "tool.call_finished" and e["tool_name"] == "write_file" for e in events)
