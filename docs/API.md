# 本机 API 与事件

默认入口是 `http://127.0.0.1:4783/api`，运行时的[完整 OpenAPI](http://127.0.0.1:4783/api/schema)给出请求模型、查询参数和必填项。路由定义在 [app.py](../astra/app.py)，请求结构在 [http_models.py](../astra/http_models.py) 和 [projects.py](../astra/projects.py)。

**信任边界**　接口代表本机所有者，允许读取所有角色和原始执行记录。Agent 调用的是独立的权限代理。不要向 Agent 提供所有者 API、在网络上暴露端口或把带私人内容的响应发往外部服务。服务检查 Host、Origin 和浏览器的同源标志。写请求必须带 `X-Astra: 1`。该标记用于防止意外的跨站请求，本机程序可以自行设置。JSON 使用 UTF-8。请让本地客户端绕过环境中的 HTTP 代理。

## 无模型演练

在仓库根目录执行以下命令。示例创建一个临时工作台，使用随机批次号演示修正、预览与来源追溯。退出时只清理此次新建的临时目录。不会连接模型或访问日常项目。

```sh
./start --build-only
.venv/bin/python -m scripts.api_example
```

[可执行示例](../scripts/api_example.py)在同一空会话中预览两次。输出包含修订前后的随机值、预算与版本链。旧版本为 `superseded`，当前版本为 `active`。当前版本的 `sources[].item_id` 指向上一版，`note` 记录修改原因。两次预览均不会新增对话。示例使用 [scripts.live.Client](../scripts/live.py) 发送实际 HTTP 请求，可复用其 `call`、`wait` 和 `project` 方法。

## 启动一次真实本地调用

先用 `./start` 开启工作台。以下前两个请求只读。后面的 Python 示例会在当前库建立新项目并使用已安装的本地模型。将模型名换成运行时列表中的标签。

```sh
curl --noproxy '*' -fsS http://127.0.0.1:4783/api/health
curl --noproxy '*' -fsS http://127.0.0.1:4783/api/runtimes
```

```python
from scripts.live import Client

c = Client("http://127.0.0.1:4783")
try:
    p = c.project("海灯档案")
    writer = p.agent("澄", "qwen3.5:9b", role="叙事编辑", access="none", budget=1200)
    session = p.session(writer, "初稿")
    p.remember("信号约定", "西塔亮两次，随后东塔亮一次。", kind="decision", pinned=True)
    question = "根据既定信号约定，写一段不超过四十字的夜景。"
    packet = p.call("/preview", {"session_id": session["id"], "query": question})
    print(packet["used"], [item["title"] for item in packet["items"]])
    queued = p.queue(session, question)
    print(p.id, queued["id"], flush=True)
    trace = c.wait(p, queued["id"], timeout=660)
    print(trace["state"], trace["error"])
    if trace["state"] == "completed":
        print(trace["calls"][-1]["output"])
finally:
    c.close()
```

`/preview` 对指定 Session 做当下的权限和预算检查。排队期间可能有其他成员改动项目。运行详情的 `context`、`calls[].prompt` 和 `calls[].usage.astra` 分别给出实际初始包、每次调用文本和估算明细，真实证据以运行详情为准。

## 路由速查

创建和列出项目用 `POST /api/projects` 和 `GET /api/projects`。可传 `{"name":"项目名","root":"/absolute/path","description":"目标"}`，省略 `root` 时分配空目录。以下路径统一加前缀 `/api/projects/{pid}`，花括号代表服务返回的 ID。所有 ID 在项目边界内校验。记忆路径参数使用记录 ID，内容中的 `key` 是可读标题。

| 请求 | 输入和行为 |
| --- | --- |
| `GET /state` | 项目、成员、会话、概要、待办和待审批等状态。大项目可用 `compact=true`。 |
| `POST /agents`、`PUT /agents/{aid}` | 成员配置。更新传完整配置。常用字段为 `name, role, instructions, runtime, provider, model, access, budget, orchestrator`。文件权限有 `none, read, review`。 |
| `POST /sessions`、`GET /sessions/{sid}` | 创建传 `agent_id, title, private`。时间线使用 `before` 序号和 `limit` 向前翻页。 |
| `POST /sessions/{sid}/archive` | `{"archived":true}` 归档，传 false 恢复。Agent 和项目也有各自归档接口。 |
| `POST /sessions/{sid}/runs` | 传 `text` 和可选 `task_id`。返回入队的执行，异步产生输出。失败或中断后可用 `{"retry_of":"运行 ID"}` 发起新执行。 |
| `GET /runs/{rid}`、`POST /runs/{rid}/stop` | 查询完整轨迹或中断运行。每个会话一次只有一个活跃执行。已提交的工具操作会留下凭据。 |
| `GET /approvals/{id}`、`POST /approvals/{id}` | 检查差异和原文件指纹后显式传 `{"approve":true}` 或 false。提交时再验证文件，必须检查响应状态。 |
| `POST /tasks`、`PATCH /tasks/{id}` | 创建传 `title, text, agent_id`，可附 `parent_id, session_id, private, deliverable, start`。更新状态用 `open, done, cancelled`，可传 `reassign`。 |
| `POST /messages` | 以所有者身份安排 `sender` 到 `recipient` 的消息，二者均为成员 ID，`text` 为内容。 |
| `GET /memory`、`GET /memory/{id}` | 列表可选 `state=current, history, all` 等、`q, offset, limit`。详情按新到旧列出同键各版、修改原因和来源。 |
| `POST /memory` | 传 `key, text, kind, category, audience, pinned` 等。修订需带 `expected_id, reason`，可关联 `source_id`。检查 `outcome` 的 `saved, duplicate, conflict`。冲突要查看两版并显式解决。 |
| `POST /memory/{id}/revoke` | 传 `reason`。保留历史，相关失效证据不再被当作有效上下文。 |
| `GET /search`、`GET /sources/{id}` | 所有者历史搜索按 `q, agent_id, session_id, task_id, item_type, after, before, include_history, limit, offset` 过滤。来源返回 `item, session, parents, origin`。 |
| `POST /preview` | 传 `session_id, query`，可指定 `task_id, budget`。只返回在此上下文中可用的记录。 |
| `POST /imports` | `filename, format, data, audience, preview`。先预览，再显式设置 `preview=false` 导入选定内容，详见[格式说明](FILES-IMPORT.md)。 |
| `GET /files`、`POST /refresh` | 获取工作区目录或文本、刷新工作区概况。所有者直接检查文件不受 Agent 文件权限约束。 |

已配置的外部提供方需逐次传入当前同意快照 `provider_consent`，包含 `agent_id, runtime, model, updated_at`。先向用户展示送出的数据与可能费用，获得本次授权。配置变化后需要重新确认。应用不自动回退到外部服务。

## 实时与断线重连

在另一个终端，设置上例输出的项目 ID。`stream` 返回 Server-Sent Events，每个事件的 `id` 对应持久序号 `seq`。浏览器 EventSource 会发送 `Last-Event-ID`，也可显式传 `after`。服务使用两者较大的值。客户端先重取状态和当前运行，再按序号合并，忽略已处理的事件。

```sh
BASE=http://127.0.0.1:4783/api/projects
PID='替换为项目ID'
curl --noproxy '*' -N "$BASE/$PID/stream?after=0"
# 分页读取已保存事件，可再加 run_id 过滤
curl --noproxy '*' -fsS "$BASE/$PID/events?after=0&limit=100"
```

空闲期会有注释心跳。`GET /events` 一页最多 2,000 条。请求被拒绝时检查 HTTP 状态与 JSON 的 `detail`。遇到 409 时重新读取状态和版本。网络中断后先检查任务、运行和审批结果，避免盲目重发写请求。
