# 运行事件与追踪记录

每个 run 的 `events.jsonl` 由进程内事件总线写入，单行是一个 UTF-8 JSON 对象。

| 类型 | 含义 |
|---|---|
| `run.started`、`run.finished` | 运行边界、状态与错误原因 |
| `step.started`、`step.finished` | Agent 的一个执行步骤 |
| `llm.model_selected`、`llm.token`、`llm.usage` | 模型、流式片段和用量 |
| `tool.call_started`、`tool.call_finished`、`tool.call_failed` | 工具参数、结果和失败信息 |
| `permission.requested`、`permission.granted`、`permission.denied` | 审批请求和结果，超时时 decision 为 timeout |

会话及分支事件写入 `traces/trace.jsonl` 的 event 层。分支事件 `session.branched` 包含 session_id、parent_id 和 ts。追踪还保留 llm 层记录，旧 IPC 追踪可使用 trace 命令读取已存在的文件。

工具只在 read_file 或 list_dir 遇到 Windows 文件共享或锁定冲突时自动重试一次。此时 tool.call_failed 的 error_class 为 temporary_lock，attempt 从 1 递增到 2。写文件、保存笔记和 PowerShell 失败直接返回，操作可能已经产生部分结果。

memory.decision 记录候选的主题键、所属会话、运行、来源轮次和确认结果。persist 表示用户同意写入，最终记忆在该轮成功提交后才会进入 memory_revisions。temporary 表示仅当前任务使用，keep 表示保留已有规则。
