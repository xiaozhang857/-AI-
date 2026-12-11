# Windows 运维手册

## 运行

在项目根目录中运行 `uv run kama chat`。CLI 在当前终端执行。按 `/exit` 正常退出，运行过程中可用 Ctrl+C 取消。程序调用 shell 工具时使用 Windows PowerShell，文件工具使用当前工作目录内的相对路径。

```powershell
uv run kama --version
uv run kama chat
uv run kama chat --resume <session-id>
uv run kama run --goal "列出当前目录"
uv run kama trace
uv run kama trace --layer event
```

## 数据文件

| 相对项目根的路径 | 内容 |
|---|---|
| `.kama/data/sessions.sqlite3` | 会话树、模型历史、笔记和压缩检查点 |
| `.kama/data/sessions/<session-id>/thread.jsonl` | 当前会话上次进入或写入时的可读历史 |
| `.kama/data/sessions/<session-id>/runs/<run-id>/events.jsonl` | 运行、流式模型输出、工具调用与权限审批 |
| `.kama/data/logs/kama.log` | CLI 运行日志 |
| `.kama/data/traces/trace.jsonl` | 模型调用和应用事件追踪 |
| `.kama/data/policy.toml` | 用户明确选择的持久授权 |

祖先更新在子节点下次进入时加入对话视图。若 SQLite 提交成功后导出被中断，下次进入会话时会重新导出。运行被中断时，数据库中的未完成轮次以及运行事件可用于排查。新会话上下文采用完整轮次。

## 配置

配置优先级从低到高为内置默认值、`.kama/config.toml`、当前项目的 `.env`、进程环境变量。`KAMA_CONFIG` 可覆盖 TOML 路径，配置文件缺失时使用默认值。

- 模型使用 `ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL`、`KAMA_LLM_DEFAULT_MODEL`。
- 审批超时使用 `KAMA_PERMISSION_TIMEOUT_S`，默认 60 秒。
- 日志使用 `KAMA_LOG_LEVEL` 和 `KAMA_LOG_FILE`，空路径只记录到 stderr。
- 追踪使用 `KAMA_TRACE_ENABLED`、`KAMA_TRACE_FILE` 和 `KAMA_TRACE_INCLUDE_LLM_PAYLOAD`。
- 上下文预算使用 `KAMA_COMPACT_THRESHOLD`、`KAMA_COMPACT_TOOL_LIMIT`、`KAMA_COMPACT_TOOL_KEEP`。

开发测试可运行 `uv run pytest -q`。测试使用本地模拟模型。旧 WSL 历史仍位于原 Ubuntu 用户的 `~/.kama`。
