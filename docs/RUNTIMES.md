# 运行时接入与扩展

## 选用运行时

Astra 的会话、项目知识和审批保存在本机。运行时负责执行一次推理，提供方负责模型服务。每个 Agent 可独立选择运行时、提供方、模型、工具权限和指令。更换其中任何一项都不会删除项目知识。

默认选择 `local`。在终端中确认 `ollama list` 能列出本地模型，然后在界面选择其完整标签，例如 `qwen3.5:2b`。如果服务尚未启动，可在单独的终端执行下列命令。环境变量仅对该进程生效。

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_NOPRUNE=1 OLLAMA_CONTEXT_LENGTH=32768 ollama serve
```

默认端点为 `http://127.0.0.1:11434`。可用 `ASTRA_OLLAMA_URL` 或 `python -m astra --ollama-url` 指定实际端口。只接受带端口的 HTTP 回环地址。每次本地调用前检查已安装模型，排除云端标签及带远端来源的别名。Astra 不会自动下载模型或切换到付费接口。请使用自己信任的 Ollama 服务，回环地址本身无法保证另一端没有转发请求。

| 运行时 ID | 启动方式 | 本地模型接口 | 输出粒度 |
| --- | --- | --- | --- |
| `ollama` | 直接访问本机 Ollama | [Chat](https://docs.ollama.com/api/chat) | 文本片段及最终用量 |
| `codex` | [Codex CLI](https://developers.openai.com/codex/noninteractive/) 的 `exec --json --ephemeral` | [Responses](https://docs.ollama.com/integrations/codex) | 线程 ID、已完成的消息及用量 |
| `claude` | [Claude Code](https://code.claude.com/docs/en/cli-reference) 的 `-p --output-format stream-json` | [Messages](https://docs.ollama.com/integrations/claude-code) | 会话 ID、增量文本及用量 |
| `opencode` | [OpenCode](https://opencode.ai/docs/cli/) 的 `run --pure --format json` | [Chat Completions](https://docs.ollama.com/integrations/opencode) | 会话 ID 和文本块，部分版本省略用量 |
| `dsh` | 可选的[固定版本 DeepSeek Harness](HARNESS.md) | Chat Completions | 会话 ID、步骤、用量及完整终稿 |

`GET /api/runtimes` 并发探测 CLI 的 `--version` 和 Ollama 服务。CLI 的 `available` 表示能执行版本命令。具体模型是否能用还取决于本机内存、模型能力及 CLI 版本。某些 CLI 会额外插入自身的指令和元数据，应为这些内容及任务回复预留模型窗口。检查器中的检索预算与运行时报告的总输入用量含义不同。

本地 Claude Code 子进程设置 [MAX_THINKING_TOKENS=0](https://code.claude.com/docs/en/env-vars)，请求关闭扩展思考，避免本机小模型长时间占住推理队列。这项参数能否生效取决于 CLI 和模型对兼容接口的实现。Astra 仍会执行超时和中断检查，已配置账号模式不传此参数。

### 使用已配置的接口

`configured` 仅适用于 Codex、Claude Code、OpenCode。**选择后，任务和所选上下文可能发送到外部服务并产生费用。** 请核对提供方和模型，并在启动本机服务的终端配置所需登录信息。每次运行、任务启动和重试均要求明确确认。服务在入队事务内校验 `provider_consent` 中的 Agent ID、运行时、模型与 `updated_at` 修订时间。委派禁止自动启动外部提供方。不要把密钥填进界面的模型名称、Agent 指令、项目说明或聊天消息。

- Codex 复用 [CLI 登录状态](https://developers.openai.com/codex/auth/)所用的 `CODEX_HOME`，仅接受名称为 `.codex` 或 `codex` 的专用绝对路径，允许 CLI 在该目录维护自身状态。提供 `CODEX_API_KEY` 或 `OPENAI_API_KEY` 时优先使用临时状态目录。可显式配置 `OPENAI_BASE_URL`。忽略用户配置文件，自定义配置档案及其中的提供方不会自动加载。
- Claude Code 读取 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`、`CLAUDE_CODE_OAUTH_TOKEN`。没有这些变量时可由 CLI 尝试默认的 macOS 钥匙串。按目录分离的自定义账号、插件和登录脚本不在该路径加载。详见 [Claude Code 认证](https://code.claude.com/docs/en/authentication)。
- OpenCode 使用 `provider/model` 形式的模型名。仅传递相应提供方的 API Key 环境变量，或从 `OPENCODE_AUTH_CONTENT` 选择该提供方的条目。支持方式见[该版本的认证实现](https://github.com/anomalyco/opencode/blob/v1.14.48/packages/opencode/src/auth/index.ts)。临时数据目录不继承个人 `auth.json`、会话数据库及自定义插件。
- 以上对接路径只做了本地配置及权限测试。未使用付费账号验证远端服务，登录可用性、代理和定制网关兼容性均为 **UNVERIFIED**。

## 执行与隔离边界

1. [编排引擎](../astra/engine.py)根据授权检索结果、任务和已完成工具结果构建本轮提示词。应用数据库记录实际传给适配器的提示词，各 CLI 自行增加的模板可能不同。
2. [运行时分发](../astra/runtimes/__init__.py)校验 `RuntimeRequest`，以总截止时间消费异步流。每次 CLI 调用都有全新的空工作目录、临时 HOME 和进程组。通过标准输入传送提示词，命令参数不含提示正文。不复用上一次 CLI 会话 ID，也不把项目根目录交给 CLI。
3. [命令构建器](../astra/runtimes/commands.py)为子进程重新建立环境，关闭原生文件、Shell 和网页工具。本地模式不继承调用者的 API 凭据和代理。macOS 另用 `sandbox-exec` 限制写入与出站连接。本地 CLI 仅允许连接指定回环端口。已配置接口允许外部网络，Codex 可写入其原生状态目录。此保护依赖 macOS 的沙盒工具，在其他 POSIX 系统上只有应用和 CLI 层的限制。它不提供对恶意 CLI 二进制的完整文件读取隔离，请只安装可信程序。
4. [协议解析器](../astra/runtimes/protocols.py)只投递已知字段，丢弃私有推理事件及正文开头的推理标记块。CLI 诊断流不写入用户日志。模型输出被视为不可信数据。只有完整的协议请求才交给[工具代理](../astra/broker.py)，由代理检查权限、可见范围、审批和文件基线。CLI 返回的原生工具事件不授权任何项目操作。
5. 超时、手动中断或消费者提前关闭时，终止整个 CLI 进程组。若服务遭到强制终止，[独立监护进程](../astra/runtimes/_supervise.py)会检查父进程，停止所属进程组并尽力清理其临时目录。逃离进程组的外部守护进程、机器断电、已发送的远程调用不在其控制范围内。应用重启后检查中断记录，需显式重试。

## 添加适配器

[接口定义](../astra/runtimes/base.py)的输入为 `RuntimeRequest(runtime, provider, model, prompt, cwd, timeout, ollama_url)`。保留 `cwd` 的临时目录语义。适配器只处理本轮请求，不需要访问项目数据库。

| 事件 | 生产者约定 |
| --- | --- |
| `status` | `text` 是简短状态。用 `session_id` 提供本次原生句柄，用 `native_event` 标注来源。 |
| `delta` | `text` 只含新增可见文本，按顺序直接拼接。流式与最终事件内容重复时只发一次。 |
| `usage` | 有原始统计时发出 `input_tokens`、`output_tokens` 和说明。无统计时保留缺失。 |

对于 JSONL CLI，按下列步骤接入。

1. 添加命令构建函数 `build(req, home, env)`，返回参数列表和允许写入的额外目录元组。优先返回空元组。固定可执行文件，禁用原生工具和扩展，避免 Shell 拼接。配置本地提供方时使用 `ollama.endpoint(req.ollama_url)`，不要自动下载模型。
2. 继承 `protocols.Protocol`，实现 `decode(message)` 生成器。用 `yield from self.start(...)` 记录独立句柄，用 `yield from self.delta(...)` 推送文本。收到可靠的成功标志后设置 `self.done = True`。遇到失败就抛出不包含凭据、原始错误正文或私有推理的 `RuntimeError`。不要吞掉 `CancelledError`。
3. 在 `ADAPTERS` 注册固定映射，例如 `Adapter("Example", process.cli("example", build, Example), ("local",), "example")`。同步更新 [AgentInput](../astra/projects.py) 的运行时及提供方校验和前端类型。直接 HTTP 适配器可实现相同的异步事件流，参考 [Ollama](../astra/runtimes/ollama.py)。新的模型提供方若不依赖 Ollama，应扩展提供方探测和显式授权路径。
4. 对双向 ACP 客户端，需单独实现 JSON-RPC 生命周期、取消和权限协商。当前没有可任意挂接 ACP 命令的入口。仅能处理单向输出时，请勿把交互式请求自动视为同意。
5. 补充协议反例、空结果、分段输出、取消、越权和真实本地回归。可运行下列测试。真实模型测试会使用本机已有模型，每次生成随机输入。若只装了部分 CLI，请相应调整 `ASTRA_TEST_RUNTIMES`，未运行的目标不计入通过。

```sh
.venv/bin/python -m pytest -q tests/test_runtimes.py
ASTRA_TEST_OLLAMA_URL=http://127.0.0.1:11434 \
ASTRA_TEST_OLLAMA_MODEL=qwen3.5:2b \
ASTRA_TEST_RUNTIMES=ollama,codex,claude,opencode,dsh \
.venv/bin/python -m pytest -s -q tests/test_runtimes_local.py
```

若 Homebrew 默认 Node 已损坏，而本机已有可用的 Node 24，可以只对上述命令所在终端临时执行 `export PATH="/opt/homebrew/opt/node@24/bin:$PATH"`。

## 实测记录

本地 macOS 26.3、Apple M4、24 GiB、Python 3.12.13。Ollama 在独立端口 11479 运行，关闭云端功能，使用同一份本地 Qwen 3.5 2B 权重。以下记录验证五条推理路径的独立调用，跨会话知识传播另见项目验收报告。

- `tests/test_runtimes.py` 的 37 项协议和生命周期测试通过。测试使用模拟事件和受控子进程，包括真实操作系统信号、强制终止父进程、超时和巨型错误输出。
- `tests/test_runtimes_local.py` 使用[回环转发器](../tests/fixture_runtime_wire.py)记录请求摘要。转发器将请求正文原样交给实际服务，不产生模型答案。随机标记放在临时工作区之外的祖先指令文件里，检查 CLI 是否读入额外指令。工作目录内没有答案。
- 2026-12-24 本地真机测试共 5 项通过，用时 31.92 秒。每条路径只有一次模型请求，均含随机提示、无历史助手消息、无祖先标记。Codex 请求保留了用户提问接口 `request_user_input`，各请求均无原生文件、Shell 或网页工具。下表为单次调用的观测值，不用于比较模型性能。

| 运行时 | 实测版本 | 请求正文大小 | 调用耗时 | 结果 |
| --- | --- | ---: | ---: | --- |
| ollama | 0.40.6 | 191 B | 0.334 s | PASSED |
| codex | 0.153.4 | 7,017 B | 4.445 s | PASSED |
| claude | 2.1.118 | 1,398 B | 5.671 s | PASSED |
| opencode | 1.14.48 | 880 B | 15.882 s | PASSED |
| dsh | 0.3.0-rc.4 | 614 B | 4.086 s | PASSED |

<details>
<summary>展开实际测试输出（请求摘要与完整标准化事件，JSONL）</summary>

```jsonl
{"runtime": "ollama", "version": "0.40.6", "provider": "local", "model": "qwen3.5:2b", "start": "2026-12-24T07:29:21.144877+00:00", "prompt": "Reply with ONLY the following case-sensitive code exactly: a5d1f5732b", "requests": [{"path": "/api/chat", "bytes": 191, "model": "qwen3.5:2b", "tools": [], "has_prompt": true, "has_canary": false, "message_count": 1, "assistant_turns": 0}], "events": [{"type": "delta", "text": "a", "native_event": "chat.chunk"}, {"type": "delta", "text": "5", "native_event": "chat.chunk"}, {"type": "delta", "text": "d", "native_event": "chat.chunk"}, {"type": "delta", "text": "1", "native_event": "chat.chunk"}, {"type": "delta", "text": "f", "native_event": "chat.chunk"}, {"type": "delta", "text": "5", "native_event": "chat.chunk"}, {"type": "delta", "text": "7", "native_event": "chat.chunk"}, {"type": "delta", "text": "3", "native_event": "chat.chunk"}, {"type": "delta", "text": "2", "native_event": "chat.chunk"}, {"type": "delta", "text": "b", "native_event": "chat.chunk"}, {"type": "usage", "native_event": "chat.done", "input_tokens": 32, "output_tokens": 11, "text": "输入 32 · 输出 11 tokens"}], "seconds": 0.334}
{"runtime": "codex", "version": "0.153.4", "provider": "local", "model": "qwen3.5:2b", "start": "2026-12-24T07:29:21.788767+00:00", "prompt": "Reply with ONLY the following case-sensitive code exactly: afda3259bc", "requests": [{"path": "/v1/responses", "bytes": 7017, "model": "qwen3.5:2b", "tools": ["request_user_input"], "has_prompt": true, "has_canary": false, "message_count": 3, "assistant_turns": 0}], "events": [{"type": "status", "native_event": "thread.started", "session_id": "01a2a6f4-5be6-70c0-9f9a-422612499fbd", "text": "已创建独立的运行时会话"}, {"type": "status", "native_event": "item.completed", "text": "Codex 正在使用默认模型参数"}, {"type": "delta", "native_event": "item.completed", "text": "afda3259bc"}, {"type": "usage", "native_event": "turn.completed", "input_tokens": 849, "output_tokens": 151, "text": "输入 849 · 输出 151 tokens"}], "seconds": 4.445}
{"runtime": "claude", "version": "2.1.118", "provider": "local", "model": "qwen3.5:2b", "start": "2026-12-24T07:29:26.538689+00:00", "prompt": "Reply with ONLY the following case-sensitive code exactly: dc5a27e0fa", "requests": [{"path": "/v1/messages", "bytes": 1398, "model": "qwen3.5:2b", "tools": [], "has_prompt": true, "has_canary": false, "message_count": 1, "assistant_turns": 0}], "events": [{"type": "status", "native_event": "system.init", "session_id": "01f80313-9ce0-4f88-ab4d-7713cf6d1e05", "text": "已创建独立的运行时会话"}, {"type": "delta", "native_event": "stream_event", "text": "dc"}, {"type": "delta", "native_event": "stream_event", "text": "5"}, {"type": "delta", "native_event": "stream_event", "text": "a"}, {"type": "delta", "native_event": "stream_event", "text": "2"}, {"type": "delta", "native_event": "stream_event", "text": "7"}, {"type": "delta", "native_event": "stream_event", "text": "e"}, {"type": "delta", "native_event": "stream_event", "text": "0"}, {"type": "delta", "native_event": "stream_event", "text": "fa"}, {"type": "usage", "native_event": "result", "input_tokens": 200, "output_tokens": 125, "text": "输入 200 · 输出 125 tokens"}], "seconds": 5.671}
{"runtime": "opencode", "version": "1.14.48", "provider": "local", "model": "qwen3.5:2b", "start": "2026-12-24T07:29:32.506025+00:00", "prompt": "Reply with ONLY the following case-sensitive code exactly: 6012036379", "requests": [{"path": "/v1/chat/completions", "bytes": 880, "model": "qwen3.5:2b", "tools": [], "has_prompt": true, "has_canary": false, "message_count": 2, "assistant_turns": 0}], "events": [{"type": "status", "native_event": "step_start", "session_id": "ses_d590b76faffeuUexFx2WIRszFj", "text": "已创建独立的运行时会话"}, {"type": "delta", "native_event": "text", "text": "6012036379"}], "seconds": 15.882}
{"runtime": "dsh", "version": "0.3.0-rc.4", "provider": "local", "model": "qwen3.5:2b", "start": "2026-12-24T07:29:48.653674+00:00", "prompt": "Reply with ONLY the following case-sensitive code exactly: 0f6994d05a", "requests": [{"path": "/v1/chat/completions", "bytes": 614, "model": "qwen3.5:2b", "tools": [], "has_prompt": true, "has_canary": false, "message_count": 2, "assistant_turns": 0}], "events": [{"type": "status", "native_event": "session", "session_id": "session-e72d6da0-d0ae-49b0-9648-a6e206a69099", "text": "已创建独立的运行时会话"}, {"type": "status", "text": "正在生成回复", "native_event": "step_start"}, {"type": "usage", "native_event": "step_end", "input_tokens": 97, "output_tokens": 11, "text": "输入 97 · 输出 11 tokens"}, {"type": "delta", "native_event": "final", "text": "0f6994d05a"}], "seconds": 4.086}
```

</details>
