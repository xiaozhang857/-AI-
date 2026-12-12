from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal

MemoryDecision = Literal["keep", "persist", "temporary"]
_TEMPORARY = re.compile(
    r"仅(?:本次|本轮)|这次(?:先|只)|暂时|临时|不要记|不必记|"
    r"\b(?:only this time|just for now|for this run only|do not remember)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MemoryDraft:
    key: str
    content: str
    evidence: str
    source_run_id: str
    replaces_id: int | None = None


@dataclass(frozen=True)
class MemoryRevision:
    id: int
    key: str
    content: str
    session_id: str
    run_id: str
    evidence: str
    source_run_id: str
    replaces_id: int | None


@dataclass(frozen=True)
class MemoryReview:
    draft: MemoryDraft
    session_id: str
    previous: MemoryRevision | MemoryDraft | None
    rules: tuple[MemoryRevision, ...]
    references: tuple[str, ...]


MemoryConfirmation = Callable[[MemoryReview], Awaitable[MemoryDecision]]


class MemoryRun:
    def __init__(
        self,
        *,
        session_id: str,
        existing: dict[str, MemoryRevision],
        user_inputs: Mapping[str, str],
        temporary: dict[str, str],
        confirm: MemoryConfirmation | None,
    ) -> None:
        self.session_id = session_id
        self._existing = existing
        self._user_inputs = user_inputs
        self._confirm = confirm
        self.reference_texts: tuple[tuple[str, str], ...] = ()
        self.temporary = dict(temporary)
        self.pending: dict[str, MemoryDraft] = {}

    def notes(self) -> str:
        effective = {key: item.content for key, item in self._existing.items()}
        effective.update((key, item.content) for key, item in self.pending.items())
        effective.update(self.temporary)
        return "\n".join(f"{key}: {content}" for key, content in sorted(effective.items()))

    def _related_references(self, content: str) -> tuple[str, ...]:
        words = set(re.findall(r"[a-z0-9_./-]{3,}", content.casefold()))
        chinese = re.findall(r"[\u4e00-\u9fff]+", content)
        words.update(segment[i : i + 3] for segment in chinese for i in range(len(segment) - 2))
        matches = []
        for label, text in self.reference_texts:
            for line in text.splitlines():
                if any(term in line.casefold() for term in words):
                    matches.append(f"{label}: {line}")
        return tuple(dict.fromkeys(matches))[:5]

    async def propose(self, key: str, content: str, evidence: str) -> tuple[str, str | None]:
        source_id = next(
            (
                run_id
                for run_id, text in reversed(tuple(self._user_inputs.items()))
                if evidence.strip() == text.strip()
            ),
            None,
        )
        if not source_id or _TEMPORARY.search(evidence):
            return "unsupported_evidence", None

        committed = self._existing.get(key)
        previous = self.pending.get(key) or committed
        if (previous is not None and content == previous.content) or self.temporary.get(
            key
        ) == content:
            return "duplicate", source_id

        draft = MemoryDraft(key, content, evidence, source_id, committed.id if committed else None)
        if self._confirm is None:
            return "keep", source_id
        decision = await self._confirm(
            MemoryReview(
                draft,
                self.session_id,
                previous,
                tuple(self._existing.values()),
                self._related_references(content),
            )
        )
        if decision == "persist":
            self.pending[key] = draft
            self.temporary.pop(key, None)
        elif decision == "temporary":
            self.temporary[key] = content
        return decision, source_id
