from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from pydantic import BaseModel

from kama_claude.core.config import KamaConfig
from kama_claude.core.events.bus import EventBus, EventHandler
from kama_claude.core.llm.base import LLMProvider
from kama_claude.core.llm.provider import AnthropicProvider
from kama_claude.core.memory.revisions import MemoryConfirmation, MemoryReview
from kama_claude.core.permissions.manager import PermissionManager
from kama_claude.core.runner import AgentRunner
from kama_claude.core.session.manager import SessionManager
from kama_claude.core.session.store import SessionStore, now
from kama_claude.core.trace.record import TraceRecord
from kama_claude.core.trace.writer import TraceWriter

DATA_DIR = Path(".kama/data")


@asynccontextmanager
async def open_runtime(
    config: KamaConfig,
    observer: EventHandler,
    *,
    provider: LLMProvider | None = None,
    data_dir: Path = DATA_DIR,
    confirm_memory: MemoryConfirmation | None = None,
) -> AsyncIterator[tuple[SessionManager, PermissionManager]]:
    data_dir = data_dir.resolve()
    model = provider or AnthropicProvider(config.llm.default_model)
    store = SessionStore(data_dir)
    logging.getLogger(__name__).info("Local runtime started, data=%s", data_dir)
    permissions = PermissionManager(
        policy_file=data_dir / "policy.toml",
        timeout_s=config.permission.timeout_s,
    )
    bus = EventBus()
    trace = TraceWriter(Path(config.trace.file).expanduser()) if config.trace.enabled else None
    if trace is not None:
        trace_writer = trace
        await trace_writer.start()

        async def record(event: BaseModel) -> None:
            trace_writer.emit(
                TraceRecord(
                    ts=now(),
                    direction="CORE",
                    layer="event",
                    kind=str(getattr(event, "type", "event")),
                    run_id=getattr(event, "run_id", None),
                    data=event.model_dump(mode="json"),
                )
            )

        bus.subscribe(record)
    bus.subscribe(observer)

    def make_runner() -> AgentRunner:
        return AgentRunner(
            config,
            bus=bus,
            provider=model,
            runs_dir=data_dir / "runs",
            trace=trace,
            permission_manager=permissions,
        )

    async def confirm(review: MemoryReview):
        if confirm_memory is None:
            return "keep"
        timeout = config.permission.timeout_s or None
        try:
            return await asyncio.wait_for(confirm_memory(review), timeout)
        except TimeoutError:
            print("[memory] 确认超时，保留已有记忆。", flush=True)
            return "keep"

    try:
        yield SessionManager(store, make_runner, bus, model, confirm), permissions
    finally:
        if trace is not None:
            await trace.stop()
