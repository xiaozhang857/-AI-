from __future__ import annotations

import argparse
import asyncio
import sys

from kama_claude.cli.commands.chat import chat
from kama_claude.cli.commands.run import run
from kama_claude.cli.commands.trace import cmd_trace
from kama_claude.cli.commands.version import cmd_version
from kama_claude.core.config import get_config
from kama_claude.core.logging_setup import setup_logging
from kama_claude.core.session.store import SessionError


def main() -> None:
    parser = argparse.ArgumentParser(prog="kama", description="终端 AI 助手")
    parser.add_argument("--version", action="store_true")
    subparsers = parser.add_subparsers(dest="command")

    chat_parser = subparsers.add_parser("chat", help="Start or resume a local chat")
    chat_parser.add_argument("--resume", metavar="SESSION_ID")
    run_parser = subparsers.add_parser("run", help="Run a single goal locally")
    run_parser.add_argument("--goal", required=True)
    trace_parser = subparsers.add_parser("trace", help="View the trace log")
    trace_parser.add_argument("run_id", nargs="?")
    trace_parser.add_argument("--layer", choices=["ipc", "event", "llm"])
    trace_parser.add_argument("--direction")
    trace_parser.add_argument("--raw", action="store_true")
    trace_parser.add_argument("--follow", "-f", action="store_true")
    args = parser.parse_args()

    if args.version:
        cmd_version()
        return
    if args.command is None:
        parser.print_help()
        return

    config = get_config()
    setup_logging(config)
    try:
        if args.command == "chat":
            sys.exit(asyncio.run(chat(config, args.resume)))
        if args.command == "run":
            sys.exit(asyncio.run(run(args.goal, config)))
        cmd_trace(
            args.run_id,
            config,
            layer=args.layer,
            direction=args.direction,
            raw=args.raw,
            follow=args.follow,
        )
    except KeyboardInterrupt:
        sys.exit(130)
    except (SessionError, UnicodeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
