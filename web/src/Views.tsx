import { useEffect, useState } from 'react'
import {
  Archive as ArchiveIcon,
  ArrowRight,
  BookMarked,
  ChevronLeft,
  ChevronRight,
  Circle,
  CircleCheck,
  Clock3,
  FileInput,
  GitFork,
  History,
  Inbox,
  Layers3,
  ListChecks,
  LockKeyhole,
  MessageSquareText,
  Pencil,
  Pin,
  Play,
  Plus,
  RotateCcw,
  Search,
  SlidersHorizontal,
  SquareArrowOutUpRight,
} from 'lucide-react'
import { providerConsent, api, busy, categories, formatDate, label, params, relative, useRemote } from './api'
import { useHub } from './context'
import { Access, Avatar, Empty, IconButton, Loading, Options, Status, Tag } from './ui'
import type { Evidence, Memory, Task } from './types'

function Pager({
  count,
  size,
  offset,
  set,
  hasNext = count >= size,
}: {
  count: number
  size: number
  offset: number
  set: (v: number) => void
  hasNext?: boolean
}) {
  return hasNext || offset > 0 ? (
    <div className="pager">
      <IconButton disabled={!offset} title="上一页" onClick={() => set(Math.max(0, offset - size))}>
        <ChevronLeft size={14} />
      </IconButton>
      第 {offset / size + 1} 页
      <IconButton disabled={!hasNext} title="下一页" onClick={() => set(offset + size)}>
        <ChevronRight size={14} />
      </IconButton>
    </div>
  ) : null
}
function useDebounced(text: string) {
  const [value, set] = useState(text)
  useEffect(() => {
    const t = setTimeout(() => set(text), 200)
    return () => clearTimeout(t)
  }, [text])
  return value
}

export function MemoryPage() {
  const { url, state, tick, open } = useHub()
  const [filter, change] = useState(state.counts.conflict ? 'conflict' : 'active'),
    [query, type] = useState('')
  const [offset, page] = useState(0)
  const q = useDebounced(query)
  const size = 40
  const { value, error } = useRemote<Memory[]>(
    url + '/memory' + params({ state: filter, offset, limit: size + 1, q }),
    tick,
  )
  const count = state.counts
  const filters: [string, string, number][] = [
    ['active', '现行', count.active || 0],
    ['conflict', '冲突', count.conflict || 0],
    ['history', '历史版本', (count.expired || 0) + (count.revoked || 0) + (count.superseded || 0)],
  ]
  return (
    <div className="page-scroll">
      <div className="page-inner">
        <header className="page-head">
          <div className="grow">
            <h1>项目记忆</h1>
            <p>核实团队提案，保留每次修订的原因与证据。</p>
          </div>
          <button className="btn primary" onClick={() => open({ type: 'note' })}>
            <Plus size={16} />
            添加记忆
          </button>
        </header>
        <div className="page-toolbar">
          <div className="filters">
            {filters.map(([key, title, n]) => (
              <button
                key={key}
                aria-pressed={filter === key}
                onClick={() => {
                  page(0)
                  change(key)
                }}
              >
                {title}
                <em>{n}</em>
              </button>
            ))}
          </div>
          <span className="grow" />
          <div className="search-box">
            <Search size={15} />
            <input
              aria-label="搜索记忆"
              placeholder="搜索标题或内容"
              value={query}
              onChange={(e) => {
                type(e.target.value)
                page(0)
              }}
            />
          </div>
        </div>
        {!value ? (
          <Loading error={error} />
        ) : !value.length ? (
          <Empty
            icon={<Layers3 size={24} />}
            title={
              query
                ? '没有匹配的记忆'
                : filter === 'conflict'
                  ? '暂无未决冲突'
                  : filter === 'history'
                    ? '暂无历史版本'
                    : '还没有项目记忆'
            }
            action={
              filter === 'active' &&
              !query && (
                <button className="btn" onClick={() => open({ type: 'note' })}>
                  <Plus size={15} />
                  记录第一条知识
                </button>
              )
            }
          >
            {filter === 'active' && !query ? '从会话保存证据，也可以直接添加已确认的项目知识。' : ''}
          </Empty>
        ) : (
          <div className="memory-list">
            {value.slice(0, size).map((x) => (
              <article className="memory-row" key={x.id}>
                <button className="memory-body" onClick={() => open({ type: 'versions', id: x.id })}>
                  <span className="row">
                    <Tag kind={x.kind} />
                    <span className="muted">{categories[x.category]}</span>
                    <span className="meta">v{x.version}</span>
                    {x.state !== 'active' && <span className="amber-ink">{label(x.state)}</span>}
                    {!!x.pinned && <Pin size={13} />}
                    <span className="grow" />
                    <Access state={state} audience={x.audience} />
                  </span>
                  <b className="knowledge-name">{x.title}</b>
                  {x.metadata.aliases?.length && (
                    <span className="meta">别名 · {x.metadata.aliases.join('、')}</span>
                  )}
                  <span className="clamp-3">{x.text}</span>
                  <span className="row meta">
                    <span>{x.agent_name || '你'}</span>
                    <span>·</span>
                    <span>{relative(x.created_at)}</span>
                    <span>·</span>
                    <span>{x.source_count} 条来源</span>
                    {x.expires_at && <span>有效至 {formatDate(x.expires_at, true)}</span>}
                  </span>
                </button>
                <div className="row-tools">
                  {x.state === 'active' && (
                    <IconButton title="编辑或核实" onClick={() => open({ type: 'note', original: x })}>
                      <Pencil size={15} />
                    </IconButton>
                  )}
                  <IconButton title="查看版本和来源" onClick={() => open({ type: 'versions', id: x.id })}>
                    <History size={16} />
                  </IconButton>
                </div>
              </article>
            ))}
          </div>
        )}
        <Pager
          count={value?.length || 0}
          hasNext={(value?.length || 0) > size}
          size={size}
          offset={offset}
          set={page}
        />
      </div>
    </div>
  )
}

function TaskCard({ work }: { work: Task }) {
  const { state, agentIndex, open, act, url, goSession } = useHub()
  const parent = state.tasks.find((t) => t.id === work.parent_id)
  const agent = state.agents.find((a) => a.id === work.agent_id)
  return (
    <article className="task-card">
      <button className="task-content" onClick={() => open({ type: 'taskInfo', id: work.id })}>
        <div className="row">
          <Status state={work.state} />
          <span className="grow" />
          {!!work.audience.length && <LockKeyhole size={13} />}
          <small>{relative(work.updated_at)}</small>
        </div>
        <h3>{work.title}</h3>
        {work.metadata.deliverable && <span className="hint path">交付 · {work.metadata.deliverable}</span>}
        {work.text !== work.title && <span className="clamp-3">{work.text}</span>}
        {(parent || work.requester_name) && (
          <span className="task-parent">
            <GitFork size={13} />
            <span className="truncate">
              {work.requester_name ? '来自 ' + work.requester_name + ' · ' : ''}
              {parent?.title || '委派'}
            </span>
          </span>
        )}
      </button>
      <footer>
        <Avatar index={agentIndex(work.agent_id)} size={22} />
        <span className="truncate">{agent?.name}</span>
        <span className="grow" />
        {!work.excluded && ['open', 'failed', 'interrupted'].includes(work.state) && (
          <IconButton
            title={'执行任务 ' + work.title}
            onClick={() =>
              void act(async () => {
                await api(url + '/sessions/' + work.session_id + '/runs', {
                  task_id: work.id,
                  provider_consent: providerConsent(agent),
                })
                goSession(work.session_id)
              })
            }
          >
            <Play size={14} />
          </IconButton>
        )}
        <IconButton title="打开任务会话" onClick={() => goSession(work.session_id)}>
          <SquareArrowOutUpRight size={15} />
        </IconButton>
      </footer>
    </article>
  )
}
export function TasksPage() {
  const { state, open, url, tick } = useHub()
  const [aid, choose] = useState(''),
    [cancelled, show] = useState(false)
  const [query, type] = useState('')
  const q = useDebounced(query)
  const [offset, page] = useState(0)
  const size = 48
  const { value, error } = useRemote<Task[]>(
    url + '/tasks' + params({ agent_id: aid, q, hide_cancelled: !cancelled, offset, limit: size + 1 }),
    tick,
  )
  const data = value?.slice(0, size) ?? []
  const groups = [
    {
      name: '待开始',
      Icon: Circle,
      list: data.filter((t) => ['open', 'failed', 'interrupted'].includes(t.state)),
    },
    { name: '进行中', Icon: Clock3, list: data.filter((t) => busy(t.state)) },
    { name: '已结束', Icon: CircleCheck, list: data.filter((t) => ['done', 'cancelled'].includes(t.state)) },
  ]
  return (
    <div className="page-scroll">
      <div className="page-inner tasks-view">
        <header className="page-head">
          <div className="grow">
            <h1>任务</h1>
            <p>跟进负责人、子任务与交付结果。</p>
          </div>
          <button className="btn primary" onClick={() => open({ type: 'task' })}>
            <Plus size={16} />
            新建任务
          </button>
        </header>
        <div className="page-toolbar">
          <select
            aria-label="按负责人过滤"
            value={aid}
            onChange={(e) => {
              choose(e.target.value)
              page(0)
            }}
          >
            <option value="">全部成员</option>
            {state.agents.map((a) => (
              <option value={a.id} key={a.id}>
                {a.name}
              </option>
            ))}
          </select>
          <div className="search-box">
            <Search size={15} />
            <input
              type="search"
              maxLength={256}
              aria-label="搜索任务"
              placeholder="搜索任务标题或详情"
              value={query}
              onChange={(e) => {
                type(e.target.value)
                page(0)
              }}
            />
          </div>
          <span className="grow" />
          <label className="check">
            <input
              type="checkbox"
              checked={cancelled}
              onChange={(e) => {
                show(e.target.checked)
                page(0)
              }}
            />
            显示已取消
          </label>
        </div>
        {!value ? (
          <Loading error={error} />
        ) : (
          <>
            <Pager count={data.length} hasNext={value.length > size} size={size} offset={offset} set={page} />
            {!value.length && (aid || q || offset > 0) ? (
              <p className="hint">当前筛选下这一页没有任务。</p>
            ) : (
              <div className="board">
                {groups.map(({ name, Icon, list }) => (
                  <section key={name} className="board-col">
                    <header>
                      <Icon size={15} />
                      <b>{name}</b>
                      <span className="number">{list.length}</span>
                      <span className="grow" />
                      {name === '待开始' && (
                        <IconButton title="添加待办" onClick={() => open({ type: 'task' })}>
                          <Plus size={15} />
                        </IconButton>
                      )}
                    </header>
                    {list.length ? (
                      list.map((t) => <TaskCard work={t} key={t.id} />)
                    ) : (
                      <div className="board-empty">
                        {name === '待开始' ? (
                          <button onClick={() => open({ type: 'task' })}>
                            <Plus size={15} />
                            添加待办
                          </button>
                        ) : (
                          '暂无任务'
                        )}
                      </div>
                    )}
                  </section>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}

export function SearchPage() {
  const { state, tick, url, open, goSession } = useHub()
  const [query, type] = useState(''),
    [kind, setKind] = useState(''),
    [agent_id, agent] = useState(''),
    [task_id, task] = useState(''),
    [session_id, session] = useState('')
  const [from, setFrom] = useState(''),
    [to, setTo] = useState(''),
    [include_history, history] = useState(false),
    [extra, expand] = useState(false)
  const [offset, page] = useState(0)
  const q = useDebounced(query)
  const size = 40
  const after = from ? new Date(from + 'T00:00:00').toISOString() : null
  const before = to ? new Date(new Date(to + 'T23:59:59.999').valueOf() + 1).toISOString() : null
  const { value, error } = useRemote<Evidence[]>(
    url +
      '/search' +
      params({
        q,
        agent_id,
        session_id,
        item_type: kind,
        task_id,
        after,
        before,
        include_history,
        offset,
        limit: size + 1,
      }),
    tick,
  )
  const types: Record<string, string> = {
    '': '全部来源',
    memory: '项目记忆',
    message: '会话与工具',
    task: '任务',
  }
  const reset = () => {
    agent('')
    task('')
    session('')
    setFrom('')
    setTo('')
    history(false)
    setKind('')
    page(0)
  }
  const filter = !!(agent_id || kind || task_id || session_id || from || to || include_history)
  const icon = { memory: Layers3, message: MessageSquareText, task: ListChecks, workspace: BookMarked }
  return (
    <div className="page-scroll">
      <div className="page-inner search-page">
        <header className="page-head">
          <div className="grow">
            <h1>跨会话搜索</h1>
            <p>检索当前项目的对话、任务与记忆，包括已归档会话。</p>
          </div>
          <button className="btn" onClick={() => open({ type: 'import' })}>
            <FileInput size={15} />
            导入历史
          </button>
        </header>
        <div className="wide-search">
          <Search size={19} />
          <input
            id="search-input"
            autoFocus
            value={query}
            onChange={(e) => {
              page(0)
              type(e.target.value)
            }}
            placeholder="按关键词、文件名或决策搜索…"
            aria-label="检索项目历史"
          />
          <IconButton
            title="展开筛选"
            className={extra || filter ? 'selected' : ''}
            onClick={() => expand(!extra)}
          >
            <SlidersHorizontal size={17} />
          </IconButton>
        </div>
        <div className="filter-row" onChange={() => page(0)}>
          <select aria-label="选择来源" value={kind} onChange={(e) => setKind(e.target.value)}>
            <Options values={types} />
          </select>
          <select aria-label="按 Agent 过滤" value={agent_id} onChange={(e) => agent(e.target.value)}>
            <option value="">全部 Agent</option>
            {state.agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
          <select aria-label="按任务过滤" value={task_id} onChange={(e) => task(e.target.value)}>
            <option value="">全部任务</option>
            {state.tasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.title}
              </option>
            ))}
          </select>
          <label className="check">
            <input type="checkbox" checked={include_history} onChange={(e) => history(e.target.checked)} />
            包含失效与来源记录
          </label>
          {filter && (
            <button className="link subtle" onClick={reset}>
              重置
            </button>
          )}
          {extra && (
            <div className="filter-row">
              <select aria-label="按会话过滤" value={session_id} onChange={(e) => session(e.target.value)}>
                <option value="">全部会话</option>
                {state.sessions.map((s) => (
                  <option value={s.id} key={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
              <label>
                从 <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
              </label>
              <label>
                到 <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
              </label>
            </div>
          )}
        </div>
        <div className="list-label">
          {q ? '按相关性排序' : '最近记录'}
          <span className="grow" />
          本页 {Math.min(value?.length || 0, size)} 条
        </div>
        {!value ? (
          <Loading error={error} />
        ) : !value.length ? (
          <Empty icon={<Search size={21} />} title="未找到结果">
            试着减少关键词，或调整筛选条件。
          </Empty>
        ) : (
          value.slice(0, size).map((r) => {
            const Icon = icon[r.type]
            return (
              <article className="search-row" key={r.id}>
                <Icon size={17} />
                <div className="grow">
                  <button
                    className="result-link"
                    onClick={() => open({ type: r.type === 'memory' ? 'versions' : 'source', id: r.id })}
                  >
                    <span className="row">
                      <b className="truncate">{r.title}</b>
                      {r.excluded && <span className="tag amber">{label(r.excluded)}</span>}
                      {!!r.audience.length && <LockKeyhole size={12} />}
                    </span>
                    <span className="clamp-3">{r.text}</span>
                  </button>
                  <div className="row meta">
                    <span>{label(r.type)}</span>·<span>{r.agent_name || label(r.role || r.type)}</span>·
                    <time>{formatDate(r.created_at, true)}</time>
                    {r.session_id && (
                      <button
                        className="link subtle"
                        onClick={() => goSession(r.session_id!, r.type === 'message' ? r.id : '')}
                      >
                        打开会话 <ArrowRight size={12} />
                      </button>
                    )}
                  </div>
                </div>
              </article>
            )
          })
        )}
        <Pager
          count={value?.length || 0}
          hasNext={(value?.length || 0) > size}
          size={size}
          offset={offset}
          set={page}
        />
      </div>
    </div>
  )
}

export function Archive() {
  const { state, goSession, archive, open } = useHub()
  const archived = state.agents
    .filter((a) => a.archived)
    .map((a) => ({ id: a.id, name: a.name, type: 'agents', icon: Inbox }))
  const list = [
    ...archived,
    ...state.sessions
      .filter((s) => s.archived)
      .map((s) => ({ id: s.id, name: s.title, type: 'sessions', icon: History })),
  ]
  if (state.project.archived)
    return (
      <Empty
        icon={<ArchiveIcon size={26} />}
        title={state.project.name + ' 已归档'}
        action={
          <div className="row">
            <button className="btn primary" onClick={() => archive('projects', state.project.id, false)}>
              <RotateCcw size={15} />
              恢复项目
            </button>
            <button className="btn" onClick={() => open({ type: 'switch' })}>
              切换项目
            </button>
          </div>
        }
      >
        项目知识、任务和全部运行记录均已保留。
      </Empty>
    )
  return (
    <div className="page-scroll">
      <div className="page-inner">
        <header className="page-head">
          <div className="grow">
            <h1>归档区</h1>
            <p>恢复已归档的 Agent 与独立会话。</p>
          </div>
          <button className="btn" onClick={() => open({ type: 'switch' })}>
            查看所有项目
          </button>
        </header>
        {list.length ? (
          list.map(({ id, name, type, icon: Icon }) => (
            <div className="archive-row" key={id}>
              <Icon size={17} />
              <span className="truncate grow">{name}</span>
              {type === 'sessions' && (
                <button className="link" onClick={() => goSession(id)}>
                  查看会话
                </button>
              )}
              <button className="btn small" onClick={() => archive(type, id, false)}>
                <RotateCcw size={13} />
                恢复
              </button>
            </div>
          ))
        ) : (
          <Empty icon={<ArchiveIcon size={22} />} title="归档区为空" />
        )}
      </div>
    </div>
  )
}
