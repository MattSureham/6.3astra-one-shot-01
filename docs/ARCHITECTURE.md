# Astra 的运行与数据边界

Astra 是单用户、单机的项目工作台。一个 Python 进程在回环地址同时提供浏览器应用、HTTP API、事件流和任务调度。关闭标签页不会停止任务。服务退出后，SQLite 保留项目、版本、会话与已提交的执行记录。应用没有托管中继、注册服务或必需的云端账户。

## 组件关系

```mermaid
flowchart TB
    owner["本机使用者"] --> ui["React 工作台"]
    ui -->|"同源 HTTP"| api["FastAPI"]
    api -->|"SSE 增量与状态"| ui
    api --> queue["会话入队、身份与配置快照"]
    queue --> engine["异步执行引擎"]
    engine --> retrieval["检索、权限与预算"]
    engine --> adapters["Runtime Adapter"]
    adapters --> local["本机 Ollama"]
    adapters --> cli["隔离的 CLI 进程"]
    cli --> local
    cli -.->|"逐次明确同意"| remote["已配置的外部提供方"]
    engine --> broker["工具代理"]
    broker -->|"检索与记忆"| retrieval
    broker -->|"创建或委派"| queue
    broker --> review["审查、冲突校验"]
    review --> files["项目目录或 Git 根目录"]
    api --> store[("SQLite WAL 与 FTS5")]
    engine --> store
    retrieval --> store
    broker --> store
```

### 关键代码

| 责任 | 实现 | 约束 |
| --- | --- | --- |
| 启动与服务 | [start](../start)、[入口](../astra/__main__.py)、[HTTP](../astra/app.py)、[本地推理](../astra/local.py) | 只监听 `127.0.0.1`。进程成功绑定端口后才打开浏览器。数据目录有单实例锁。 |
| 持久层 | [db.py](../astra/db.py)、[schema.sql](../astra/schema.sql)、[items.py](../astra/items.py) | 项目外键、同会话与同任务单活约束、知识唯一现行版、依赖与审计事件。 |
| 项目与身份 | [projects.py](../astra/projects.py)、[snapshot.py](../astra/snapshot.py) | 角色、指令、提供方和访问权限区分保存。完整项目视图只给所有者。 |
| 记忆与搜索 | [memory.py](../astra/memory.py)、[retrieval.py](../astra/retrieval.py)、[glossary.py](../astra/glossary.py) | 在召回候选项前过滤权限和有效期。项目术语可以建立有版本的别名关系。 |
| 会话与调度 | [runs.py](../astra/runs.py)、[engine.py](../astra/engine.py)、[tasks.py](../astra/tasks.py) | 先提交输入和队列状态，再异步执行。原始输出与最终发布的结果分开。 |
| 工具与文件 | [protocol.py](../astra/protocol.py)、[broker.py](../astra/broker.py)、[workspace.py](../astra/workspace.py) | 只接受登记的操作，按身份和基线复查。每次写入需要用户审批。 |
| 运行时 | [runtimes](../astra/runtimes/)、[扩展指南](RUNTIMES.md) | 一个调用只看到本次请求和选定的证据。原生 CLI 会话与 Astra 逻辑会话分开。 |
| 导入 | [importers.py](../astra/importers.py)、[history.py](../astra/history.py) | 用户明确选定单个文件，前端读取并提交内容，后端不遍历个人历史目录。 |
| 浏览器 | [web/src](../web/src/) | 真实同源请求。会话可以直链。正文、工具、审批、原始提示和检索预览从服务读回。 |

## 一次执行

1. 用户通过会话、任务或重试入口提交请求。服务在短事务内重新核对项目、活动会话、Agent、任务归属和提供方。如果启用了外部接口，还要核对这一次确认的 Agent ID、运行时、模型和配置修订时间。入队时将设置复制到执行记录。用户输入先标为进行中，避免其他角色过早引用。
2. 引擎等待空闲推理名额。在队列中取消会保留请求而不创建提示，也不会推进增量检索游标。获得名额后，才生成本轮授权视角，刷新到期知识，选择当前有效的跨会话证据并记录依赖。`runs.context` 保存实际选择、排除理由、版本和预算。原样送到运行时适配器的完整输入存入 `calls.prompt`。CLI 自己追加的模板只在专门的本机协议测试中核查。
3. 一次运行可做至多 9 次模型调用，单次调用的默认超时为 600 秒。信号量覆盖首轮检索和模型调用。等待审批、执行工具或等待委派返回时会让出名额，因此即使只有一个名额，子任务也有机会执行。`--parallel` 默认 4，可设为 1–16。模型后端可以自行串行调度，同一时刻的任务数不等于同一时刻实际解码的模型数。
4. 每次调用都有单独的空目录和新的运行时会话。适配器产出标准化状态、可见正文增量和用量。模型若返回一个完整的 JSON 工具请求，代理执行检查，保存请求与结果，将经过长度限制的反馈加入下一次调用。模型回复中引用的工具结果不会被当作本地操作回执。
5. 发布前再次检查被引用的证据。若运行期间发生知识撤销或修订，本次生成保留供检查，任务进入中断。指定交付文件的任务必须查到当前运行、指定路径、已获准、实际写入且有 SHA-256 的回执才会自动完成。普通文字任务完成表示模型调用成功并确实返回正文，仍需要用户判断质量。
6. 成功的回复以新条目存入本会话，任务获得结果引用。向上级交付子任务结果前会再检查访问范围。未授权时只能获知受限状态。

## 状态与恢复

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> waiting: 申请写入
    waiting --> running: 返回审批结果
    running --> completed
    running --> failed
    queued --> stopping
    running --> stopping
    waiting --> stopping
    stopping --> interrupted
    running --> interrupted: 来源失效
    interrupted --> queued: 新建一次显式重试
    failed --> queued: 新建一次显式重试
```

上图的重试箭头表示同一条工作的新尝试。旧执行 ID 及日志不变，新执行用 `retry_of` 指回旧尝试。启动恢复会将未结束执行收为 `interrupted`，取消悬而未决的审批，把已经开始落盘却缺少可靠结果的审批收为 `uncertain`。数据事务与外部文件系统无法做成一个原子提交。遇到不确定状态必须检查磁盘，服务不会自动重放写入。已确认的旧修改不会因中断被自动回滚。详见[真实故障复测](RECOVERY.md)。

同一会话同一时间只有一个活动执行。不同会话可使用相同 Agent 并行运行。会话归档是组织动作，不会删除记录。恢复归档后可以继续交谈。中断运行后可重新组装上下文再试，不能从一个被终止的模型进程内部恢复生成位置。

## 委派与权限

- 成员通过 `send` 留下消息。消息写入持久会话，不会自动唤醒对方或引发循环对话。用户也可在工作台中指定双方。
- 普通成员可用 `create_task` 创建自己的待办，使用 `set_task` 管理自己或由自己委托的工作。开启编排职责后可用 `delegate` 为其他成员创建独立会话、启动本地任务并等待结果。任务树最多含 25 项，最多四层子任务。子 Agent 从项目独立检索，不继承父对话全文。
- 工具代理根据来源检查目标是否有读取权。私密会话、受限上下文、文件访问和未解决的冲突都会限制自动操作。自动委派不能启动外部付费接口。项目所有者可以更换负责人、核实记忆及手动验收文件任务。
- `access=none` 禁止项目文件工具。`read` 开放目录、字面搜索和文本分页。`review` 再开放写入和局部编辑提案。CLI 运行在隔离目录，不直接在项目目录内执行。详见[文件权限及历史导入](FILES-IMPORT.md)。

## 一致性与观测

数据库使用 SQLite WAL、外键和 `synchronous=FULL`。写事务使用 `BEGIN IMMEDIATE`，忙时最多等 15 秒。调用模型和等待人工操作时不持有写锁。短事务与文件级基线是同一台机器上的协调机制，部署不依赖外部队列。索引和表随启动幂等创建，高于当前支持版本的数据库会拒绝打开。

事件按递增序号存储。浏览器用 `/state?compact=true` 读取项目、成员、所有会话、完整的任务索引、审批与最新游标。`/stream?after=…` 按序发送事件，浏览器重连时可携带 `Last-Event-ID`。正文增量有调用 ID 和 UTF-16 偏移，防止回放重复。运行详情定期校准正在生成的内容，页面刷新时从持久记录重建。浏览器切换会话不必重建项目订阅。

[运行时适配器](RUNTIMES.md)与模型提供方可以单独切换。应用拥有记忆和来源，模型后端不持有项目权威状态。后端架构取舍及与参考产品的关系见[设计依据](DECISIONS.md)。
