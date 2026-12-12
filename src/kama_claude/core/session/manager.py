from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable

from kama_claude.core.bus.events import (
    SessionBranchedEvent,
    SessionClosedEvent,
    SessionCreatedEvent,
    SessionMessageReceivedEvent,
    SessionResumedEvent,
    SessionWaitingForInputEvent,
)
from kama_claude.core.compact.compactor import Compactor
from kama_claude.core.events.bus import EventBus
from kama_claude.core.llm.base import LLMProvider
from kama_claude.core.memory.revisions import MemoryConfirmation, MemoryRun
from kama_claude.core.runner import AgentRunner, RunOutcome
from kama_claude.core.runs import new_run_id
from kama_claude.core.session.model import Session, SessionMode
from kama_claude.core.session.store import ChatView, SessionError, SessionStore, now

log = logging.getLogger(__name__)


class SessionManager:
    def __init__(
        self,
        store: SessionStore,
        runner_factory: Callable[[], AgentRunner],
        bus: EventBus,
        provider: LLMProvider,
        confirm_memory: MemoryConfirmation | None = None,
    ) -> None:
        self.store = store
        self._runner_factory = runner_factory
        self._bus = bus
        self._provider = provider
        self._confirm_memory = confirm_memory

    async def create(
        self, mode: SessionMode, title: str = "", parent_id: str | None = None
    ) -> Session:
        ts = now()
        session = Session(
            id=f"sess-{uuid.uuid4().hex[:12]}",
            mode=mode,
            status="active",
            title=title,
            created_at=ts,
            updated_at=ts,
            parent_id=parent_id,
        )
        self.store.create(session)
        await self._bus.publish(SessionCreatedEvent(session_id=session.id, mode=mode, ts=ts))
        if parent_id is not None:
            await self._bus.publish(
                SessionBranchedEvent(
                    session_id=session.id,
                    parent_id=parent_id,
                    ts=ts,
                )
            )
        return session

    def enter(self, sid: str) -> ChatView:
        session = self.store.read_meta(sid)
        if session.mode != "chat":
            raise SessionError("Only chat sessions can be resumed.")
        with self.store.lock(sid):
            self.store.recover(sid)
            view = self.store.load_chat_view(sid)
            self._export(view)
        return view

    async def send_message(self, view: ChatView, content: str) -> RunOutcome:
        sid = view.session_id
        with self.store.lock(sid):
            self.store.recover(sid)
            session = self.store.read_meta(sid)
            self.store.refresh_local(view)
            previous = view.turn_ids
            history = view.messages()
            checkpoint = self.store.read_checkpoint(view)
            if checkpoint is not None:
                _, count, summary, tail = checkpoint
                covered_rows = sum(len(t.messages) for t in view.turns[:count])
                history = [
                    {"role": "user", "content": summary},
                    {
                        "role": "assistant",
                        "content": "Understood, I'll continue from this summary.",
                    },
                    *tail,
                    *history[covered_rows:],
                ]
            run_id = new_run_id()
            self.store.begin(view, run_id, content, checkpoint[0] if checkpoint else None)
            memory = MemoryRun(
                session_id=sid,
                existing=view.effective_memory(),
                user_inputs={**view.user_inputs(), run_id: content},
                temporary=view.temporary_memory,
                confirm=self._confirm_memory,
            )
            try:
                if session.status in {"waiting_for_input", "closed"}:
                    await self._bus.publish(SessionResumedEvent(session_id=sid, ts=now()))
                await self._bus.publish(
                    SessionMessageReceivedEvent(
                        session_id=sid,
                        content=content,
                        ts=now(),
                    )
                )
                result = await self._runner_factory().run_and_capture(
                    content,
                    run_id=run_id,
                    session=session,
                    store=self.store,
                    history=[*history, {"role": "user", "content": content}],
                    memory=memory,
                    notes=view.notes(),
                )
            except (Exception, asyncio.CancelledError):
                self.store.finish(sid, run_id, [], interrupted=True)
                raise
            self.store.finish(
                sid,
                run_id,
                result.messages,
                interrupted=result.reason == "cancelled",
                memory_drafts=tuple(memory.pending.values()) if result.status == "success" else (),
            )
            if result.status == "success":
                view.temporary_memory = memory.temporary
            self.store.refresh_local(view)
            if result.compaction is not None and result.status == "success":
                summary, offset = result.compaction
                self.store.checkpoint(view, summary, result.messages[offset:])
            self._export(view, previous)
            if session.mode == "one_shot":
                await self._bus.publish(SessionClosedEvent(session_id=sid, ts=now()))
            else:
                await self._bus.publish(
                    SessionWaitingForInputEvent(
                        session_id=sid,
                        last_run_id=run_id,
                        ts=now(),
                    )
                )
            if result.reason == "cancelled":
                raise asyncio.CancelledError
            return result

    async def compact(self, view: ChatView, focus: str) -> int:
        with self.store.lock(view.session_id):
            self.store.refresh_local(view)
            if not view.turns:
                raise SessionError("There is no history to compact.")
            compactor = Compactor(
                self._bus, self.store.session_dir(view.session_id), view.session_id
            )
            result = await compactor.compact_messages(view.messages(), self._provider, focus)
            if result is None:
                raise SessionError("Compaction failed.")
            return self.store.checkpoint(view, result.summary_text)

    async def close(self, sid: str) -> None:
        with self.store.lock(sid):
            self.store.close(sid)
        await self._bus.publish(SessionClosedEvent(session_id=sid, ts=now()))

    def _export(self, view: ChatView, previous: list[str] | None = None) -> None:
        try:
            self.store.export(view, previous)
        except OSError:
            log.exception("Could not export session %s; SQLite history is intact.", view.session_id)
