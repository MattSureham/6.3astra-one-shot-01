import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  BookMarked,
  BookOpen,
  Check,
  ChevronDown,
  CircleDashed,
  FileCode2,
  FileSearch,
  FileText,
  History,
  Layers,
  ListChecks,
  LockKeyhole,
  MessageSquarePlus,
  Paperclip,
  Play,
  Plus,
  RotateCcw,
  ScanEye,
  ShieldCheck,
  Square,
  SquareTerminal,
  Wrench,
  X,
} from 'lucide-react'
import type { Evidence, FileEntry, Run, Timeline, ToolScope, Trace } from './types'
import {
  providerConsent,
  api,
  busy,
  formatDate,
  interrupted,
  label,
  params,
  toolScopes,
  useRemote,
} from './api'
import { ToolScopeSelect } from './ToolScopeSelect'
import { useHub } from './context'
import { Avatar, CopyButton, Empty, IconButton, Loading, RuntimeIcon, Status } from './ui'

function Body({ text }: { text: string }) {
  return (
    <div className="markdown">
      <Markdown
        remarkPlugins={[remarkGfm]}
        components={{
          img: ({ alt }) => <span className="muted">[图片 · {alt || '已拦截外部加载'}]</span>,
          a: ({ href, children }) =>
            href?.match(/^https?:\/\//) ? (
              <a href={href} rel="noreferrer noopener" target="_blank">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
          pre: ({ children }) => <pre>{children}</pre>,
          table: ({ children }) => (
            <div className="table-wrap">
              <table>{children}</table>
            </div>
          ),
        }}
      >
        {text}
      </Markdown>
    </div>
  )
}

function RunButtons({ run }: { run: Run }) {
  const { inspect, open } = useHub()
  return (
    <span className="run-buttons">
      <button type="button" onClick={() => inspect(run.id)} title="查看这次执行的实际注入">
        <Layers size={13} />
        上下文 {run.used != null ? run.used.toLocaleString() : ''}
      </button>
      <button type="button" onClick={() => open({ type: 'trace', id: run.id })}>
        <SquareTerminal size={13} />
        执行记录
      </button>
      {run.writes != null && (
        <button
          type="button"
          title="依据本地审批与写入记录统计，点击核对详情"
          onClick={() => open({ type: 'trace', id: run.id })}
        >
          <ShieldCheck size={13} />
          {run.uncertain ? '需核对文件' : run.writes ? '已批准写入 ' + run.writes + ' 次' : '未写入文件'}
          {run.blocked_write && (
            <span className="amber-ink">
              {' '}
              ·{' '}
              {run.blocked_write === 'conflict'
                ? '文件冲突'
                : run.blocked_write === 'rejected'
                  ? '已拒绝'
                  : '写入失败'}
            </span>
          )}
        </button>
      )}
    </span>
  )
}

function Message({ item, run }: { item: Evidence; run?: Run }) {
  const { state, agentIndex, open } = useHub()
  const fromUser = item.role === 'user'
  const who = state.agents.find((a) => a.id === item.agent_id)
  const tool = item.role === 'tool'
  const peer = ['agent', 'result'].includes(item.role)
  const name = fromUser
    ? '你'
    : peer
      ? (item.role === 'result' ? '任务回收 · ' : '成员消息 · ') + who?.name
      : who?.name || label(item.role)
  const raw = typeof item.metadata.import_id === 'string'
  const late = !!item.excluded && !['versioned_source', 'in_progress'].includes(item.excluded)
  const long = item.text.length > 7000
  const [expand, more] = useState(false)
  const displayed = long && !expand ? item.text.slice(0, 7000) + '…' : item.text
  if (tool && !raw)
    return (
      <button
        className="tool-inline"
        id={'message-' + item.id}
        onClick={() => item.run_id && open({ type: 'trace', id: item.run_id })}
      >
        <Wrench size={13} />
        {label(String(item.metadata.tool || 'tool'))}
        <ChevronDown size={12} />
      </button>
    )
  return (
    <article
      className={
        'message ' + (fromUser ? 'from-user ' : '') + (peer ? 'from-peer ' : '') + (late ? 'late' : '')
      }
      id={'message-' + item.id}
    >
      {!fromUser && <Avatar index={agentIndex(item.agent_id)} size={30} />}
      <div className="message-content">
        <div className="message-author">
          <b>{name}</b>
          {run && !fromUser && (
            <span className="message-runtime">
              <RuntimeIcon runtime={run.runtime} size={13} />
              {label(run.runtime)}
            </span>
          )}
          <time title={formatDate(item.created_at, true)}>{formatDate(item.created_at)}</time>
          {!!item.audience?.length && <LockKeyhole size={11} aria-label="受限内容" />}
          {late && <span className="tag amber">{label(item.excluded)}</span>}
        </div>
        <div className="message-text">
          {fromUser || tool ? <div className="plain">{displayed}</div> : <Body text={displayed} />}
          {long && (
            <button className="link" onClick={() => more(!expand)}>
              {expand ? '收起' : '展开全文'}
            </button>
          )}
        </div>
        <div className="message-actions">
          {run && !fromUser && <RunButtons run={run} />}
          <span className="hover-tools">
            <CopyButton text={item.text} />
            <IconButton title="记入项目记忆" onClick={() => open({ type: 'note', source: item })}>
              <BookMarked size={14} />
            </IconButton>
            <IconButton title="追溯来源" onClick={() => open({ type: 'source', id: item.id })}>
              <ScanEye size={15} />
            </IconButton>
          </span>
          {raw && (
            <button className="link subtle" onClick={() => open({ type: 'source', id: item.id })}>
              原始记录 · {item.metadata.line}
            </button>
          )}
        </div>
      </div>
    </article>
  )
}

function Live({ run, trace }: { run: Run; trace?: Trace }) {
  const { agent, agentIndex, open, inspect, state } = useHub()
  const call = trace?.calls.at(-1)
  const approval = state.approvals.find((a) => a.run_id === run.id)
  const actions = trace?.events.filter((e) => e.kind === 'tool.request' || e.kind === 'tool.result') || []
  const tools = actions.filter((e) => e.kind === 'tool.request')
  const text = call?.output
  return (
    <article className="message live">
      <Avatar agent={agent} index={agentIndex(agent?.id)} size={30} />
      <div className="message-content">
        <div className="message-author">
          <b>{agent?.name}</b>
          <Status state={run.state} />
          <button className="link subtle" onClick={() => inspect(run.id)}>
            查看上下文
          </button>
        </div>
        {!!tools.length && (
          <button className="execution-lines" onClick={() => open({ type: 'trace', id: run.id })}>
            {tools.map((tool, i) => (
              <span key={tool.seq}>
                <Wrench size={13} />
                {label(tool.data.tool)}
                <span className="truncate">
                  {String(tool.data.path || tool.data.query || tool.data.key || '')}
                </span>
                {actions.filter((x) => x.kind === 'tool.result')[i]?.data.ok === true ? (
                  <Check size={13} />
                ) : (
                  <CircleDashed size={13} />
                )}
              </span>
            ))}
          </button>
        )}
        {approval ? (
          <div className="approval-call">
            <div>
              <ShieldCheck size={18} />
              <b>请求写入文件</b>
            </div>
            <code>{approval.path}</code>
            <button className="btn primary" onClick={() => open({ type: 'approval', id: approval.id })}>
              审查变更
            </button>
          </div>
        ) : text && !text.trimStart().startsWith('{"tool"') ? (
          <div className="streaming">
            <Body text={text} />
          </div>
        ) : (
          <div className="thinking">
            <span />
            <span />
            <span /> {call?.ended_at ? '正在处理工具结果' : '等待 ' + label(run.runtime) + ' 输出'}
          </div>
        )}
      </div>
    </article>
  )
}

function Composer({
  draft,
  write,
  scope,
  setScope,
  submit,
  working,
  stop,
}: {
  draft: string
  scope: ToolScope
  setScope: (scope: ToolScope) => void
  write: (v: string) => void
  submit: (e?: FormEvent) => void
  working: boolean
  stop: () => void
}) {
  const { url, agent, session, open, showPanel, online } = useHub()
  const input = useRef<HTMLTextAreaElement>(null)
  const [files, show] = useState(false)
  const [path, setPath] = useState('')
  const { value: listing, error } = useRemote<FileEntry[]>(files ? url + '/files' + params({ path }) : null)
  useEffect(() => {
    const area = input.current
    if (area) {
      area.style.height = 'auto'
      area.style.height = Math.min(area.scrollHeight, 200) + 'px'
    }
  }, [draft])
  useEffect(() => {
    if (window.innerWidth > 820) input.current?.focus()
  }, [session?.id])
  if (!agent || !session) return null
  return (
    <form className="composer" onSubmit={submit}>
      {files && (
        <div className="file-popover">
          <div className="row">
            <b>引用工作区文件</b>
            <span className="grow" />
            <IconButton title="关闭" onClick={() => show(false)}>
              <X size={14} />
            </IconButton>
          </div>
          {path && (
            <button
              type="button"
              className="file-row"
              onClick={() => setPath(path.split('/').slice(0, -1).join('/'))}
            >
              ../
            </button>
          )}
          {!listing ? (
            <Loading error={error} />
          ) : !listing.length ? (
            <p className="hint">此目录没有可读取的文件。</p>
          ) : (
            listing.map((f) => (
              <button
                className="file-row"
                type="button"
                key={f.path}
                onClick={() => {
                  if (f.kind === 'dir') setPath(f.path)
                  else {
                    write(draft + ' @' + f.path + ' ')
                    show(false)
                    input.current?.focus()
                  }
                }}
              >
                <FileText size={14} />
                {f.name}
                {f.kind === 'dir' ? '/' : ''}
              </button>
            ))
          )}
        </div>
      )}
      <textarea
        aria-label="发送消息"
        value={draft}
        ref={input}
        rows={2}
        placeholder={'给 ' + agent.name + ' 发送消息，或描述要继续的任务…'}
        onChange={(e) => write(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            if (!working) submit()
          }
        }}
      />
      <div className="composer-controls">
        <IconButton
          title={
            scope === 'answer'
              ? '仅回答时不读取文件'
              : agent.access === 'none'
                ? '此 Agent 未获文件权限'
                : '引用文件路径'
          }
          disabled={agent.access === 'none' || scope === 'answer'}
          onClick={() => show(!files)}
        >
          <Paperclip size={17} />
        </IconButton>
        <button
          type="button"
          className="chip-button model-choice"
          onClick={() => open({ type: 'agent', agent })}
        >
          <RuntimeIcon runtime={agent.runtime} />
          <span className="truncate">{agent.model}</span>
          <ChevronDown size={13} />
        </button>
        <ToolScopeSelect
          compact
          value={scope}
          onChange={(value) => {
            show(false)
            setScope(value)
          }}
        />
        <button type="button" className="chip-button mode" onClick={() => open({ type: 'agent', agent })}>
          <ShieldCheck size={15} />
          {scope === 'answer' || agent.access === 'none'
            ? '无文件工具'
            : agent.access === 'read' || scope === 'read'
              ? '文件只读'
              : '编辑需审批'}
        </button>
        <span className="grow" />
        <IconButton title="查看共享上下文" onClick={() => showPanel('context')}>
          <Layers size={16} />
        </IconButton>
        {working ? (
          <IconButton title="中断运行" className="send-btn stop" onClick={stop}>
            <Square fill="currentColor" size={13} />
          </IconButton>
        ) : (
          <button
            title="发送"
            aria-label="发送"
            type="submit"
            className="send-btn"
            disabled={!draft.trim() || !online}
          >
            <ArrowUp size={19} strokeWidth={2.3} />
          </button>
        )}
      </div>
    </form>
  )
}

export function Chat() {
  const {
    session,
    agent,
    tick,
    trace,
    state,
    url,
    open,
    refresh,
    notify,
    act,
    archive,
    agentIndex,
    anchor,
    goSession,
  } = useHub()
  const [draft, write] = useState(() => (session ? sessionStorage.getItem('draft.' + session.id) || '' : ''))
  const [scope, setScope] = useState<ToolScope>(() => {
    const value = session && sessionStorage.getItem('tool-scope.' + session.id)
    return value && Object.hasOwn(toolScopes, value) ? (value as ToolScope) : 'all'
  })
  const [sending, setSending] = useState(false)
  const path = session ? url + '/sessions/' + session.id : ''
  const { value: timeline, error } = useRemote<Timeline>(path || null, tick)
  const [past, setPast] = useState<Timeline>()
  const [olderLoading, loadMore] = useState(false)
  const [atEnd, end] = useState(true)
  const scroll = useRef<HTMLDivElement>(null)
  const near = useRef(true)
  const last = timeline?.runs.at(-1)
  const working = busy(session?.state) || busy(last?.state) || sending
  const live = trace?.id === last?.id ? trace : undefined
  const rows = useMemo(
    () =>
      Array.from(
        new Map([...(past?.messages || []), ...(timeline?.messages || [])].map((m) => [m.id, m])).values(),
      ),
    [past, timeline],
  )
  const runs = useMemo(() => {
    const result = new Map<string, Run>()
    for (const r of [...(past?.runs || []), ...(timeline?.runs || [])]) {
      result.set(r.input_id, r)
      if (r.output_id) result.set(r.output_id, r)
    }
    return result
  }, [past, timeline])
  const hasMore = past?.has_more ?? timeline?.has_more
  const [target, setTarget] = useState(anchor)
  useEffect(() => {
    setTarget(anchor)
  }, [anchor])
  useEffect(() => {
    if (session) sessionStorage.setItem('draft.' + session.id, draft)
  }, [session, draft])
  useEffect(() => {
    if (session) sessionStorage.setItem('tool-scope.' + session.id, scope)
  }, [session, scope])
  useEffect(() => {
    const thread = scroll.current
    if (!thread) return
    // Geometry also changes when the side panel opens, a phone rotates, or
    // the composer grows. Follow only readers who were already at the end.
    const observer = new ResizeObserver(() => {
      if (near.current && !target) thread.scrollTop = thread.scrollHeight
      else end(thread.scrollHeight - thread.scrollTop - thread.clientHeight < 110)
    })
    observer.observe(thread)
    return () => observer.disconnect()
  }, [target])
  useEffect(() => {
    if (!timeline || !scroll.current) return
    if (target) {
      const el = document.getElementById('message-' + target)
      if (el) {
        el.scrollIntoView({ block: 'center' })
        el.classList.add('highlighted')
        setTimeout(() => el.classList.remove('highlighted'), 2400)
        setTarget('')
        near.current = false
      } else if (hasMore && !olderLoading) void older()
      else if (!hasMore) setTarget('')
    } else if (near.current) {
      scroll.current.scrollTop = scroll.current.scrollHeight
    }
  }, [timeline, past, live?.calls.at(-1)?.output, target])
  async function older() {
    if (!rows[0] || olderLoading) return
    loadMore(true)
    const before = scroll.current?.scrollHeight || 0
    try {
      const chunk = await api<Timeline>(path + '?before=' + rows[0].seq + '&limit=160')
      setPast({
        session: chunk.session,
        has_more: chunk.has_more,
        messages: [...chunk.messages, ...(past?.messages || [])],
        runs: [...chunk.runs, ...(past?.runs || [])],
      })
      if (!target)
        requestAnimationFrame(() => {
          if (scroll.current) scroll.current.scrollTop += scroll.current.scrollHeight - before
        })
    } catch (err) {
      notify((err as Error).message, true)
      setTarget('')
    } finally {
      loadMore(false)
    }
  }
  async function run(text: string, retry_of?: string, task_id?: string) {
    if (working || (!text.trim() && !retry_of && !task_id)) return
    setSending(true)
    near.current = true
    try {
      await api(path + '/runs', {
        text,
        retry_of,
        task_id,
        tool_scope: retry_of || task_id ? undefined : scope,
        provider_consent: providerConsent(agent),
      })
      if (!retry_of && !task_id) write('')
      await refresh()
    } catch (err) {
      notify((err as Error).message, true)
    } finally {
      setSending(false)
    }
  }
  function submit(e?: FormEvent) {
    e?.preventDefault()
    void run(draft)
  }
  if (!session)
    return (
      <Empty
        icon={<MessageSquarePlus size={26} />}
        title="从一条会话开始"
        action={
          <button
            className="btn primary"
            onClick={() => open({ type: state.agents.some((a) => !a.archived) ? 'session' : 'agent' })}
          >
            <Plus size={16} />
            {state.agents.some((a) => !a.archived) ? '新建会话' : '创建 Agent'}
          </button>
        }
      >
        每位 Agent 都有独立会话，可按任务检索项目知识。
      </Empty>
    )
  const locked = session.archived || agent?.archived || session.imported
  const otherApproval = state.approvals.find((a) => a.agent_id === agent?.id && a.run_id !== last?.id)
  const work = state.tasks.find((t) => t.session_id === session.id && t.state === 'open')
  const prompts = [
    {
      icon: BookOpen,
      text: '梳理项目背景',
      prompt: '根据项目记忆和历史会话，概括项目目标、已有决策和仍未解决的问题。请说明依据。',
    },
    {
      icon: ListChecks,
      text: '继续未完成的任务',
      prompt: '查找此前未完成的任务和执行记录，说明当前进度，并提出下一步。',
    },
    {
      icon: agent?.access === 'none' ? FileSearch : FileCode2,
      text: agent?.access === 'none' ? '核对已有设定' : '查看工作区结构',
      prompt:
        agent?.access === 'none'
          ? '检索项目现有设定，找出需要核实的冲突。'
          : '使用 list 工具查看工作区，概括项目的主要结构和入口。',
    },
  ]
  return (
    <div className="chat-view">
      <div
        className="thread"
        ref={scroll}
        onScroll={(e) => {
          const el = e.currentTarget
          near.current = el.scrollHeight - el.clientHeight - el.scrollTop < 110
          end(near.current)
        }}
      >
        <div className="thread-inner">
          {hasMore && (
            <button className="btn small more" disabled={olderLoading} onClick={() => void older()}>
              {olderLoading ? '正在载入…' : '查看更早的消息'}
            </button>
          )}
          {!timeline ? (
            <Loading error={error} />
          ) : !rows.length && !locked && agent ? (
            <div className="chat-blank">
              <Avatar index={agentIndex(agent.id)} size={54} />
              <h1>{agent.name}</h1>
              <p>
                {agent.role}
                {agent.orchestrator ? ' · 负责任务编排' : ''}
              </p>
              <div className="starter-list">
                {prompts.map(({ icon: Glyph, text, prompt }) => (
                  <button
                    key={text}
                    onClick={() => {
                      write(prompt)
                      document.querySelector<HTMLTextAreaElement>('.composer textarea')?.focus()
                    }}
                  >
                    <Glyph size={16} />
                    {text}
                    <ArrowUp size={15} />
                  </button>
                ))}
              </div>
            </div>
          ) : (
            rows.map((item, i) => {
              const associated = runs.get(item.id)
              const date = new Date(item.created_at)
              return (
                <div key={item.id}>
                  {(!i || date.toDateString() !== new Date(rows[i - 1].created_at).toDateString()) && (
                    <div className="date-line">
                      {date.toDateString() === new Date().toDateString()
                        ? '今天'
                        : date.toLocaleDateString('zh-CN', {
                            year: 'numeric',
                            month: 'long',
                            day: 'numeric',
                          })}
                    </div>
                  )}
                  <Message item={item} run={associated} />
                  {associated && interrupted(associated.state) && associated.input_id === item.id && (
                    <div className="failure-box">
                      <div>
                        <AlertCircle size={16} />
                        <b>{label(associated.state)}</b>
                      </div>
                      <p>{associated.error}</p>
                      <div>
                        <RunButtons run={associated} />
                        {!locked && !working && (
                          <button className="link" onClick={() => void run('', associated.id)}>
                            <RotateCcw size={13} />
                            重新尝试
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )
            })
          )}
          {last && busy(last.state) && <Live run={last} trace={live} />}
        </div>
      </div>
      {!atEnd && (
        <IconButton
          title="滚动到底部"
          className="back-down"
          onClick={() => scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: 'smooth' })}
        >
          <ArrowDown size={16} />
        </IconButton>
      )}
      <div className="composer-area">
        {locked ? (
          <div className="locked">
            <History size={16} />
            {session.imported ? '已导入历史 · 只读' : '已归档 · 只读'}
            <span className="grow" />
            {session.imported ? (
              <>
                <button className="link" onClick={() => archive('sessions', session.id, !session.archived)}>
                  {session.archived ? '恢复历史' : '归档历史'}
                </button>
                <button className="btn" onClick={() => open({ type: 'session' })}>
                  新建会话
                </button>
              </>
            ) : (
              <button
                className="btn"
                onClick={() =>
                  agent?.archived
                    ? archive('agents', agent.id, false)
                    : archive('sessions', session.id, false)
                }
              >
                恢复
              </button>
            )}
          </div>
        ) : (
          <>
            {work && !working && (
              <div className="task-strip">
                <ListChecks size={15} />
                <button className="truncate" onClick={() => open({ type: 'taskInfo', id: work.id })}>
                  {work.title}
                </button>
                <span className="meta">{toolScopes[work.tool_scope || 'all'].name}</span>
                <span className="grow" />
                <button className="link" onClick={() => void run('', undefined, work.id)}>
                  <Play size={13} />
                  开始任务
                </button>
              </div>
            )}
            <Composer
              draft={draft}
              write={write}
              scope={scope}
              setScope={setScope}
              submit={submit}
              working={working}
              stop={() => {
                if (session.last_run_id)
                  void act(() => api(url + '/runs/' + session.last_run_id + '/stop', {}))
              }}
            />
            <div className="composer-hint">
              {agent?.provider === 'configured'
                ? '使用已配置的 CLI 提供方，发送可能产生费用'
                : session.private
                  ? '私密会话 · 生成内容仅本人和当前 Agent 可见'
                  : scope === 'all'
                    ? '独立会话 · 按任务检索可见的项目记忆'
                    : toolScopes[scope].description}
              <span className="grow" />
              <span>Shift + Enter 换行</span>
            </div>
          </>
        )}
      </div>
      {otherApproval && (
        <button
          className="floating-approval"
          onClick={() =>
            goSession(state.sessions.find((s) => s.last_run_id === otherApproval.run_id)?.id || session.id)
          }
        >
          查看待审批会话
        </button>
      )}
    </div>
  )
}
