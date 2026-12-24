import { useEffect, useState } from 'react'
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BookOpenText,
  ChevronDown,
  ChevronRight,
  Circle,
  CircleCheck,
  Code2,
  File,
  FileText,
  Folder,
  FolderGit2,
  GitBranch,
  History,
  Layers3,
  Link2,
  LockKeyhole,
  Pin,
  Plus,
  RefreshCw,
  ScanSearch,
  SquareTerminal,
  X,
} from 'lucide-react'
import { api, formatDate, label, params, relative, useRemote } from './api'
import { useHub } from './context'
import { CopyButton, Empty, IconButton, Loading, Tag } from './ui'
import type { FileEntry, Memory, Packet, PacketItem, Panel, Trace } from './types'

export function SidePanel() {
  const { panel, showPanel, setRight } = useHub()
  const tabs: [Panel, string, typeof File][] = [
    ['context', '共享上下文', Layers3],
    ['inspector', '检查器', ScanSearch],
    ['files', '文件', Folder],
  ]
  return (
    <aside className="right-panel">
      <div className="right-tabs">
        {tabs.map(([key, title, Icon]) => (
          <button type="button" key={key} aria-pressed={panel === key} onClick={() => showPanel(key)}>
            <Icon size={15} />
            {title}
          </button>
        ))}
        <IconButton title="关闭侧栏" className="right-close" onClick={() => setRight(false)}>
          <X size={17} />
        </IconButton>
      </div>
      {panel === 'context' ? <Context /> : panel === 'inspector' ? <Inspector /> : <Files />}
    </aside>
  )
}
function CompactNote({ note }: { note: Memory }) {
  const { open } = useHub()
  return (
    <button className="compact-note" onClick={() => open({ type: 'versions', id: note.id })}>
      <span className="row">
        <span className="truncate note-title">{note.title}</span>
        {!!note.audience.length && <LockKeyhole size={12} />}
        <span className="grow" />
        <Tag kind={note.kind} />
      </span>
      <span className="note-preview">{note.text}</span>
      <span className="note-foot">
        <span className="truncate">{note.agent_name || '你'}</span> · {relative(note.created_at)}
        <span className="grow" />
        <Link2 size={12} />
        {note.source_count} 条来源
      </span>
    </button>
  )
}
function Context() {
  const { state, open, setPage, showPanel, trace } = useHub()
  const active = state.memory.filter((m) => m.state === 'active')
  const pinned = active.filter((m) => m.pinned)
  const recent = active.filter((m) => !m.pinned).slice(0, 6)
  const openTasks = state.tasks.filter((t) => !['done', 'cancelled'].includes(t.state))
  const approvals = state.approvals
  return (
    <div className="panel-scroll">
      <div className="panel-block">
        <div className="panel-title">
          <b>项目概览</b>
          <span className="grow" />
          <button className="link subtle" onClick={() => open({ type: 'note' })}>
            <Plus size={14} />
            记录知识
          </button>
        </div>
        <button className="context-summary" onClick={() => setPage('memory')}>
          <div>
            <span>现行记忆</span>
            <b>{state.counts.active || 0}</b>
          </div>
          <div>
            <span>独立会话</span>
            <b>{state.sessions.length}</b>
          </div>
          <div>
            <span>待解决冲突</span>
            <b className={state.counts.conflict ? 'amber-ink' : ''}>{state.counts.conflict || 0}</b>
          </div>
        </button>
        {!!state.counts.conflict && (
          <button className="notice-line" onClick={() => setPage('memory')}>
            <AlertTriangle size={15} />
            有待裁决的项目分歧
            <span className="grow" />
            <ArrowRight size={13} />
          </button>
        )}
        {approvals.map((a) => (
          <button key={a.id} className="notice-line" onClick={() => open({ type: 'approval', id: a.id })}>
            <AlertTriangle size={15} />
            审查写入 <span className="truncate">{a.path}</span>
            <span className="grow" />
            <ArrowRight size={13} />
          </button>
        ))}
        {trace?.context.as_of && (
          <button className="packet-link" onClick={() => showPanel('inspector')}>
            <ScanSearch size={16} />
            <span>本轮注入 {trace.context.items?.length} 条证据</span>
            <span className="grow" />
            <ChevronRight size={14} />
          </button>
        )}
      </div>
      {!!pinned.length && (
        <div className="panel-block">
          <div className="panel-title">
            <Pin size={14} />
            <b>项目置顶</b>
          </div>
          {pinned.map((note) => (
            <CompactNote note={note} key={note.id} />
          ))}
        </div>
      )}
      <div className="panel-block">
        <div className="panel-title">
          <b>进行中的工作</b>
          <span className="grow" />
          <button className="link subtle" onClick={() => open({ type: 'task' })}>
            <Plus size={14} />
            新任务
          </button>
        </div>
        {!openTasks.length ? (
          <p className="hint">暂时没有未完成的任务。</p>
        ) : (
          openTasks.slice(0, 4).map((t) => (
            <button className="mini-task" key={t.id} onClick={() => open({ type: 'taskInfo', id: t.id })}>
              <Circle size={14} />
              <span className="truncate grow">{t.title}</span>
              <span className="truncate">{t.agent_name}</span>
            </button>
          ))
        )}
        {openTasks.length > 4 && (
          <button className="link" onClick={() => setPage('tasks')}>
            查看全部 {openTasks.length} 项
          </button>
        )}
      </div>
      <div className="panel-block">
        <div className="panel-title">
          <b>近期记忆</b>
          <span className="grow" />
          <button className="link subtle" onClick={() => setPage('memory')}>
            查看全部 <ChevronRight size={13} />
          </button>
        </div>
        {!recent.length ? (
          <div className="quiet-box">
            <BookOpenText size={22} />
            <b>在这里积累项目知识</b>
            <p>点击消息旁的书签保存证据，或让 Agent 记录提案。你可以随时核实或修订。</p>
            <button className="btn small" onClick={() => open({ type: 'note' })}>
              <Plus size={14} />
              添加记忆
            </button>
          </div>
        ) : (
          recent.map((note) => <CompactNote note={note} key={note.id} />)
        )}
      </div>
    </div>
  )
}

function EvidenceRow({ item, index, stale }: { item: PacketItem; index: number; stale: boolean }) {
  const { open, showPanel } = useHub()
  const [expanded, toggle] = useState(index === 0)
  return (
    <section className={'evidence-row ' + (stale ? 'expired' : '')}>
      <button className="evidence-name" aria-expanded={expanded} onClick={() => toggle(!expanded)}>
        <span className={'source-type item-' + item.type}>
          {item.type === 'memory' ? (
            <Layers3 size={14} />
          ) : item.type === 'task' ? (
            <CircleCheck size={14} />
          ) : item.type === 'workspace' ? (
            <Folder size={14} />
          ) : (
            <History size={14} />
          )}
        </span>
        <b className="truncate grow">{item.title}</b>
        <small>{item.tokens}</small>
        {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>
      <div className="evidence-meta">
        {stale ? (
          <span className="tag amber">现在已失效</span>
        ) : item.kind ? (
          <Tag kind={item.kind} />
        ) : (
          <span>{label(item.role || item.type)}</span>
        )}
        {item.cross_session && <span className="cross">来自其他会话</span>}
        {item.updated && <span className="cross">增量</span>}
        {!!item.audience?.length && <LockKeyhole size={12} />}
      </div>
      {expanded && (
        <div className="evidence-body">
          {item.aliases?.length && <p className="meta">术语别名 · {item.aliases.join('、')}</p>}
          <p>{item.text}</p>
          {item.truncated && <small>已按预算截取相关片段</small>}
          <div className="reason">
            <b>入选原因</b>
            {item.reasons?.map((r, i) => (
              <span key={i}>{r}</span>
            ))}
            {item.score != null && <span>排序得分 {item.score.toFixed(2)}</span>}
          </div>
          {item.session_title && (
            <div className="hint truncate">
              {item.agent_name || '历史'} · {item.session_title}
            </div>
          )}
          <button
            className="link"
            onClick={() =>
              item.type === 'workspace'
                ? showPanel('files')
                : open({ type: item.type === 'memory' ? 'versions' : 'source', id: item.id })
            }
          >
            <Link2 size={13} />
            {item.type === 'workspace' ? '查看文件' : '追溯来源'}
          </button>
        </div>
      )}
    </section>
  )
}
function CallCosts({ trace }: { trace: Trace }) {
  const { open } = useHub()
  const calls = trace.calls
  if (!calls.length || !calls.every((call) => call.usage.astra)) return null
  const total = calls.reduce((sum, c) => sum + c.usage.astra!.input, 0)
  const reported = calls.every((c) => c.usage.input_tokens != null)
    ? calls.reduce((sum, c) => sum + (c.usage.input_tokens || 0), 0)
    : null
  return (
    <div className="panel-block call-costs">
      <details open={calls.length > 1}>
        <summary>整轮输入 · 约 {total.toLocaleString()} tokens</summary>
        <p className="hint">含指令、请求、证据与工具反馈。多次调用会重复计入相同内容。</p>
        {calls.map((c) => {
          const cost = c.usage.astra!
          return (
            <div className="cost-turn" key={c.id}>
              <div className="row">
                <b>第 {c.ordinal} 次</b>
                <span className="grow" />
                <span>输入约 {cost.input.toLocaleString()}</span>
              </div>
              {!!cost.results.length && (
                <p className="hint">其中工具反馈约 {cost.feedback.toLocaleString()}</p>
              )}
              {cost.results.map((item, i) => (
                <button
                  type="button"
                  key={i}
                  className="cost-line"
                  onClick={() => open({ type: 'trace', id: trace.id })}
                >
                  <span className="row">
                    <span className={item.ok ? '' : 'amber-ink'}>
                      {label(item.tool)}
                      {item.ok === false ? ' · 失败' : item.ok == null ? ' · 截短' : ''}
                    </span>
                    <span className="grow" />
                    <span>{item.tokens.toLocaleString()}</span>
                  </span>
                  {item.path && (
                    <span className="truncate" title={item.path}>
                      {item.path}
                    </span>
                  )}
                  {item.offset != null && (
                    <span>
                      字符 {item.offset}–{item.next_offset}
                      {item.truncated ? ' · 仍有后文' : ''}
                    </span>
                  )}
                  {item.sha256 && (
                    <span className="truncate" title={item.sha256}>
                      SHA-256 · {item.sha256.slice(0, 12)}…
                    </span>
                  )}
                </button>
              ))}
            </div>
          )
        })}
        {reported != null && (
          <p className="hint">
            运行时报告输入 {reported.toLocaleString()} tokens。模板和分词不同会产生差异。
          </p>
        )}
      </details>
    </div>
  )
}

function Inspector() {
  const { trace, session, url, agent, open, inspect } = useHub()
  const [preview, setPreview] = useState<Packet>()
  const [query, setQuery] = useState(''),
    [error, setError] = useState('')
  const [mode, change] = useState<'actual' | 'preview'>('actual')
  const packet = mode === 'actual' ? trace?.context : preview
  const items = packet?.items || []
  const retired = packet?.retired || []
  const stale = mode === 'actual' ? trace?.stale || [] : []
  const used = packet?.used || 0
  const budget = packet?.budget || agent?.budget || 3200
  async function calculate() {
    if (!session) return
    try {
      setError('')
      setPreview(await api<Packet>(url + '/preview', { session_id: session.id, query }))
    } catch (e) {
      setError((e as Error).message)
    }
  }
  useEffect(() => {
    setPreview(undefined)
    change('actual')
    setQuery('')
  }, [session?.id, trace?.id])
  return (
    <div className="panel-scroll inspector" key={trace?.id || session?.id}>
      <div className="panel-block">
        <div className="panel-title">
          <b>上下文检查器</b>
          <span className="grow" />
          {agent && (
            <button className="link subtle" onClick={() => open({ type: 'agent', agent })}>
              调整预算
            </button>
          )}
        </div>
        <div className="segmented wide-buttons">
          <button aria-pressed={mode === 'actual'} onClick={() => change('actual')}>
            实际注入
          </button>
          <button disabled={!agent} aria-pressed={mode === 'preview'} onClick={() => change('preview')}>
            模拟检索
          </button>
        </div>
        {mode === 'preview' && (
          <form
            className="preview-query"
            onSubmit={(e) => {
              e.preventDefault()
              void calculate()
            }}
          >
            <textarea
              aria-label="预览检索词"
              rows={3}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="输入待执行任务，只检索，不调用模型…"
            />
            <button className="btn" disabled={!query.trim()}>
              <ScanSearch size={14} />
              预览结果
            </button>
          </form>
        )}
        {error && <div className="warn">{error}</div>}
        {mode === 'actual' && trace && session?.last_run_id !== trace.id && (
          <button className="link" onClick={() => session?.last_run_id && inspect(session.last_run_id)}>
            返回最近一次执行
          </button>
        )}
        {packet?.as_of && (
          <>
            <div className="budget">
              <div className="row">
                <b>
                  {used.toLocaleString()}
                  <small> / {budget.toLocaleString()}</small>
                </b>
                <span className="grow" />
                <span>{Math.round((used / budget) * 100)}%</span>
              </div>
              <div className="meter">
                {items.map((i) => (
                  <i
                    key={i.id}
                    className={'item-' + i.type}
                    style={{ width: (i.tokens / budget) * 100 + '%' }}
                  />
                ))}
              </div>
              <p className="hint">初始上下文 · 估算 tokens</p>
            </div>
            <div className="packet-detail">
              <span>{formatDate(packet.as_of, true)}</span>
              <span>{items.filter((i) => i.cross_session).length} 条跨会话</span>
            </div>
            {packet.workspace_used && (
              <p className="lock-hint">
                <LockKeyhole size={12} />
                本轮使用了工作区信息，派生内容需文件读取权限。
              </p>
            )}
            {packet.restricted && (
              <p className="lock-hint">
                <LockKeyhole size={12} />
                本轮包含受限信息，回复将继承来源的可见条件。
              </p>
            )}
            {mode === 'actual' && trace && (
              <div className="row trace-buttons">
                <button
                  className="btn small"
                  onClick={() => open({ type: 'trace', id: trace.id, section: 'prompt' })}
                >
                  <Code2 size={14} />
                  原始提示
                </button>
                <button className="btn small" onClick={() => open({ type: 'trace', id: trace.id })}>
                  <SquareTerminal size={14} />
                  执行记录
                </button>
              </div>
            )}
          </>
        )}
      </div>
      {!packet?.as_of ? (
        <Empty icon={<ScanSearch size={22} />} title={mode === 'actual' ? '尚无执行快照' : '先预览，再执行'}>
          {mode === 'actual'
            ? '发送消息后，可在这里查看本轮选入的证据、来源和预算。'
            : '预览来自真实项目数据，不会创建会话记录。'}
        </Empty>
      ) : (
        <>
          <div className="panel-block">
            <div className="panel-title">
              <b>初始证据</b>
              <span className="number">{items.length}</span>
            </div>
            {items.length ? (
              items.map((item, i) => (
                <EvidenceRow
                  key={item.id}
                  item={item}
                  index={i}
                  stale={stale.some((v) => v.id === item.id)}
                />
              ))
            ) : (
              <p className="hint">本轮未选入项目证据。</p>
            )}
          </div>
          {packet.tool_context?.map((result, key) => (
            <div className="panel-block" key={key}>
              <div className="panel-title">
                <b>主动检索 · {result.query}</b>
              </div>
              <p className="hint">
                追加 {result.used} / {result.budget} 个估算 tokens
              </p>
              {result.items.map((item, i) => (
                <EvidenceRow
                  key={item.id}
                  item={item}
                  index={i}
                  stale={stale.some((v) => v.id === item.id)}
                />
              ))}
            </div>
          ))}
          {mode === 'actual' && trace && <CallCosts trace={trace} />}
          <div className="panel-block">
            <details>
              <summary>未采用的候选项 · {packet.omitted?.length || 0}</summary>
              {packet.omitted?.map((x) => (
                <div key={x.id} className="omitted">
                  <b>{x.title}</b>
                  <p>{x.reason}</p>
                </div>
              ))}
            </details>
            <details>
              <summary>近期失效与分歧 · {retired.length}</summary>
              {retired.map((x) => (
                <button
                  key={x.id}
                  className="history-line"
                  onClick={() => open({ type: 'versions', id: x.id })}
                >
                  <span className="truncate grow">
                    {x.title} · v{x.version}
                  </span>
                  <small>{label(x.state)}</small>
                </button>
              ))}
            </details>
          </div>
        </>
      )}
    </div>
  )
}

function Files() {
  const { url, state, tick, act } = useHub()
  const { project } = state
  const [path, folder] = useState(''),
    [file, read] = useState('')
  const [offset, seek] = useState(0)
  const { value: listing, error } = useRemote<FileEntry[]>(url + '/files' + params({ path }), tick)
  const preview = useRemote<{
    path: string
    sha256: string
    text: string
    truncated: boolean
    next_offset: number
  }>(file ? url + '/files' + params({ path: file, read: true, offset }) : null, tick)
  const parent = path.split('/').slice(0, -1).join('/')
  function back() {
    if (file) read('')
    else folder(parent)
    seek(0)
  }
  return (
    <div className="panel-scroll files">
      <div className="panel-block">
        <div className="panel-title">
          {project.git ? <FolderGit2 size={16} /> : <Folder size={16} />}
          <b className="truncate">{project.name}</b>
          <span className="grow" />
          {project.git === 1 && (
            <span className="branch">
              <GitBranch size={12} />
              {project.branch || 'Git'}
            </span>
          )}
          <IconButton
            title="刷新工作区"
            onClick={() => void act(() => api(url + '/refresh', {}), '已刷新目录')}
          >
            <RefreshCw size={15} />
          </IconButton>
        </div>
        <div className="row">
          <p className="hint path">{project.root}</p>
          <CopyButton text={project.root} />
        </div>
      </div>
      <div className="file-list">
        {(path || file) && (
          <div className="file-breadcrumb">
            <IconButton title="上一级" onClick={back}>
              <ArrowLeft size={15} />
            </IconButton>
            <b className="truncate grow" title={file || path}>
              {file || path}
            </b>
            <CopyButton text={file || path} />
          </div>
        )}
        {file ? (
          preview.value ? (
            <>
              <p className="hint truncate">SHA-256 · {preview.value.sha256}</p>
              <pre className="file-body">{preview.value.text}</pre>
              <div className="row">
                {offset > 0 && (
                  <button className="btn small" onClick={() => seek(0)}>
                    回到开头
                  </button>
                )}
                {preview.value.truncated && (
                  <button className="btn small" onClick={() => seek(preview.value!.next_offset)}>
                    下一段
                  </button>
                )}
              </div>
            </>
          ) : (
            <Loading error={preview.error} />
          )
        ) : listing ? (
          listing.length ? (
            listing.map((f) => (
              <button
                className="file-row"
                key={f.path}
                onClick={() => (f.kind === 'dir' ? folder(f.path) : read(f.path))}
              >
                {f.kind === 'dir' ? <Folder size={16} /> : <FileText size={15} />}
                <span className="truncate grow">{f.name}</span>
                {f.kind === 'dir' ? (
                  <ChevronRight size={13} />
                ) : (
                  <small>{f.size < 1024 ? f.size + ' B' : (f.size / 1024).toFixed(1) + ' KB'}</small>
                )}
              </button>
            ))
          ) : (
            <Empty title="工作区为空" icon={<File size={21} />}>
              这里列出可访问的项目文件。
            </Empty>
          )
        ) : (
          <Loading error={error} />
        )}
      </div>
    </div>
  )
}
