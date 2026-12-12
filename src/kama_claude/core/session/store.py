from __future__ import annotations

import json
import msvcrt
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kama_claude.core.memory.revisions import MemoryDraft, MemoryRevision
from kama_claude.core.session.model import Session

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, parent_id TEXT REFERENCES sessions(id), title TEXT NOT NULL,
    mode TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_parent ON sessions(parent_id);
CREATE TABLE IF NOT EXISTS turns (
    run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    status TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
    commit_order INTEGER UNIQUE, context_turn_ids_json TEXT NOT NULL, checkpoint_id INTEGER
);
CREATE INDEX IF NOT EXISTS turns_session ON turns(session_id, commit_order);
CREATE UNIQUE INDEX IF NOT EXISTS active_turn ON turns(session_id) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS messages (
    run_id TEXT NOT NULL REFERENCES turns(run_id), ordinal INTEGER NOT NULL,
    role TEXT NOT NULL, content_json TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, ordinal)
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES turns(run_id),
    content TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memory_revisions (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL, content TEXT NOT NULL,
    session_id TEXT NOT NULL REFERENCES sessions(id), run_id TEXT NOT NULL REFERENCES turns(run_id),
    evidence TEXT NOT NULL, source_run_id TEXT NOT NULL REFERENCES turns(run_id),
    replaces_id INTEGER REFERENCES memory_revisions(id), created_at TEXT NOT NULL,
    UNIQUE (run_id, key)
);
CREATE TABLE IF NOT EXISTS compaction_checkpoints (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
    covered_turn_ids_json TEXT NOT NULL, summary TEXT NOT NULL,
    tail_json TEXT NOT NULL, created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat()


class SessionError(RuntimeError):
    pass


@dataclass
class Turn:
    run_id: str
    session_id: str
    order: int
    messages: list[dict[str, Any]]
    notes: list[str]
    depth: int = 0
    revisions: list[MemoryRevision] = field(default_factory=list)


@dataclass
class ChatView:
    session_id: str
    turns: list[Turn] = field(default_factory=list)
    export_signature: tuple[int, int] | None = None
    temporary_memory: dict[str, str] = field(default_factory=dict)

    def effective_memory(self) -> dict[str, MemoryRevision]:
        effective: dict[str, MemoryRevision] = {}
        for turn in sorted(self.turns, key=lambda item: (-item.depth, item.order)):
            for revision in turn.revisions:
                effective[revision.key] = revision
        return effective

    def user_inputs(self) -> dict[str, str]:
        return {
            turn.run_id: turn.messages[0]["content"]
            for turn in self.turns
            if turn.messages
            and turn.messages[0]["role"] == "user"
            and isinstance(turn.messages[0]["content"], str)
        }

    @property
    def turn_ids(self) -> list[str]:
        return [turn.run_id for turn in self.turns]

    def messages(self) -> list[dict[str, Any]]:
        return [
            {"role": row["role"], "content": row["content"]}
            for turn in self.turns
            for row in turn.messages
        ]

    def notes(self) -> str:
        return "\n\n".join(note for turn in self.turns for note in turn.notes)


class SessionStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.database = root / "sessions.sqlite3"
        with self._connection() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.database, timeout=5)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection

    def session_dir(self, sid: str) -> Path:
        return self.root / "sessions" / sid

    def runs_dir(self, sid: str) -> Path:
        return self.session_dir(sid) / "runs"

    @contextmanager
    def lock(self, sid: str) -> Iterator[None]:
        self.read_meta(sid)
        directory = self.session_dir(sid)
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / ".lock").open("ab") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise SessionError(f"Session {sid} is busy in another terminal.") from exc
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def create(self, session: Session) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session.id,
                    session.parent_id,
                    session.title,
                    session.mode,
                    session.status,
                    session.created_at,
                    session.updated_at,
                ),
            )

    def read_meta(self, sid: str) -> Session:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        if row is None:
            raise SessionError(f"Session {sid} was not found.")
        return Session.from_dict(dict(row))

    def list_chats(self) -> list[tuple[str, str]]:
        with self._connection() as connection:
            rows = connection.execute("""
                SELECT session.id, (
                    SELECT message.content_json
                    FROM turns AS turn
                    JOIN messages AS message ON message.run_id = turn.run_id
                    WHERE turn.session_id = session.id
                      AND message.ordinal = 0 AND message.role = 'user'
                    ORDER BY turn.started_at, turn.run_id
                    LIMIT 1
                ) AS first_question
                FROM sessions AS session
                WHERE session.mode = 'chat'
                ORDER BY session.updated_at DESC, session.id
            """).fetchall()
        return [
            (row["id"], json.loads(row["first_question"]) if row["first_question"] else "")
            for row in rows
        ]

    def tree(self, sid: str) -> list[Session]:
        self.read_meta(sid)
        with self._connection() as connection:
            rows = connection.execute(
                """
                WITH RECURSIVE ancestors(id, parent_id) AS (
                    SELECT id, parent_id FROM sessions WHERE id = ?
                    UNION ALL SELECT s.id, s.parent_id
                    FROM sessions s JOIN ancestors a ON s.id = a.parent_id
                ), descendants(id) AS (
                    SELECT id FROM ancestors WHERE parent_id IS NULL
                    UNION ALL SELECT s.id FROM sessions s JOIN descendants d ON s.parent_id = d.id
                )
                SELECT s.* FROM sessions s JOIN descendants d USING (id)
                ORDER BY s.created_at, s.id
            """,
                (sid,),
            ).fetchall()
        return [Session.from_dict(dict(row)) for row in rows]

    def _turns(self, sid: str, *, ancestors: bool, after: int = 0) -> list[Turn]:
        with self._connection() as connection:
            connection.execute("BEGIN")
            connection.execute(
                """
                CREATE TEMP TABLE selected AS
                WITH RECURSIVE chain(id, parent_id, depth) AS (
                    SELECT id, parent_id, 0 FROM sessions WHERE id = ?
                    UNION ALL SELECT s.id, s.parent_id, c.depth + 1
                    FROM sessions s JOIN chain c ON s.id = c.parent_id WHERE ?
                )
                SELECT t.run_id, t.session_id, t.commit_order, c.depth FROM turns t
                JOIN chain c ON c.id = t.session_id WHERE t.commit_order > ?
            """,
                (sid, ancestors, after),
            )
            turns = {
                row["run_id"]: Turn(
                    row["run_id"], row["session_id"], row["commit_order"], [], [], row["depth"]
                )
                for row in connection.execute("SELECT * FROM selected ORDER BY commit_order")
            }
            for row in connection.execute("""
                SELECT m.* FROM messages m JOIN selected s USING (run_id)
                ORDER BY s.commit_order, m.ordinal
            """):
                turns[row["run_id"]].messages.append(
                    {
                        "role": row["role"],
                        "content": json.loads(row["content_json"]),
                        "ts": row["created_at"],
                    }
                )
            for row in connection.execute("""
                SELECT n.run_id, n.content FROM notes n JOIN selected s USING (run_id) ORDER BY n.id
            """):
                turns[row["run_id"]].notes.append(row["content"])
            for row in connection.execute("""
                SELECT r.id, r.key, r.content, r.session_id, r.run_id,
                       r.evidence, r.source_run_id, r.replaces_id
                FROM memory_revisions r JOIN selected s USING (run_id) ORDER BY r.id
            """):
                turns[row["run_id"]].revisions.append(MemoryRevision(**dict(row)))
        return list(turns.values())

    def load_chat_view(self, sid: str) -> ChatView:
        self.read_meta(sid)
        return ChatView(sid, self._turns(sid, ancestors=True))

    def refresh_local(self, view: ChatView) -> None:
        after = max((t.order for t in view.turns if t.session_id == view.session_id), default=0)
        view.turns.extend(self._turns(view.session_id, ancestors=False, after=after))
        view.turns.sort(key=lambda turn: turn.order)

    def recover(self, sid: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE turns SET status='interrupted', completed_at=? "
                "WHERE session_id=? AND status='active'",
                (now(), sid),
            )

    @staticmethod
    def _insert_messages(
        connection: sqlite3.Connection, run_id: str, rows: list[dict[str, Any]], start: int
    ) -> None:
        connection.executemany(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?)",
            [
                (run_id, i, row["role"], json.dumps(row["content"], ensure_ascii=False), now())
                for i, row in enumerate(rows, start)
            ],
        )

    def begin(self, view: ChatView, run_id: str, content: str, checkpoint_id: int | None) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT INTO turns VALUES (?, ?, 'active', ?, NULL, NULL, ?, ?)",
                (run_id, view.session_id, now(), json.dumps(view.turn_ids), checkpoint_id),
            )
            self._insert_messages(connection, run_id, [{"role": "user", "content": content}], 0)
            connection.execute(
                "UPDATE sessions SET title=CASE WHEN title='' THEN ? ELSE title END, "
                "updated_at=?, status='active' WHERE id=?",
                (content[:40], now(), view.session_id),
            )

    def finish(
        self,
        sid: str,
        run_id: str,
        messages: list[dict[str, Any]],
        *,
        interrupted: bool = False,
        memory_drafts: tuple[MemoryDraft, ...] = (),
    ) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active = connection.execute(
                "SELECT 1 FROM turns WHERE run_id=? AND session_id=? AND status='active'",
                (run_id, sid),
            ).fetchone()
            if active is None:
                raise SessionError("No active turn to finish.")
            self._insert_messages(connection, run_id, messages, 1)
            order = None
            if not interrupted:
                order = connection.execute(
                    "SELECT COALESCE(MAX(commit_order), 0) + 1 FROM turns"
                ).fetchone()[0]
            connection.execute(
                "UPDATE turns SET status=?, completed_at=?, commit_order=? WHERE run_id=?",
                ("interrupted" if interrupted else "complete", now(), order, run_id),
            )
            if not interrupted:
                connection.executemany(
                    "INSERT INTO memory_revisions(key,content,session_id,run_id,evidence,"
                    "source_run_id,replaces_id,created_at) VALUES (?,?,?,?,?,?,?,?)",
                    [
                        (
                            draft.key,
                            draft.content,
                            sid,
                            run_id,
                            draft.evidence,
                            draft.source_run_id,
                            draft.replaces_id,
                            now(),
                        )
                        for draft in memory_drafts
                    ],
                )
            connection.execute(
                "UPDATE sessions SET status=CASE WHEN mode='one_shot' THEN 'closed' "
                "ELSE 'waiting_for_input' END, updated_at=? WHERE id=?",
                (now(), sid),
            )

    def close(self, sid: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "UPDATE sessions SET status='closed', updated_at=? WHERE id=?", (now(), sid)
            )

    def append_note(self, sid: str, content: str, run_id: str) -> None:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO notes(run_id, content, created_at)
                SELECT run_id, ?, ? FROM turns WHERE run_id = ? AND session_id = ? AND status='active'
            """,
                (content, now(), run_id, sid),
            )
            if cursor.rowcount != 1:
                raise SessionError("No active turn for this note.")

    def checkpoint(
        self, view: ChatView, summary: str, tail: list[dict[str, Any]] | None = None
    ) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                "INSERT INTO compaction_checkpoints(session_id, covered_turn_ids_json, summary, "
                "tail_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    view.session_id,
                    json.dumps(view.turn_ids),
                    summary,
                    json.dumps(tail or []),
                    now(),
                ),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def read_checkpoint(self, view: ChatView) -> tuple[int, int, str, list[dict[str, Any]]] | None:
        ids = view.turn_ids
        with self._connection() as connection:
            for row in connection.execute(
                "SELECT * FROM compaction_checkpoints WHERE session_id=? ORDER BY id DESC",
                (view.session_id,),
            ):
                covered = json.loads(row["covered_turn_ids_json"])
                if covered and ids[: len(covered)] == covered:
                    return row["id"], len(covered), row["summary"], json.loads(row["tail_json"])
        return None

    def export(self, view: ChatView, previous_ids: list[str] | None = None) -> None:
        path = self.session_dir(view.session_id) / "thread.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)

        def write(file: Any, turns: list[Turn]) -> None:
            for turn in turns:
                for row in turn.messages:
                    record = {**row, "session_id": turn.session_id, "run_id": turn.run_id}
                    file.write(json.dumps(record, ensure_ascii=False) + "\n")

        signature = None
        if path.exists():
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
        if (
            signature is not None
            and signature == view.export_signature
            and previous_ids is not None
            and view.turn_ids[: len(previous_ids)] == previous_ids
        ):
            with path.open("a", encoding="utf-8", newline="\n") as file:
                write(file, view.turns[len(previous_ids) :])
        else:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=path.parent,
                delete=False,
            ) as file:
                temporary = Path(file.name)
            try:
                with temporary.open("w", encoding="utf-8", newline="\n") as file:
                    write(file, view.turns)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        stat = path.stat()
        view.export_signature = (stat.st_mtime_ns, stat.st_size)
