from pathlib import Path

import pytest

from kama_claude.core.session.model import Session
from kama_claude.core.session.store import SessionError, SessionStore, now


def _session(sid: str, parent: str | None = None) -> Session:
    return Session(sid, "chat", "active", "", now(), now(), parent_id=parent)


def test_session_branch_snapshot_and_recovery(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    for sid, parent in [
        ("root", None),
        ("child", "root"),
        ("sibling", "root"),
        ("grandchild", "child"),
    ]:
        store.create(_session(sid, parent))
    root = store.load_chat_view("root")
    store.begin(root, "r1", "root", None)
    store.append_note("root", "inherited note", "r1")
    store.finish("root", "r1", [])
    child = store.load_chat_view("child")
    store.begin(child, "r2", "child", None)
    store.finish("child", "r2", [])
    store.begin(root, "r3", "late root", None)
    store.finish("root", "r3", [])
    store.refresh_local(child)
    assert child.turn_ids == ["r1", "r2"]
    assert "inherited note" in child.notes()
    assert store.load_chat_view("grandchild").turn_ids == ["r1", "r2", "r3"]
    assert store.load_chat_view("sibling").turn_ids == ["r1", "r3"]
    with store.lock("child"):
        with pytest.raises(SessionError, match="busy"):
            with store.lock("child"):
                pass
        store.begin(child, "crash", "interrupted", None)
    with store.lock("child"):
        store.recover("child")
        store.begin(child, "r4", "recover", None)
        store.finish("child", "r4", [])
    assert store.load_chat_view("child").turn_ids == ["r1", "r2", "r3", "r4"]
