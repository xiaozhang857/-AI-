from __future__ import annotations

from pydantic import BaseModel

from kama_claude.cli.commands.chat import Terminal
from kama_claude.core.config import KamaConfig
from kama_claude.core.llm.base import LLMProvider
from kama_claude.core.runtime import open_runtime
from kama_claude.core.session.store import ChatView


class StdoutPrinter(Terminal):
    async def handle(self, event: BaseModel) -> None:
        await super().handle(event)
        data = event.model_dump()
        event_type = data["type"]
        if event_type == "run.started":
            print(f"[run] {data['run_id']}")
        elif event_type == "step.started":
            print(f"[step {data['step']}] planning")
        elif event_type == "run.finished":
            print(f"[run] {data['status']}: {data.get('reason') or 'done'}")


async def run(goal: str, config: KamaConfig, *, provider: LLMProvider | None = None) -> int:
    terminal = StdoutPrinter()
    async with open_runtime(
        config,
        terminal.handle,
        provider=provider,
        confirm_memory=terminal.confirm_memory,
    ) as (sessions, permissions):
        terminal.permissions = permissions
        session = await sessions.create("one_shot", goal[:40])
        try:
            outcome = await sessions.send_message(ChatView(session.id), goal)
        finally:
            await terminal.stop_approval()
    return 0 if outcome.status == "success" else 1
