import type { Agent, ToolScope } from './types'
import { useCallback, useEffect, useState } from 'react'

export const toolScopes: Record<ToolScope, { name: string; description: string }> = {
  all: { name: '完整协作', description: '可按角色权限检索、提议记忆、发消息、管理任务和使用文件工具。' },
  workspace: {
    name: '文件任务',
    description: '可检索和使用授权的文件工具。禁止提议记忆、发消息和管理任务。',
  },
  read: { name: '只读检索', description: '可检索项目和读取获准的文件，不能通过工具修改文件或项目记录。' },
  answer: { name: '仅回答', description: '仅使用本轮授权上下文回答，不调用工具。对话仍会保存。' },
}

export async function api<T>(path: string, data?: unknown, method?: string): Promise<T> {
  const response = await fetch('/api' + path, {
    method: method ?? (data === undefined ? 'GET' : 'POST'),
    headers: data === undefined ? {} : { 'Content-Type': 'application/json', 'X-Astra': '1' },
    body: data === undefined ? undefined : JSON.stringify(data),
    cache: 'no-store',
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new Error(payload.detail || '本地服务请求失败 (' + response.status + ')')
  }
  return response.json()
}

export function params(values: Record<string, string | boolean | number | undefined | null>) {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(values)) if (v != null && v !== '' && v !== false) p.set(k, String(v))
  return '?' + p.toString()
}

export const sessionLink = (project: string, session?: string) => '/' + params({ project, session })

export const busy = (state?: string | null) =>
  !!state && ['queued', 'running', 'waiting', 'stopping'].includes(state)
export const interrupted = (state?: string | null) => state === 'interrupted' || state === 'failed'
export const formatDate = (at?: string | null, full = false) => {
  if (!at) return '—'
  const date = new Date(at)
  return new Intl.DateTimeFormat(
    'zh-CN',
    full
      ? {
          year: 'numeric',
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
          hour12: false,
        }
      : { hour: '2-digit', minute: '2-digit', hour12: false },
  ).format(date)
}
export function relative(at: string) {
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(at).getTime()) / 60000))
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return minutes + ' 分钟前'
  if (minutes < 1440) return Math.floor(minutes / 60) + ' 小时前'
  if (minutes < 7 * 1440) return Math.floor(minutes / 1440) + ' 天前'
  return new Date(at).toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}

export function useRemote<T>(path: string | null, rev = 0) {
  const [state, set] = useState<{ path?: string; value?: T; error?: string }>({})
  const [tick, reload] = useState(0)
  const refetch = useCallback(() => reload((n) => n + 1), [])
  useEffect(() => {
    let alive = true
    if (path)
      api<T>(path)
        .then((value) => {
          if (alive) set({ path, value })
        })
        .catch((error: Error) => {
          if (alive) set({ path, error: error.message })
        })
    return () => {
      alive = false
    }
  }, [path, rev, tick])
  return {
    value: state.path === path ? state.value : undefined,
    error: state.path === path ? state.error : undefined,
    refetch,
  }
}

export const labels: Record<string, string> = {
  ollama: 'Ollama',
  codex: 'Codex CLI',
  claude: 'Claude Code',
  opencode: 'OpenCode',
  dsh: 'DeepSeek Harness',
  running: '执行中',
  waiting: '待审批',
  completed: '已完成',
  failed: '失败',
  interrupted: '已中断',
  queued: '排队中',
  stopping: '中断中',
  open: '待开始',
  done: '已完成',
  cancelled: '已取消',
  superseded: '已替代',
  expired: '已过期',
  revoked: '已撤销',
  active: '现行',
  conflict: '有冲突',
  pending: '待审批',
  approved: '已批准',
  rejected: '已拒绝',
  applying: '写入中',
  uncertain: '需检查文件',
  assistant: 'Agent',
  user: '用户',
  tool: '工具',
  agent: '成员消息',
  result: '任务结果',
  system: '系统',
  in_progress: '处理中',
  message: '对话',
  memory: '记忆',
  workspace: '工作区',
  task: '任务',
  stale_dependency: '引用已失效',
  versioned_source: '已转为记忆',
  list: '列出文件',
  read: '读取文件',
  grep: '搜索文件',
  write: '写入提案',
  edit: '局部修改',
  search: '检索项目',
  remember: '记录知识',
  delegate: '委派任务',
  tasks: '查询任务',
  send: '发送消息',
  create_task: '创建任务',
  set_task: '更新任务',
}
export const kinds: Record<string, string> = {
  fact: '已确认事实',
  instruction: '用户指令',
  decision: '已确认决策',
  proposal: '设计提案',
  inference: 'Agent 推断',
  unverified: '待验证',
}
export const categories: Record<string, string> = {
  note: '通用笔记',
  goal: '目标与需求',
  structure: '项目结构',
  progress: '项目进度',
  decision: '架构与决策',
  issue: '已知问题',
  failure: '失败尝试',
  constraint: '约束',
  consensus: '共识',
  dispute: '未决分歧',
  file: '关键文件',
  term: '领域术语',
  character: '人物设定',
  timeline: '时间线',
  event: '事件关系',
}
export const label = (value?: string | null) => (value ? labels[value] || kinds[value] || value : '就绪')
export const knowledgeColor = (kind?: string) =>
  ['inference', 'proposal', 'unverified'].includes(kind || '')
    ? 'amber'
    : kind === 'instruction'
      ? 'sky'
      : kind === 'decision'
        ? 'violet'
        : 'green'
export const runtimeNames = ['ollama', 'codex', 'claude', 'opencode', 'dsh']

/** Explicit, one-run disclosure, bound to the revision displayed in this browser. */
export function providerConsent(agent?: Agent) {
  if (!agent) throw new Error('找不到负责人，请刷新项目。')
  if (agent.provider !== 'configured') return undefined
  const title = agent.name + ' · ' + label(agent.runtime) + ' · ' + agent.model
  if (
    !window.confirm(
      title + '\n\n允许此次执行将任务、获准的项目证据及工具结果发送给 CLI 已配置的提供方？可能产生费用。',
    )
  ) {
    throw new Error('已取消，本次请求尚未发送。')
  }
  return { agent_id: agent.id, runtime: agent.runtime, model: agent.model, updated_at: agent.updated_at }
}
