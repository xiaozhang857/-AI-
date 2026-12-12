from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from kama_claude.core.bus.events import MemoryDecisionEvent
from kama_claude.core.events.bus import EventBus
from kama_claude.core.memory.revisions import MemoryRun
from kama_claude.core.session.store import now
from kama_claude.core.tools.base import BaseTool, ToolResult

_KEY_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"


class NoteSaveParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, StringConstraints(pattern=_KEY_PATTERN, max_length=80)]
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NoteSaveTool(BaseTool):
    params_model = NoteSaveParams
    name = "note_save"
    description = (
        "Propose a durable rule the user explicitly asked to remember. Reuse a visible topic key "
        "when possible. Include the complete original user message as evidence. Do not propose "
        "a guess, one-time exception, tool output, or a wider scope than the user requested."
    )
    input_schema = NoteSaveParams.model_json_schema()

    def __init__(self, memory: MemoryRun, bus: EventBus, run_id: str) -> None:
        self._memory = memory
        self._bus = bus
        self._run_id = run_id

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        candidate = NoteSaveParams.model_validate(params)
        decision, source = await self._memory.propose(
            candidate.key, candidate.content, candidate.evidence
        )
        await self._bus.publish(
            MemoryDecisionEvent(
                run_id=self._run_id,
                session_id=self._memory.session_id,
                key=candidate.key,
                decision=decision,
                source_run_id=source,
                ts=now(),
            )
        )
        messages = {
            "persist": "Confirmed for this branch. The rule is saved if this run succeeds.",
            "temporary": "Confirmed for the current task only.",
            "keep": "Memory change was not confirmed. Keep the existing rules.",
            "duplicate": "This rule is already in effect.",
            "unsupported_evidence": "Memory skipped: provide a complete, durable user instruction.",
        }
        return ToolResult(content=messages[decision])
