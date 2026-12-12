# 终端 AI 助手

一个运行在原生 Windows 终端里的本地 Agent。你可以流式聊天、读取项目文件、按权限策略写入文件或执行 PowerShell 命令，并从同一段对话创建多个分支。

- **单进程运行**。在 PowerShell 中启动 `kama chat` 即可，无需启动守护进程。
- **会话可分支和续聊**。子分支继承祖先历史，各自保存新增消息。重新进入分支时刷新祖先历史。
- **工具审批可追踪**。写文件或执行 PowerShell 前，按权限策略向用户确认。每轮保留模型、工具和审批事件。

## 快速开始

需要 Windows、Windows PowerShell 和 Python 3.12。uv 可以安装项目所需的 Python 版本。 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/)

在项目目录打开 PowerShell：

```powershell
uv sync --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

模板默认选择 **DeepSeek 的 Anthropic 兼容接口**。在 `.env` 的 `ANTHROPIC_API_KEY` 填入 DeepSeek 平台签发的 API 密钥。使用 Anthropic 时，改填 Anthropic 密钥，删除 DeepSeek 的 `ANTHROPIC_BASE_URL` 配置，并将 `KAMA_LLM_DEFAULT_MODEL` 设为账号可用的 Claude 模型。

```powershell
uv run kama chat
```

已有会话时，启动菜单按列表展示 session ID 和首条提问。输入编号或完整 ID 继续，输入 `0` 新建。第一次运行会直接创建会话。

## 使用示例

在聊天中输入「请创建 `workspace/demo.py`，写入 `print("hello")`」。出现审批提示后核对目标路径，输入 `y` 允许本次执行。其余选项为 `n`（拒绝本次）、`a`（始终允许该工具）、`d`（始终拒绝该工具）。

```powershell
uv run kama run --goal "列出当前目录的文件"
uv run kama --version
uv run kama trace --layer event
```

### 会话分支

| 命令 | 操作 |
|---|---|
| `/fork [名称]` | 从当前会话创建并进入子分支 |
| `/tree` | 查看当前会话树 |
| `/switch <id>` | 切换到指定会话 |
| `/history` | 查看当前分支可见的历史 |
| `/compact [目标]` | 压缩供后续模型调用使用的上下文 |
| `/exit` | 结束聊天 |
| `uv run kama chat --resume <id>` | 在 PowerShell 中直接续聊指定会话 |

进入分支时，助手读取自己和所有祖先已经提交的对话。停留期间固定祖先历史，当前节点的新消息继续追加。子分支之间的独有消息彼此隔离。进程中断后可以恢复到最近的完整轮次；已经执行的文件操作需要根据磁盘现状继续处理。

## 项目结构

| 路径 | 职责 |
|---|---|
| `src/kama_claude/cli/` | 聊天、会话选择、终端审批和日志查询 |
| `src/kama_claude/core/session/` | SQLite 会话树、分支读取与轮次持久化 |
| `src/kama_claude/core/tools/` | 工具注册、参数校验和本地执行 |
| `src/kama_claude/core/permissions/` | 工具权限策略与审批反馈 |
| `src/kama_claude/core/llm/` | 模型接入与流式响应 |
| `tests/` | 单元测试与原生 Windows 集成测试 |

## 本地数据与隐私

默认数据目录是项目下的 `.kama/data/`。

| 文件 | 内容 |
|---|---|
| `sessions.sqlite3` | 会话树、原始消息、笔记与压缩检查点 |
| `sessions/<id>/thread.jsonl` | 会话历史导出 |
| `sessions/<id>/runs/<run-id>/events.jsonl` | 每轮运行的模型、工具与审批事件 |
| `logs/kama.log`、`traces/trace.jsonl` | 程序日志和模型调用追踪 |

`.env`、`.kama/`、`workspace/` 和内部实施计划默认由 Git 忽略。模型请求会发给配置的服务，工具返回的文件内容也可能作为上下文发给该服务。专用文件工具要求使用工作目录内的相对路径。读取通常无需逐次审批，Git 忽略规则仅约束提交。获批的 PowerShell 命令按当前 Windows 用户权限执行。

模板关闭了模型请求和响应的完整追踪，但运行事件仍可能包含对话、文件内容和命令参数。自行指定日志路径时，提交前检查这些输出是否被 Git 忽略；分享日志或截屏前先脱敏。

## 开发与文档

在原生 Windows PowerShell 中运行测试。集成测试使用模拟模型验证会话、审批和文件操作。

```powershell
uv sync --locked
uv run pytest -q
```

更多启动、配置和排查说明见 [运维手册](RUNBOOK.md) 和 [事件记录说明](EVENTS.md)。

## 许可证

本项目基于 KamaClaude 重构，保留原项目的版权声明和 MIT 许可证。 [上游项目](https://github.com/youngyangyang04/KamaClaude) · [LICENSE](LICENSE)

## 长期记忆

Agent 可通过 note_save 提交主题键、规则正文以及完整用户原话。已存在的同一规则会去重，新键和不同值需在终端确认。提示会列出旧规则、候选和依据。选择保存后，长期记忆随成功轮次写入 SQLite 的 memory_revisions 表。没有确认、确认超时或本轮失败均不会保存候选。

- /memory 查看当前生效的规则、所属分支和来源。
- /memory show <key> 查看该键的可见版本历史。
- /memory legacy 查看旧笔记。旧笔记保留在数据库中，默认不自动注入模型。
- /memory end-task 清除当前任务的临时记忆。切换或退出会话也会清除临时记忆。
