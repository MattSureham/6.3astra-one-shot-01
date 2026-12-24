import { useState } from 'react'
import {
  ArrowRight,
  BookMarked,
  Braces,
  Check,
  ChevronRight,
  FileCode2,
  GitPullRequestArrow,
  History,
  Link2,
  Pencil,
  ScanEye,
  ShieldAlert,
  Trash2,
  Wrench,
  X,
} from 'lucide-react'
import { api, categories, formatDate, kinds, label, toolScopes, useRemote } from './api'
import { useHub } from './context'
import { Frame } from './Dialogs'
import { Access, CopyButton, Form, Json, Loading, Options, Status, Tag, Toggle } from './ui'
import type { Approval, Evidence, Memory, Source, Trace } from './types'

export function Visibility({ value, set }: { value: string[]; set: (value: string[]) => void }) {
  const { state } = useHub()
  const selection = value.length === 0 ? 'all' : value.includes('owner') ? 'owner' : value[0].split(':')[0]
  const [mode, choose] = useState(selection)
  const roles = Array.from(new Set(state.agents.map((a) => a.role)))
  const options =
    mode === 'agent'
      ? state.agents.map((a) => ({ value: 'agent:' + a.id, name: a.name }))
      : mode === 'task'
        ? state.tasks.map((t) => ({ value: 'task:' + t.id, name: t.title }))
        : roles.map((r) => ({ value: 'role:' + r, name: r }))
  const modes = {
    all: '项目内所有 Agent',
    workspace: '具备工作区读取权限的 Agent',
    agent: '仅指定 Agent',
    role: '按角色',
    task: '仅指定任务',
    owner: '仅本人，不向 Agent 提供',
  }
  return (
    <div className="field">
      <label>
        可见范围
        <select
          aria-label="可见范围"
          value={mode}
          onChange={(e) => {
            const next = e.target.value
            choose(next)
            set(
              next === 'all'
                ? []
                : next === 'workspace'
                  ? ['workspace:read']
                  : next === 'agent'
                    ? ['agent:' + state.agents[0].id]
                    : next === 'role'
                      ? ['role:' + roles[0]]
                      : next === 'task'
                        ? ['task:' + state.tasks[0].id]
                        : ['owner'],
            )
          }}
        >
          {Object.entries(modes).map(([id, text]) => (
            <option
              value={id}
              key={id}
              disabled={
                ((id === 'agent' || id === 'role') && !state.agents.length) ||
                (id === 'task' && !state.tasks.length)
              }
            >
              {text}
            </option>
          ))}
        </select>
      </label>
      {!['all', 'owner', 'workspace'].includes(mode) && (
        <div className="audience-grid">
          {options.map((o) => (
            <label className="check" key={o.value}>
              <input
                type="checkbox"
                checked={value.includes(o.value)}
                onChange={(e) => {
                  if (e.target.checked) set([...value.filter((v) => v !== 'owner'), o.value])
                  else {
                    const next = value.filter((v) => v !== o.value)
                    set(next.length ? next : ['owner'])
                  }
                }}
              />
              <span className="truncate">{o.name}</span>
            </label>
          ))}
          {value[0] === 'owner' && <p className="hint">未选择成员时仅本人可见。</p>}
        </div>
      )}
      {mode === 'task' && <small>仅指定任务的负责人在执行该任务时可以检索。</small>}
    </div>
  )
}
function localTime(value?: string | null) {
  if (!value) return ''
  const d = new Date(value)
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
export function MemoryEditor({
  original,
  source,
  resolve,
}: {
  original?: Memory
  source?: Evidence
  resolve?: Memory
}) {
  const { url, dismiss, close, notify, refresh, open } = useHub()
  const initial = resolve || original
  const [key, name] = useState(initial?.title || '')
  const [text, write] = useState(initial?.text || source?.text || '')
  const [kind, type] = useState(initial?.kind || (source ? 'unverified' : 'fact'))
  const [category, group] = useState(initial?.category || 'note')
  const [alternativeNames, rename] = useState(initial?.metadata.aliases?.join('，') || '')
  const glossary = category === 'term' && kind === 'fact'
  const aliases = glossary
    ? Array.from(
        new Set(
          alternativeNames
            .split(/[，,、\n]/)
            .map((v) => v.trim())
            .filter(Boolean),
        ),
      )
    : []
  const [reason, explain] = useState(''),
    [until, end] = useState(localTime(initial?.expires_at))
  const [pinned, pin] = useState(!!initial?.pinned)
  const [audience, allow] = useState(initial?.audience || source?.audience || [])
  const inherited = initial?.audience || source?.audience || []
  const widened = !!inherited.length && (!audience.length || audience.some((v) => !inherited.includes(v)))
  const [confirmed, confirm] = useState(false)
  const same =
    !!original &&
    !resolve &&
    original.text === text &&
    original.kind === kind &&
    original.category === category &&
    JSON.stringify(original.metadata.aliases || []) === JSON.stringify(aliases) &&
    !!original.pinned === pinned &&
    localTime(original.expires_at) === until &&
    original.audience.join('|') === audience.join('|')
  return (
    <Frame
      title={resolve ? '采用冲突版本' : original ? '修订项目记忆' : '添加项目记忆'}
      caption={
        initial
          ? '保存后生成新版本，旧版本与证据可继续追溯。'
          : '使用稳定、具体的标题，方便发现重复或矛盾的记录。'
      }
    >
      <Form
        close={close}
        ok={resolve ? '解决冲突' : original ? '保存新版本' : '保存记忆'}
        disabled={
          same ||
          !key.trim() ||
          !text.trim() ||
          !!(initial && !reason.trim()) ||
          (widened && !confirmed) ||
          aliases.length > 8
        }
        submit={async () => {
          const result = await api<Memory & { outcome: string }>(url + '/memory', {
            key,
            text,
            kind,
            category,
            aliases,
            reason,
            audience,
            pinned,
            expires_at: until ? new Date(until).toISOString() : null,
            expected_id: original?.id,
            source_id: source?.id || resolve?.id || original?.id,
            resolve_id: resolve?.id,
          })
          await refresh()
          dismiss()
          if (result.outcome === 'conflict') {
            open({ type: 'versions', id: result.id })
            notify('检测到版本冲突。已保留两个版本。', true)
          } else notify(result.outcome === 'duplicate' ? '内容相同，已补充来源' : '记忆已保存')
        }}
      >
        <label>
          知识标题
          <input
            required
            data-focus
            maxLength={160}
            value={key}
            onChange={(e) => name(e.target.value)}
            disabled={!!initial}
            placeholder="例如，认证模块的会话策略"
          />
        </label>
        <div className="two-cols">
          <label>
            知识性质
            <select value={kind} onChange={(e) => type(e.target.value)}>
              <Options values={kinds} />
            </select>
          </label>
          <label>
            分类
            <select value={category} onChange={(e) => group(e.target.value)}>
              <Options values={categories} />
            </select>
          </label>
        </div>
        {glossary && (
          <label>
            术语别名 <span className="optional">选填</span>
            <input
              value={alternativeNames}
              onChange={(e) => rename(e.target.value)}
              placeholder="例如，单点登录，SSO，Single Sign-On"
              maxLength={650}
            />
            <small className={aliases.length > 8 ? 'amber-ink' : ''}>
              用逗号分隔，最多 8 个。检索完整名称或任一别名时，也会查找其他称呼。
            </small>
          </label>
        )}
        <label>
          内容
          <textarea
            rows={5}
            required
            maxLength={20000}
            value={text}
            onChange={(e) => write(e.target.value)}
            placeholder="记录结论及必要的证据…"
          />
        </label>
        <label>
          {initial ? '修订原因（必填）' : '决策依据或来源（选填）'}
          <input
            required={!!initial}
            maxLength={4000}
            value={reason}
            onChange={(e) => explain(e.target.value)}
            placeholder={initial ? '为什么要修订此项知识？' : '证据、相关文件或最新共识'}
          />
        </label>
        {source && <p className="hint">将关联原始消息 · {formatDate(source.created_at, true)}</p>}
        <Visibility
          value={audience}
          set={(v) => {
            allow(v)
            confirm(false)
          }}
        />
        {widened && (
          <label className="check callout">
            <input type="checkbox" checked={confirmed} onChange={(e) => confirm(e.target.checked)} />
            我已核对内容，确认向新增对象共享此版本。
          </label>
        )}
        <label>
          有效期 <span className="optional">留空表示持续有效</span>
          <input type="datetime-local" value={until} onChange={(e) => end(e.target.value)} />
        </label>
        <Toggle
          value={pinned}
          onChange={pin}
          title="置顶项目上下文"
          detail="在可见权限和上下文预算内优先注入。"
        />
      </Form>
    </Frame>
  )
}
function Revoke({ memory, cancel }: { memory: Memory; cancel: () => void }) {
  const { url, refresh, dismiss, notify } = useHub()
  const [reason, write] = useState('')
  return (
    <Frame title={memory.state === 'conflict' ? '拒绝此提案' : '撤销当前记忆'}>
      <Form
        submit={async () => {
          await api(url + '/memory/' + memory.id + '/revoke', { reason })
          await refresh()
          dismiss()
          notify('版本已撤销，历史证据仍保留')
        }}
        close={cancel}
        disabled={!reason.trim()}
        ok="确认撤销"
      >
        <p>
          {memory.title} · v{memory.version}
        </p>
        <label>
          撤销原因
          <textarea required rows={4} data-focus value={reason} onChange={(e) => write(e.target.value)} />
        </label>
      </Form>
    </Frame>
  )
}
export function Versions({ id }: { id: string }) {
  const { url, state, tick, open } = useHub()
  const { value, error } = useRemote<Memory[]>(url + '/memory/' + id, tick)
  const [revoking, revoke] = useState<Memory>()
  const active = value?.find((v) => v.state === 'active')
  if (revoking) return <Revoke memory={revoking} cancel={() => revoke(undefined)} />
  return (
    <Frame title="记忆版本与来源" caption="失效版本与冲突项不会作为当前知识注入。">
      <div className="form-content version-stack">
        {!value ? (
          <Loading error={error} />
        ) : (
          value.map((v) => (
            <section key={v.id} className={'revision ' + v.state + (v.id === id ? ' focus' : '')}>
              <div className="row">
                <span className="version">v{v.version}</span>
                <Tag kind={v.kind} />
                <Status state={v.state} />
                <span className="grow" />
                <Access state={state} audience={v.audience} />
              </div>
              <h3>{v.title}</h3>
              {v.metadata.aliases?.length && <p className="meta">别名 · {v.metadata.aliases.join('、')}</p>}
              <p className="plain">{v.text}</p>
              <p className="meta">
                {categories[v.category]} · {formatDate(v.created_at, true)} {v.pinned ? ' · 置顶' : ''}
              </p>
              {v.expires_at && <p className="meta">有效至 {formatDate(v.expires_at, true)}</p>}
              {v.reason && <div className="decision-note">{v.reason}</div>}
              {v.change_reason && (
                <div className="decision-note retired">
                  {label(v.state)} · {v.change_reason}
                </div>
              )}
              <details open={v.id === id}>
                <summary>来源证据 · {v.source_count}</summary>
                {v.sources?.map((s) => (
                  <div key={s.id} className="citation">
                    <Link2 size={14} />
                    <div className="grow">
                      <b>{s.actor_name || '用户'}</b> · {formatDate(s.created_at, true)}
                      <p>{s.note}</p>
                    </div>
                    {s.item_id && (
                      <button
                        className="link"
                        onClick={() =>
                          open(
                            { type: s.item_id?.startsWith('mem_') ? 'versions' : 'source', id: s.item_id! },
                            true,
                          )
                        }
                      >
                        查看
                        <ChevronRight size={13} />
                      </button>
                    )}
                  </div>
                ))}
              </details>
              {['conflict', 'active'].includes(v.state) && (
                <div className="row version-actions">
                  <button className="link danger" onClick={() => revoke(v)}>
                    <Trash2 size={13} />
                    {v.state === 'conflict' ? '拒绝提案' : '撤销'}
                  </button>
                  <span className="grow" />
                  {v.state === 'conflict' ? (
                    <button
                      className="btn small"
                      onClick={() => open({ type: 'note', original: active, resolve: v }, true)}
                    >
                      采用此版本
                    </button>
                  ) : (
                    <button className="btn small" onClick={() => open({ type: 'note', original: v }, true)}>
                      <Pencil size={13} />
                      编辑或核实
                    </button>
                  )}
                </div>
              )}
            </section>
          ))
        )}
      </div>
    </Frame>
  )
}

export function SourceView({ id }: { id: string }) {
  const { url, state, open, goSession } = useHub()
  const { value, error } = useRemote<Source>(url + '/sources/' + id)
  const item = value?.item
  return (
    <Frame title="知识来源" wide>
      <div className="form-content">
        {!item ? (
          <Loading error={error} />
        ) : (
          <>
            <div className="row">
              <b>{item.title}</b>
              <span className="grow" />
              <Access state={state} audience={item.audience} />
              <CopyButton text={item.text} />
            </div>
            <div className="meta">
              {label(item.role || item.type)} · {formatDate(item.created_at, true)} · {item.id}
            </div>
            {item.excluded && <div className="warn">{label(item.excluded)} · 仅保留用于追溯</div>}
            <pre className="raw source-text">{item.text}</pre>
            <div className="row wrap">
              {item.session_id && (
                <button
                  className="btn"
                  onClick={() => goSession(item.session_id!, item.type === 'message' ? item.id : '')}
                >
                  <History size={15} />
                  定位到会话
                </button>
              )}
              {item.run_id && (
                <button className="btn" onClick={() => open({ type: 'trace', id: item.run_id! }, true)}>
                  <FileCode2 size={15} />
                  检查执行记录
                </button>
              )}
              {item.type === 'message' && (
                <button className="btn" onClick={() => open({ type: 'note', source: item }, true)}>
                  <BookMarked size={15} />
                  记入项目记忆
                </button>
              )}
              {item.type === 'memory' && (
                <button className="btn" onClick={() => open({ type: 'versions', id }, true)}>
                  版本历史
                </button>
              )}
            </div>
            {value?.origin && (
              <details>
                <summary>
                  导入原文 · {value.origin.filename} · 第 {value.origin.line} 行
                </summary>
                <Json value={value.origin.raw} />
              </details>
            )}
            {!!value?.parents.length && (
              <div className="source-parents">
                <b>引用的上游证据</b>
                {value.parents.map((p) => (
                  <button
                    key={p.id}
                    className="history-line"
                    onClick={() =>
                      open({ type: p.type === 'memory' ? 'versions' : 'source', id: p.id }, true)
                    }
                  >
                    <span className="truncate grow">
                      {label(p.type)} · {p.title}
                    </span>
                    {p.excluded && <Tag text={label(p.excluded)} />}
                    <ChevronRight size={14} />
                  </button>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </Frame>
  )
}

const eventNames: Record<string, string> = {
  'provider.confirmed': '已确认提供方',
  'run.queued': '进入队列',
  'run.running': '开始执行',
  'call.started': '调用模型',
  'run.completed': '执行完成',
  'run.failed': '执行失败',
  'run.interrupted': '执行中断',
  'run.stopping': '正在中断',
  'tool.request': '调用工具',
  'tool.result': '工具结果',
  'approval.pending': '等待授权',
  'approval.approved': '已批准',
  'approval.rejected': '已拒绝',
  'approval.conflict': '写入冲突',
  'memory.active': '记录知识',
  'memory.conflict': '知识冲突',
  'task.created': '创建任务',
  'task.changed': '任务更新',
  delegated: '委派执行',
  usage: '模型用量',
  message: '会话消息',
  status: '运行时状态',
}
export function TraceView({ id, section = 'events' }: { id: string; section?: 'prompt' | 'events' }) {
  const { url, tick, open, trace, inspect, dismiss, setPage, goSession, session } = useHub()
  const [tab, change] = useState(section)
  const { value, error } = useRemote<Trace>(trace?.id === id ? null : url + '/runs/' + id, tick)
  const data = trace?.id === id ? trace : value
  return (
    <Frame
      title="执行详情"
      wide
      caption={
        data
          ? label(data.runtime) + ' · ' + data.model + ' · ' + formatDate(data.created_at, true)
          : undefined
      }
    >
      {!data ? (
        <Loading error={error} />
      ) : (
        <>
          <div className="trace-tabs">
            <div className="segmented">
              <button aria-pressed={tab === 'events'} onClick={() => change('events')}>
                <Wrench size={14} />
                执行记录
              </button>
              <button aria-pressed={tab === 'prompt'} onClick={() => change('prompt')}>
                <Braces size={14} />
                提示与输出
              </button>
            </div>
            <span className="grow" />
            <button
              className="link"
              onClick={() => {
                dismiss()
                if (session?.id !== data.session_id) goSession(data.session_id)
                setPage('chat')
                inspect(id)
              }}
            >
              检查上下文 <ArrowRight size={13} />
            </button>
          </div>
          <div className="form-content trace-list">
            <div className="row">
              <Status state={data.state} />
              <span className="tag">{toolScopes[data.config?.tool_scope || 'all'].name}</span>
              <span className="meta truncate">{data.id}</span>
              <CopyButton text={data.id} />
            </div>
            {!!data.error && <div className="warn">{data.error}</div>}
            {data.approvals
              .filter((a) => a.state === 'uncertain')
              .map((approval) => (
                <div className="warn" key={approval.id}>
                  执行在写入期间中断，文件可能已经改变。
                  <button className="link" onClick={() => open({ type: 'approval', id: approval.id }, true)}>
                    核对文件
                  </button>
                </div>
              ))}
            {data.stale.length > 0 && (
              <div className="warn">
                此记录引用了 {data.stale.length} 条现已失效的证据。下方保留当时实际使用的内容。
              </div>
            )}
            {tab === 'events' ? (
              <div className="event-track">
                {data.events.map((e) => (
                  <details key={e.seq} open={e.kind === 'tool.result'}>
                    <summary>
                      <time>{formatDate(e.created_at, true).split(' ').at(-1)}</time>
                      <b>{eventNames[e.kind] || e.kind}</b>
                      <span className="truncate">
                        {e.data.tool ? label(e.data.tool) : e.data.text || e.data.error || ''}
                      </span>
                    </summary>
                    <Json value={e.data} />
                    {e.kind === 'delegated' && typeof e.data.run_id === 'string' && (
                      <button
                        className="link"
                        onClick={() => open({ type: 'trace', id: String(e.data.run_id) }, true)}
                      >
                        查看子任务执行
                      </button>
                    )}
                    {e.kind.startsWith('approval.') && e.data.id && (
                      <button
                        className="link"
                        onClick={() => open({ type: 'approval', id: e.data.id! }, true)}
                      >
                        查看审批
                      </button>
                    )}
                  </details>
                ))}
              </div>
            ) : (
              <>
                <p className="hint">
                  每次调用使用独立进程或请求。展示 Astra 交给适配器的完整文本。运行时可能附加自己的系统消息。
                </p>
                {data.calls.map((c) => (
                  <div key={c.id} className="call">
                    <div className="row">
                      <b>调用 {c.ordinal}</b>
                      <span className="grow" />
                      <small>
                        {c.usage.input_tokens != null
                          ? '运行时报告 · 输入 ' +
                            c.usage.input_tokens +
                            ' / 输出 ' +
                            c.usage.output_tokens +
                            ' tokens'
                          : '无运行时用量'}
                      </small>
                    </div>
                    <details open>
                      <summary>完整提示</summary>
                      <CopyButton text={c.prompt} />
                      <Json value={c.prompt} />
                    </details>
                    <details open>
                      <summary>输出</summary>
                      <CopyButton text={c.output} />
                      <Json value={c.output} />
                    </details>
                  </div>
                ))}
              </>
            )}
          </div>
        </>
      )}
    </Frame>
  )
}
type Comparison = {
  current_sha256: string
  proposed_sha256: string
  matches_baseline: boolean
  matches_proposal: boolean
  checked_at: string
}

function CompareFile({ approval }: { approval: Approval }) {
  const [reading, lock] = useState(false)
  const [result, update] = useState<Comparison>()
  const [error, fail] = useState('')
  const { url } = useHub()
  async function compare() {
    lock(true)
    fail('')
    update(undefined)
    try {
      update(await api<Comparison>(url + '/approvals/' + approval.id + '/check'))
    } catch (e) {
      fail((e as Error).message)
    } finally {
      lock(false)
    }
  }
  return (
    <section className="disk-check">
      <button type="button" className="link" onClick={() => void compare()} disabled={reading}>
        <ScanEye size={15} />
        {reading ? '正在核对…' : result ? '重新核对当前文件' : '核对当前文件'}
      </button>
      {approval.state === 'uncertain' && (
        <p className="warn">
          写入时服务中断。请先检查实际文件，再决定是否重试。核对结果只反映当前内容，无法证明由谁写入。
        </p>
      )}
      {error && (
        <p role="alert" className="warn">
          {error}
        </p>
      )}
      {result && (
        <div role="status">
          <p>
            <b>
              {result.matches_proposal
                ? '当前内容与提案一致'
                : !result.current_sha256
                  ? '当前文件不存在'
                  : result.matches_baseline
                    ? '当前内容与原版一致'
                    : '当前内容与提案、原版均不同'}
            </b>{' '}
            <span className="meta"> · {formatDate(result.checked_at, true)}</span>
          </p>
          <p className="meta path">提案 SHA-256 · {result.proposed_sha256}</p>
          {result.current_sha256 && <p className="meta path">文件 SHA-256 · {result.current_sha256}</p>}
          <p className="hint">仅核对当前磁盘内容，审批状态保持不变。</p>
        </div>
      )}
    </section>
  )
}

export function ApprovalView({ id }: { id: string }) {
  const { url, tick, refresh, notify, dismiss, state } = useHub()
  const { value, error } = useRemote<Approval>(url + '/approvals/' + id, tick)
  const [waiting, set] = useState(false)
  async function decide(approve: boolean) {
    set(true)
    try {
      const r = await api<{ ok: boolean; state: string; error?: string }>(url + '/approvals/' + id, {
        approve,
      })
      await refresh()
      notify(
        r.state === 'rejected' ? '已拒绝写入' : r.ok ? '已写入工作区' : r.error || '写入失败',
        r.state !== 'rejected' && !r.ok,
      )
      dismiss()
    } catch (e) {
      notify((e as Error).message, true)
    } finally {
      set(false)
    }
  }
  return (
    <Frame title="审查文件变更" wide>
      {!value ? (
        <Loading error={error} />
      ) : (
        <>
          <div className="form-content">
            <div className="row">
              <GitPullRequestArrow size={18} />
              <b>{value.payload.path}</b>
              <span className="grow" />
              <Status state={value.state} />
            </div>
            <p className="hint">
              {state.agents.find((a) => a.id === value.agent_id)?.name} 申请
              {value.payload.base_sha256
                ? '替换文件。应用前会再次核对基线内容。'
                : '创建文件。工作区内已有同名文件时将停止写入。'}
            </p>
            {value.payload.restricted && (
              <div className="callout">
                <ShieldAlert size={18} />
                此轮包含受限信息。写入工作区后，其他有文件权限的成员可能读取内容。
              </div>
            )}
            <pre className="diff">
              {value.payload.diff.split('\n').map((line, i) => (
                <span
                  key={i}
                  className={
                    line.startsWith('+')
                      ? 'added'
                      : line.startsWith('-')
                        ? 'removed'
                        : line.startsWith('@@')
                          ? 'hunk'
                          : ''
                  }
                >
                  {line + '\n'}
                </span>
              ))}
            </pre>
            <details>
              <summary>完整新文件</summary>
              <Json value={value.payload.text} />
            </details>
            {!!value.payload.base_sha256 && (
              <p className="meta path">原版 SHA-256 · {value.payload.base_sha256}</p>
            )}
            <CompareFile approval={value} key={value.id + value.state} />
          </div>
          {value.state === 'pending' && (
            <footer className="modal-actions">
              <button className="btn" disabled={waiting} onClick={() => void decide(false)}>
                <X size={14} />
                拒绝
              </button>
              <button className="btn primary" disabled={waiting} onClick={() => void decide(true)}>
                <Check size={15} />
                批准并写入
              </button>
            </footer>
          )}
        </>
      )}
    </Frame>
  )
}
