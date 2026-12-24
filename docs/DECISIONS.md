# 设计依据

## 参考调查

2026-12-24 阅读了 [Paseo 工作台](https://paseo.sh/) 和 [源码快照 a2580587](https://github.com/getpaseo/paseo/tree/a2580587312710017edb7b6f6029401dcf65660e)。参考项目的[许可证](https://github.com/getpaseo/paseo/blob/a2580587312710017edb7b6f6029401dcf65660e/LICENSE)是 Apache 2.0，第三方组件遵循各自许可。Astra 独立实现，不复制其代码或图形资产。

- [AgentManager](https://github.com/getpaseo/paseo/blob/a2580587312710017edb7b6f6029401dcf65660e/packages/server/src/server/agent/agent-manager.ts) 区分注册、活跃运行、恢复、归档、订阅与供应商切换。Astra 将稳定的 Agent 角色与逻辑会话分开，一个角色可有多条独立会话。
- [Agent SDK](https://github.com/getpaseo/paseo/blob/a2580587312710017edb7b6f6029401dcf65660e/packages/server/src/server/agent/agent-sdk-types.ts) 的权限、能力、流事件和持久化句柄是分开的接口。这里采用每次调用新进程、受控工具代理和统一的增量事件，以避免 CLI 隐式历史重新引入旧知识。
- [TimelineProjection](https://github.com/getpaseo/paseo/blob/a2580587312710017edb7b6f6029401dcf65660e/packages/server/src/server/agent/timeline-projection.ts) 将规范记录折叠为展示条目且保留序号。这里用持久运行记录与单独的 UI 事件，前端可在刷新后重建当前状态。
- 界面参考了工作区切换、并行状态和中心会话，重点提供跨会话来源、权限可见范围、记忆版本与上下文预算。仅本机浏览器，不引入托管服务或远程中继。

## 初始选择

1. Python 3.12、FastAPI、asyncio、SQLite WAL。单机单服务，便于管理子进程、事务和重启。相比多服务或远程数据库降低部署成本，单写者要求写事务短、模型推理和文件处理在事务之外。
2. React + TypeScript，编译后同源托管。保留前端类型检查与流式体验，避免发布桌面壳或在生产时依赖前端开发服务器。
3. 结构化知识与原始事件分层，每轮显式组装有限上下文。项目键、版本和权限决定能否进入候选集，词项索引和结构信号决定排序。先采用本地中英倒排索引，避免嵌入模型下载、外发和依赖特定模型。需通过实测说明词汇缺失时的局限。
4. 采用隔离推理目录、文件操作工具和带基线哈希的审批。相比默认赋予 CLI 工作区写权限，可以审查每次修改并检测竞争。直接调用用户自有服务需要显式选择。参考 [Codex 非交互运行](https://developers.openai.com/codex/noninteractive/)、Ollama 的 [Codex](https://docs.ollama.com/integrations/codex)、[Claude Code](https://docs.ollama.com/integrations/claude-code) 和 [OpenCode](https://docs.ollama.com/integrations/opencode) 集成资料。
