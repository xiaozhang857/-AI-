from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from kama_claude.core.tools.base import BaseTool, ToolResult

_MAX_OUTPUT_BYTES = 64 * 1024
_DEFAULT_TIMEOUT = 60
_UTF8 = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "


class PowerShellParams(BaseModel):
    model_config = ConfigDict(extra="ignore")
    command: str
    timeout: int = Field(default=_DEFAULT_TIMEOUT, ge=1, le=120)


class PowerShellTool(BaseTool):
    params_model = PowerShellParams
    name = "powershell"
    description = (
        "Run a non-interactive Windows PowerShell command in the current project directory. "
        "Use PowerShell syntax and quote paths containing spaces. Output is limited to 64 KB."
    )
    input_schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Windows PowerShell command."},
            "timeout": {"type": "integer", "description": "Timeout in seconds, from 1 to 120."},
        },
        "required": ["command"],
    }

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        parsed = PowerShellParams.model_validate(params)
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        executable = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        process = await asyncio.create_subprocess_exec(
            str(executable),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            _UTF8 + parsed.command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(process.communicate(), parsed.timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if process.returncode is None:
                killer = await asyncio.create_subprocess_exec(
                    str(system / "taskkill.exe"),
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.communicate()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return ToolResult(f"PowerShell timed out after {parsed.timeout}s", True, "timeout")

        text = output[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
        if len(output) > _MAX_OUTPUT_BYTES:
            text += "\n[truncated]"
        if process.returncode:
            return ToolResult(f"[exit {process.returncode}]\n{text}", True, "runtime_error")
        return ToolResult(text or "[no output]")
