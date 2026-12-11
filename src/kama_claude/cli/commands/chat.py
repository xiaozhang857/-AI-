from __future__ import annotations

import asyncio
import msvcrt
import sys
import threading
from contextlib import suppress
from typing import Any

from pydantic import BaseModel

from kama_claude.core.config import KamaConfig
from kama_claude.core.llm.base import LLMProvider
from kama_claude.core.permissions.manager import PermissionManager
from kama_claude.core.runtime import open_runtime
from kama_claude.core.session.model import Session
from kama_claude.core.session.store import SessionError, SessionStore

_DECISIONS = {"y": "allow_once", "a": "always_allow", "n": "deny_once", "d": "always_deny"}


class Terminal:
    def __init__(self) -> None:
        self.permissions: PermissionManager | None = None
        self.approval: asyncio.Task[None] | None = None
        self._pending_input: asyncio.Future[str] | None = None
        self._inline = False

    def newline(self) -> None:
        if self._inline:
            print()
            self._inline = False

    async def handle(self, event: BaseModel) -> None:
        data = event.model_dump()
        event_type = data["type"]
        if event_type == "llm.token":
            print(data["token"], end="", flush=True)
            self._inline = True
        elif event_type == "tool.call_started":
            self.newline()
            print(f"[tool] {data['tool_name']}", flush=True)
        elif event_type == "permission.requested":
            self.newline()
            print(f"[permission] {data['tool_name']}  {data['param_preview']}", flush=True)
            self.approval = asyncio.create_task(self._approve(data))
        elif event_type in {"permission.denied", "permission.granted", "run.finished"}:
            await self.stop_approval()
            self.newline()
            if event_type == "permission.denied" and data["decision"] == "timeout":
                print("[permission] request timed out", flush=True)

    async def _approve(self, data: dict[str, Any]) -> None:
        assert self.permissions is not None
        while True:
            try:
                answer = await self._read_approval()
            except EOFError:
                answer = "n"
            decision = _DECISIONS.get(answer.strip().lower())
            if decision is not None:
                self.permissions.respond(data["tool_use_id"], decision)
                return
            print("Enter y, a, n, or d.", flush=True)

    async def _read_approval(self) -> str:
        prompt = "[approval] y=allow once, a=always allow, n=deny once, d=always deny: "
        if not sys.stdin.isatty():
            line = await self._read_piped(prompt)
            if not line:
                raise EOFError
            return line
        print(prompt, end="", flush=True)
        chars: list[str] = []
        try:
            while True:
                if not msvcrt.kbhit():
                    await asyncio.sleep(0.05)
                    continue
                char = msvcrt.getwch()
                if char in {"\r", "\n"}:
                    return "".join(chars)
                if char in {"\x00", "\xe0"}:
                    msvcrt.getwch()
                elif char in {"\x1a", "\x04"}:
                    raise EOFError
                elif char == "\b" and chars:
                    chars.pop()
                    print("\b \b", end="", flush=True)
                elif char.isprintable():
                    chars.append(char)
                    print(char, end="", flush=True)
        finally:
            print(flush=True)

    async def _discard_pending_input(self) -> None:
        if self._pending_input is not None:
            await asyncio.shield(self._pending_input)
            self._pending_input = None

    async def _read_piped(self, prompt: str) -> str:
        await self._discard_pending_input()
        print(prompt, end="", flush=True)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        self._pending_input = future

        def read() -> None:
            try:
                result = sys.stdin.readline()
            except (OSError, UnicodeError):
                result = ""
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(future.set_result, result)

        threading.Thread(target=read, daemon=True).start()
        result = await asyncio.shield(future)
        self._pending_input = None
        return result

    async def read_message(self) -> str:
        await self._discard_pending_input()
        return input("> ")

    async def stop_approval(self) -> None:
        if self.approval is not None:
            self.approval.cancel()
            with suppress(asyncio.CancelledError):
                await self.approval
            self.approval = None


def _show_tree(sessions: list[Session], active_id: str) -> None:
    children: dict[str | None, list[Session]] = {}
    for session in sessions:
        children.setdefault(session.parent_id, []).append(session)
    stack = [(session, 0) for session in reversed(children.get(None, []))]
    while stack:
        session, depth = stack.pop()
        active = " *" if session.id == active_id else ""
        print(f"{'  ' * depth}{session.id} {session.title}{active}")
        stack.extend((child, depth + 1) for child in reversed(children.get(session.id, [])))


def _select_session(store: SessionStore) -> str | None:
    choices = store.list_chats()
    if not choices:
        return None

    print("选择会话")
    print("  0. 创建新会话")
    session_ids = {sid for sid, _ in choices}
    numbers: dict[str, str] = {}
    for number, (sid, question) in enumerate(choices, start=1):
        numbers[str(number)] = sid
        display = "".join(char if char.isprintable() else " " for char in question).strip()
        print(f"  {number}. {sid}  {display or '（暂无提问）'}")

    while True:
        selected = input("输入编号或 session ID（0 为新建）: ").strip()
        if selected == "0":
            return None
        if selected in session_ids:
            return selected
        if selected in numbers:
            return numbers[selected]
        print("无效选择，请输入列表中的编号或 session ID。")


async def chat(
    config: KamaConfig, resume: str | None = None, *, provider: LLMProvider | None = None
) -> int:
    terminal = Terminal()
    async with open_runtime(config, terminal.handle, provider=provider) as (sessions, permissions):
        terminal.permissions = permissions
        try:
            selected = resume if resume is not None else _select_session(sessions.store)
        except EOFError:
            return 0
        sid = selected or (await sessions.create("chat")).id
        view = sessions.enter(sid)
        print(f"[session: {sid}]  /fork  /tree  /switch  /history  /compact  /exit")
        print(f"[data: {sessions.store.root}]")
        try:
            while True:
                try:
                    line = (await terminal.read_message()).strip()
                except EOFError:
                    break
                if not line:
                    continue
                try:
                    line.encode("utf-8")
                except UnicodeEncodeError:
                    print("error: input is not valid UTF-8. Re-enter the message.", file=sys.stderr)
                    continue
                command, _, argument = line.partition(" ")
                argument = argument.strip()
                try:
                    if command == "/exit":
                        break
                    if command == "/fork":
                        branch = await sessions.create("chat", argument, parent_id=view.session_id)
                        view = sessions.enter(branch.id)
                        print(f"[session: {view.session_id}]")
                    elif command == "/switch":
                        view = sessions.enter(argument)
                        print(f"[session: {view.session_id}]")
                    elif command == "/tree":
                        _show_tree(sessions.store.tree(view.session_id), view.session_id)
                    elif command == "/history":
                        for turn in view.turns:
                            for row in turn.messages:
                                print(
                                    f"[{turn.session_id}/{turn.run_id}] {row['role']}: "
                                    f"{row['content']}"
                                )
                    elif command == "/compact":
                        await sessions.compact(view, argument)
                        print("[context compacted]")
                    else:
                        result = await sessions.send_message(view, line)
                        terminal.newline()
                        if result.status != "success":
                            print(f"error: {result.reason}", file=sys.stderr)
                except SessionError as exc:
                    print(f"error: {exc}", file=sys.stderr)
        finally:
            await terminal.stop_approval()
            with suppress(SessionError):
                await sessions.close(view.session_id)
    return 0
