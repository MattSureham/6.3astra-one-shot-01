# DeepSeek Harness 本地接入

在 Astra 中选择 **DeepSeek Harness**，可以通过官方无界面 CLI 驱动已安装的本地模型。运行时 ID 是 `dsh`，提供方为 `local`，实际推理由本机 Ollama 完成。这个路径不需要 DeepSeek 账号，未接入托管模型服务。

## 安装与运行

CLI 属于可选依赖。上游仍在开发预览中，插件名称和默认权限可能调整，因此单独锁定了 [@deepseek-ai/dsh 0.3.0-rc.4](https://www.npmjs.com/package/@deepseek-ai/dsh/v/0.3.0-rc.4)。请使用符合 `^24.22.3 || >=26.13.1` 的 Node.js，在仓库根目录运行以下命令。

```sh
node --version
npm ci --prefix integrations/dsh --ignore-scripts --no-audit --no-fund
integrations/dsh/node_modules/.bin/dsh --version
```

实测安装依赖约 750 MiB。使用单独的 [npm 锁文件](../integrations/dsh/package-lock.json)，不依赖全局 `dsh`。仅支持此版本组合。更新时需要重新核对插件和协议，再重跑隔离测试。缺少这套可选依赖时，其余运行时仍可用。

按[运行时指南](RUNTIMES.md)启动本地 Ollama 和 Astra。选择本地已有的完整模型标签，例如 `qwen3.5:9b`。本次配置向 CLI 声明 32,768 的上下文窗口与 8,192 的最大输出，实际容量取决于模型及 Ollama 启动参数。Astra 的检索预算仅覆盖选中的项目上下文，指令、工具结果和输出也需要占用模型窗口。

## 协议与权限边界

[适配器](../astra/runtimes/harness.py)使用 [headless 模式](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/bundle/headless/README.md)，通过标准输入交付提示词。每次调用使用空工作目录、独立的 HOME 与 DSH_HOME，退出后清理。不会加载个人登录状态、项目指令文件、其他 CLI 会话或全局配置。

- 在临时目录中构造 [Cordis 配置覆盖层](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/apps/cli/reference/README.md#profile-boot)。关闭会话上传、遥测、凭据、自动指令、网络工具与原生子 Agent。只给 [pi-ai 路由](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/llm/llm-pi-ai/README.md)提供本机的 OpenAI 兼容端点。API Key 位置使用本地占位值。
- 原生权限采用 `read-only` 与 `--approval-policy never`，需要审批的原生调用会被拒绝。[原生工具注册表](https://github.com/deepseek-ai/deepseek-harness/blob/e018ed8b99eca2bef24dcd5299146e4e9ab002c4/packages/core/tool-registry-native/src/index.ts)使用空许可列表。模型通过 Astra 的 JSON 协议请求工具，文件操作依然经过 Astra 权限和审批检查。macOS 上还通过进程沙盒限制写入与网络连接。
- CLI 默认会在用户请求后追加包含临时目录和文件策略的用户角色消息。适配器关闭这条附带消息，保留执行策略。实测简单请求只含系统消息与用户消息，避免向模型提供无用的机器路径。
- 只接收同一会话内成功结束的 `final.text`，忽略中间的思考事件和可能被裁剪的 `text`。以步骤事件展示生成状态，运行时提供用量时单独记录。CLI 每次提交完整答案，正文不会逐字出现。会话切换、原生工具调用、异常退出和缺少结束标记均按失败处理。

## 复现实测

在仓库根目录运行以下命令。把端口和模型标签改为本机已有配置，脚本不会下载模型。

```sh
ASTRA_TEST_RUNTIMES=dsh \
ASTRA_TEST_OLLAMA_URL=http://127.0.0.1:11434 \
ASTRA_TEST_OLLAMA_MODEL=qwen3.5:9b \
.venv/bin/python -m pytest -s -q tests/test_harness.py tests/test_runtimes_local.py
```

[专项测试](../tests/test_harness.py)包含 9 个模拟协议与配置测试、2 个需显式启用的真机测试。命令还执行 1 个[真实 CLI 通用测试](../tests/test_runtimes_local.py)。三个真机测试合用 5 次或更多独立 CLI 调用。

1. 每次生成新的随机字符串，通过[回环转发器](../tests/fixture_runtime_wire.py)观察发给 Ollama 的请求，检查模型、原生工具、会话标识、请求内容和是否携带上次答案。转发器不生成模型回复。
2. 动态检索测试先让真实编排引擎完成空白上下文快照，暂时占用推理槽。此时才生成新的随机值，由用户在另一个会话留下证据。放开槽后，模型需主动调用 `search`，再依据工具结果给出精确答案。首次提示不含该值，工作区访问设为 `none`。检查查询、来源、跨会话标识、后续提示正文、原生会话 ID 以及实际回复。
3. 通用测试在空工作目录的上级目录写入随机指令标记。模型请求不得带有该标记。普通命令通过后，项目级 A–J 验收仍需单独执行。

## 本次结果

2026-12-24 在 macOS 26.3、Apple M4、24 GiB 内存、Node.js 24.22.3、Ollama 0.40.6（回环端口 11479，禁用云端）上验证。以下耗时包含单元测试、CLI 探测及推理，不代表单次请求延迟。

| 最终配置 | 结果 | 总耗时 | 主动检索 |
| --- | --- | --- | --- |
| qwen3.5:9b | PASSED，9 项单元测试、3 项真机测试 | 14.40 秒 | 先搜索，后精确回复，两次独立 CLI 调用 |
| qwen3.5:2b | PASSED，9 项单元测试、3 项真机测试 | 9.63 秒 | 先搜索，后精确回复，两次独立 CLI 调用 |

[真机原始记录](../evidence/harness/engine.jsonl)每行保存一条测试打印的 JSON（`observation`），外层标明配置阶段、模型、测试名和该轮 pytest 汇总。`phase=final` 是最终两组。引擎记录中 `run.calls` 保存实际提示与输出，`run.context.tool_context` 保存检索结果，`run.events` 保存原生会话标识。记录仅使用本次生成的测试材料，不含 CLI 内部思考事件、凭据或个人对话。

早期配置有两次 FAILED。2B 在初始快照为空时描述了搜索意图，未调用工具。补充空快照下工具依然可用的说明后，2B 通过。9B 的检索已通过，但单独的随机串测试中有一次把答案包装成 JSON。随后在运行时指令中明确普通回复按用户要求输出，保持原有精确匹配断言。小样本实测不能保证模型始终遵守格式。引擎的 `completed` 表示执行结束，内容是否正确由独立断言判断。
