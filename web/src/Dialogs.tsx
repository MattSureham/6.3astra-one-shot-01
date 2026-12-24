import { useState, type ReactNode } from 'react'
import {
  Archive,
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronRight,
  FileInput,
  FolderOpen,
  GitBranch,
  LockKeyhole,
  Moon,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Sun,
  TriangleAlert,
  Users,
} from 'lucide-react'
import { providerConsent, api, busy, formatDate, label, toolScopes, useRemote } from './api'
import { ToolScopeSelect } from './ToolScopeSelect'
import { useHub } from './context'
import { defaultConfig, ProjectStart } from './ProjectStart'
import {
  Avatar,
  Confirm,
  CopyButton,
  Form,
  IconButton,
  Loading,
  Modal,
  Options,
  RuntimeIcon,
  Status,
  Toggle,
} from './ui'
import type { Agent, AgentConfig, Session, Task, ToolScope, ImportResult } from './types'
import { ApprovalView, MemoryEditor, SourceView, TraceView, Versions, Visibility } from './Evidence'

export function Frame({
  title,
  children,
  wide,
  caption,
}: {
  title: string
  children: ReactNode
  wide?: boolean
  caption?: string
}) {
  const { close, dismiss, canBack } = useHub()
  return (
    <Modal
      title={title}
      wide={wide}
      caption={caption}
      close={dismiss}
      back={
        canBack && (
          <IconButton title="返回" onClick={close}>
            <ArrowLeft size={17} />
          </IconButton>
        )
      }
    >
      {children}
    </Modal>
  )
}

export function Dialogs() {
  const hub = useHub()
  const { overlay: o, close } = hub
  if (!o) return null
  switch (o.type) {
    case 'agent':
      return <AgentEditor existing={o.agent} />
    case 'session':
      return <SessionEditor aid={o.aid} />
    case 'rename':
      return <Rename session={o.session} />
    case 'switch':
      return <Switcher />
    case 'settings':
      return <Settings />
    case 'project':
      return (
        <Frame title="创建项目">
          <ProjectStart shared={hub} compact />
        </Frame>
      )
    case 'note':
      return <MemoryEditor original={o.original} source={o.source} resolve={o.resolve} />
    case 'versions':
      return <Versions id={o.id} />
    case 'source':
      return <SourceView id={o.id} />
    case 'trace':
      return <TraceView id={o.id} section={o.section} />
    case 'approval':
      return <ApprovalView id={o.id} />
    case 'task':
      return <NewTask parent={o.parent} target={o.agent} />
    case 'taskInfo':
      return <TaskInfo id={o.id} />
    case 'send':
      return <Peer initial={o.agent} />
    case 'import':
      return <Importer />
    case 'confirm':
      return <Confirm title={o.title} message={o.message} action={o.action} run={o.next} close={close} />
  }
}

function Switcher() {
  const { projects, state, choose, open, archive, dismiss } = useHub()
  return (
    <Frame title="切换项目" caption="每个项目有自己的工作区、会话与记忆库。">
      <div className="item-list">
        {projects.map((p) => (
          <button
            key={p.id}
            className="project-line"
            onClick={() => {
              if (p.id === state.project.id) dismiss()
              else choose(p.id)
            }}
          >
            <span className="project-icon">
              <FolderOpen size={18} />
            </span>
            <span className="grow truncate">
              <b>{p.name}</b>
              <small className="truncate">{p.root}</small>
            </span>
            {!!p.archived && <span className="tag">已归档</span>}
            {p.running ? <Status state="running" /> : null}
            {p.id === state.project.id ? <Check size={17} /> : <ChevronRight size={15} />}
          </button>
        ))}
      </div>
      <footer className="modal-actions">
        {!state.project.archived && (
          <button className="btn flat" onClick={() => archive('projects', state.project.id, true)}>
            归档当前项目
          </button>
        )}
        <span className="grow" />
        <button className="btn primary" onClick={() => open({ type: 'project' }, true)}>
          <Plus size={15} />
          新建项目
        </button>
      </footer>
    </Frame>
  )
}
function Settings() {
  const { state, theme, toggleTheme, runtimes, refreshRuntime, open, archive } = useHub()
  const p = state.project
  return (
    <Frame title="项目与运行时">
      <div className="form-content">
        <div className="setting-project">
          <div className="row">
            <FolderOpen size={16} />
            <b className="grow truncate">{p.name}</b>
            <IconButton title="重命名项目" onClick={() => open({ type: 'rename' }, true)}>
              <Pencil size={15} />
            </IconButton>
          </div>
          <div className="row">
            <span className="path muted grow">{p.root}</span>
            <CopyButton text={p.root} />
          </div>
          {!!p.git && (
            <span className="branch">
              <GitBranch size={13} />
              {p.branch || 'Git 仓库'}
            </span>
          )}
        </div>
        <button className="setting-line" onClick={toggleTheme}>
          {theme === 'dark' ? <Moon size={16} /> : <Sun size={16} />}外观
          <span className="grow" />
          {theme === 'dark' ? '深色' : '浅色'}
          <ChevronRight size={14} />
        </button>
        <div>
          <div className="row">
            <b className="grow">本机运行时</b>
            <button className="link" onClick={refreshRuntime}>
              <RefreshCw size={14} />
              重新检测
            </button>
          </div>
          <p className="hint">本地模式仅使用本机 Ollama 模型。检测可执行文件不会验证远程账号。</p>
        </div>
        <div>
          {runtimes.map((r) => (
            <div className="runtime-line" key={r.id}>
              <RuntimeIcon runtime={r.id} size={21} />
              <div className="grow">
                <b>
                  {r.name} <small>{r.version}</small>
                </b>
                <small>{r.detail}</small>
              </div>
              <span className={'tag ' + (r.available ? 'green' : '')}>
                {r.available ? '已检测' : '未安装'}
              </span>
            </div>
          ))}
        </div>
        <p className="hint">当前本地模型 · {runtimes[0]?.models.join('、') || '无'}</p>
        <button className="btn" onClick={() => open({ type: 'agent' }, true)}>
          <Plus size={15} />
          配置新 Agent
        </button>
        {!p.archived && (
          <button className="link danger" onClick={() => archive('projects', p.id, true)}>
            <Archive size={14} />
            归档项目
          </button>
        )}
      </div>
    </Frame>
  )
}
function Rename({ session }: { session?: Session }) {
  const { url, close, refresh, archive, state } = useHub()
  const [name, set] = useState(session?.title || state.project.name)
  return (
    <Frame title={session ? '会话设置' : '重命名项目'}>
      <Form
        ok="保存"
        close={close}
        disabled={!name.trim()}
        submit={async () => {
          await api(url + (session ? '/sessions/' + session.id : ''), { name }, 'PATCH')
          await refresh()
          close()
        }}
        extra={
          session && (
            <button
              type="button"
              className="link danger"
              onClick={() => archive('sessions', session.id, !session.archived)}
            >
              <Archive size={15} />
              {session.archived ? '恢复会话' : '归档会话'}
            </button>
          )
        }
      >
        <label>
          {session ? '会话标题' : '项目名称'}
          <input data-focus required maxLength={96} value={name} onChange={(e) => set(e.target.value)} />
        </label>
        {session && (
          <div className="row muted">
            {session.private ? <LockKeyhole size={15} /> : <Users size={15} />}
            {session.private ? '私密会话' : '项目共享'} · {session.message_count} 条消息
          </div>
        )}
      </Form>
    </Frame>
  )
}

function AgentEditor({ existing }: { existing?: Agent }) {
  const { state, runtimes, url, close, refresh, notify, goSession, agentIndex, archive, refreshRuntime } =
    useHub()
  const [cfg, set] = useState<AgentConfig>(() => {
    if (!existing)
      return {
        ...defaultConfig(runtimes),
        name: '',
        role: '协作者',
        orchestrator: !state.agents.some((a) => a.orchestrator && !a.archived),
        instructions: '',
      }
    const { name, role, instructions, model, runtime, provider, access, budget, orchestrator } = existing
    return {
      name,
      role,
      instructions,
      model,
      runtime,
      provider,
      access,
      budget,
      orchestrator: !!orchestrator,
    }
  })
  function patch(values: Partial<AgentConfig>) {
    set({ ...cfg, ...values })
  }
  const [consent, allow] = useState(existing?.provider === 'configured')
  const adapter = runtimes.find((r) => r.id === cfg.runtime)
  const configured = cfg.provider === 'configured'
  const running = existing && state.sessions.some((s) => s.agent_id === existing.id && busy(s.state))
  const models = adapter?.models || []
  const missing = !adapter?.available || (!configured && !models.includes(cfg.model))
  const capabilities = { none: '无文件权限', read: '只读文件', review: '编辑需逐次审批' }
  return (
    <Frame
      title={existing ? 'Agent 设置' : '创建 Agent'}
      caption={existing ? '配置更新会应用于此 Agent 的后续执行。' : '新建角色并开启独立会话。'}
    >
      <Form
        ok={existing ? '保存更改' : '创建并开始会话'}
        close={close}
        disabled={
          !!running || !cfg.name.trim() || !cfg.role.trim() || !cfg.model.trim() || (configured && !consent)
        }
        extra={
          existing && (
            <button
              type="button"
              className="link danger"
              onClick={() => archive('agents', existing.id, !existing.archived)}
            >
              <Archive size={15} />
              {existing.archived ? '恢复 Agent' : '归档 Agent'}
            </button>
          )
        }
        submit={async () => {
          const a = await api<Agent>(
            url + '/agents' + (existing ? '/' + existing.id : ''),
            cfg,
            existing ? 'PUT' : 'POST',
          )
          if (!existing) {
            const s = await api<Session>(url + '/sessions', { agent_id: a.id })
            await refresh()
            goSession(s.id)
          } else {
            await refresh()
            close()
          }
          notify(existing ? '配置已保存' : '已创建 ' + a.name)
        }}
      >
        <div className="agent-fields">
          <Avatar index={existing ? agentIndex(existing.id) : state.agents.length} size={42} />
          <label>
            名称
            <input
              data-focus
              required
              value={cfg.name}
              maxLength={48}
              placeholder="Agent 名称"
              onChange={(e) => patch({ name: e.target.value })}
            />
          </label>
          <label>
            角色
            <input
              required
              maxLength={80}
              value={cfg.role}
              onChange={(e) => patch({ role: e.target.value })}
            />
          </label>
        </div>
        <label>
          系统指令
          <textarea
            rows={3}
            placeholder="职责、工作方式和输出要求…"
            value={cfg.instructions}
            maxLength={12000}
            onChange={(e) => patch({ instructions: e.target.value })}
          />
        </label>
        <div className="two-cols">
          <label>
            运行时
            <select
              value={cfg.runtime}
              onChange={(e) => {
                const r = runtimes.find((rt) => rt.id === e.target.value)!
                patch({
                  runtime: r.id,
                  provider: 'local',
                  model: r.models.includes(cfg.model) ? cfg.model : r.models[0] || 'qwen3.5:2b',
                })
                allow(false)
              }}
            >
              {runtimes.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name}
                  {r.available ? '' : ' · 未检测'}
                </option>
              ))}
            </select>
          </label>
          <label>
            模型提供方
            <select
              value={cfg.provider}
              onChange={(e) => {
                patch({
                  provider: e.target.value,
                  model: e.target.value === 'local' ? models[0] || 'qwen3.5:2b' : '',
                })
                allow(false)
              }}
            >
              <option value="local">本地 Ollama</option>
              {adapter?.providers.includes('configured') && (
                <option value="configured">CLI 已配置的服务</option>
              )}
            </select>
          </label>
        </div>
        <div className="field">
          <div className="row">
            <b className="grow">模型</b>
            <button type="button" className="link subtle" onClick={refreshRuntime}>
              <RefreshCw size={13} />
              检测
            </button>
          </div>
          {configured || !models.length ? (
            <input
              aria-label="模型"
              required
              maxLength={160}
              value={cfg.model}
              placeholder={cfg.runtime === 'opencode' ? 'provider/model' : '输入模型 ID'}
              onChange={(e) => patch({ model: e.target.value })}
            />
          ) : (
            <select aria-label="模型" value={cfg.model} onChange={(e) => patch({ model: e.target.value })}>
              {!models.includes(cfg.model) && <option value={cfg.model}>{cfg.model} · 未检测</option>}
              {models.map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          )}
          {missing && (
            <small className="amber-ink">
              {!adapter?.available
                ? adapter?.detail || '运行时未连接'
                : '请确保已启动 Ollama 并安装此模型，连接后重新检测。'}
            </small>
          )}
        </div>
        {configured && (
          <label className="check callout">
            <input type="checkbox" checked={consent} onChange={(e) => allow(e.target.checked)} />
            允许此 Agent 将任务和检索到的项目内容交给 CLI 已配置的提供方，可能产生费用。
          </label>
        )}
        <div className="two-cols">
          <label>
            工作区权限
            <select
              value={cfg.access}
              onChange={(e) => patch({ access: e.target.value as AgentConfig['access'] })}
            >
              <Options values={capabilities} />
            </select>
          </label>
          <label>
            初始上下文预算
            <input
              type="number"
              min="256"
              max="32768"
              required
              value={cfg.budget || ''}
              onChange={(e) => patch({ budget: Number(e.target.value) })}
            />
            <small>256 – 32,768 估算 tokens</small>
          </label>
        </div>
        <Toggle
          value={cfg.orchestrator}
          onChange={(orchestrator) => patch({ orchestrator })}
          title="设为编排 Agent"
          detail="可以向其他本地 Agent 委派任务并回收结果。"
        />
        {running && <div className="warn">需等当前执行结束再更新配置。</div>}
      </Form>
    </Frame>
  )
}
function AgentSelect({ value, change, omit }: { value: string; change: (v: string) => void; omit?: string }) {
  const { state } = useHub()
  return (
    <select required value={value} onChange={(e) => change(e.target.value)}>
      <option value="" disabled>
        选择成员
      </option>
      {state.agents
        .filter((a) => !a.archived && a.id !== omit)
        .map((a) => (
          <option value={a.id} key={a.id}>
            {a.name} · {a.role}
          </option>
        ))}
    </select>
  )
}
function SessionEditor({ aid }: { aid?: string }) {
  const { state, open, close, url, refresh, goSession } = useHub()
  const agents = state.agents.filter((a) => !a.archived)
  const [member, set] = useState(agents.find((a) => a.id === aid)?.id || agents[0]?.id || '')
  const [title, name] = useState(''),
    [private_, lock] = useState(false)
  if (!agents.length) return <AgentEditor />
  return (
    <Frame title="新建独立会话">
      <Form
        close={close}
        ok="新建会话"
        submit={async () => {
          const s = await api<Session>(url + '/sessions', { title, agent_id: member, private: private_ })
          await refresh()
          goSession(s.id)
        }}
      >
        <label>
          负责的 Agent
          <AgentSelect value={member} change={set} />
        </label>
        <button type="button" className="link" onClick={() => open({ type: 'agent' }, true)}>
          <Plus size={14} />
          创建新 Agent
        </button>
        <label>
          会话标题 <span className="optional">选填</span>
          <input
            data-focus
            value={title}
            maxLength={160}
            onChange={(e) => name(e.target.value)}
            placeholder="默认使用第一条消息"
          />
        </label>
        <Toggle
          value={private_}
          onChange={lock}
          title="私密会话"
          detail="仅本人和此 Agent 可以检索本会话的内容。仍可读取获准的项目知识。"
        />
      </Form>
    </Frame>
  )
}
function Peer({ initial }: { initial?: Agent }) {
  const { state, close, url, refresh, goSession, agent, notify } = useHub()
  const options = state.agents.filter((a) => !a.archived)
  const [sender, from] = useState(
    initial?.id || options.find((a) => a.id === agent?.id)?.id || options[0]?.id,
  )
  const [recipient, to] = useState(options.find((a) => a.id !== sender)?.id || '')
  const [text, write] = useState('')
  return (
    <Frame title="成员间通信" caption="以指定 Agent 的身份投递消息，在接收方下次执行时提供上下文。">
      <Form
        close={close}
        ok="发送并打开会话"
        disabled={!recipient || !text.trim()}
        submit={async () => {
          const message = await api<{ session_id: string }>(url + '/messages', { sender, recipient, text })
          await refresh()
          goSession(message.session_id)
          notify('消息已投递')
        }}
      >
        <div className="two-cols">
          <label>
            发件人
            <AgentSelect
              value={sender}
              change={(v) => {
                from(v)
                if (v === recipient) to(sender)
              }}
            />
          </label>
          <label>
            收件人
            <AgentSelect value={recipient} change={to} omit={sender} />
          </label>
        </div>
        <label>
          消息内容
          <textarea
            data-focus
            rows={5}
            value={text}
            onChange={(e) => write(e.target.value)}
            maxLength={20000}
          />
        </label>
        <p className="hint">仅发件人和收件人可以检索，项目所有者可追溯记录。</p>
      </Form>
    </Frame>
  )
}
function NewTask({ parent, target }: { parent?: Task; target?: Agent }) {
  const { state, url, refresh, goSession, agent, close, dismiss, notify, setPage } = useHub()
  const [member, set] = useState(
    target?.id ||
      state.agents.find((a) => !a.archived && a.id === agent?.id)?.id ||
      state.agents.find((a) => !a.archived)?.id ||
      '',
  )
  const [title, name] = useState(''),
    [text, write] = useState(''),
    [start, auto] = useState(false),
    [private_, lock] = useState(false)
  const [parentId, assign] = useState(parent?.id || '')
  const [deliverable, setFile] = useState('')
  const [scope, setScope] = useState<ToolScope>('all')
  const canWrite =
    state.agents.find((a) => a.id === member)?.access === 'review' &&
    (scope === 'all' || scope === 'workspace')
  if (!state.agents.some((a) => !a.archived)) return <AgentEditor />
  return (
    <Frame
      title={parent ? '添加子任务' : '新建任务'}
      caption="每项新任务会创建独立会话，自动检索获准的项目上下文。"
    >
      <Form
        ok={start ? '创建并执行' : '创建任务'}
        disabled={!title.trim() || !member}
        close={close}
        submit={async () => {
          const work = await api<Task>(url + '/tasks', {
            title,
            text,
            agent_id: member,
            parent_id: parentId || null,
            deliverable: canWrite ? deliverable.trim() : '',
            tool_scope: scope,
            start,
            provider_consent: start ? providerConsent(state.agents.find((a) => a.id === member)) : undefined,
            private: private_,
          })
          await refresh()
          dismiss()
          if (start) goSession(work.session_id)
          else setPage('tasks')
          notify('任务已分配')
        }}
      >
        <label>
          任务标题
          <input
            data-focus
            required
            maxLength={160}
            value={title}
            onChange={(e) => name(e.target.value)}
            placeholder="明确一个交付目标"
          />
        </label>
        <label>
          任务详情
          <textarea
            rows={4}
            maxLength={20000}
            value={text}
            onChange={(e) => write(e.target.value)}
            placeholder="需要完成什么？如何判断任务完成？"
          />
        </label>
        <div className="two-cols">
          <label>
            负责人
            <AgentSelect value={member} change={set} />
          </label>
          <label>
            上级任务
            <select value={parentId} onChange={(e) => assign(e.target.value)}>
              <option value="">无</option>
              {state.tasks.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.title}
                </option>
              ))}
            </select>
          </label>
        </div>
        <ToolScopeSelect value={scope} onChange={setScope} requireFile={canWrite && !!deliverable.trim()} />
        {canWrite && (
          <label>
            交付文件 <span className="optional">选填</span>
            <input
              value={deliverable}
              onChange={(e) => setFile(e.target.value)}
              maxLength={4096}
              placeholder="例如，src/editor.ts"
            />
            <small>填写相对路径后，只有本轮获批并写入该文件才会自动完成。你也可以手动验收。</small>
          </label>
        )}
        <Toggle value={private_} onChange={lock} title="私密任务" detail="仅分配到的 Agent 和本人可见。" />
        {start && state.agents.find((a) => a.id === member)?.provider === 'configured' && (
          <div className="warn">将交给此 Agent 的 CLI 提供方执行，可能产生费用。</div>
        )}
        <Toggle value={start} onChange={auto} title="立即开始执行" />
      </Form>
    </Frame>
  )
}

function TaskInfo({ id }: { id: string }) {
  const { url, tick } = useHub()
  const { value, error } = useRemote<Task>(url + '/tasks/' + id, tick)
  if (!value)
    return (
      <Frame title="任务详情">
        <Loading error={error} />
      </Frame>
    )
  return <TaskDetails work={value} key={id} />
}
function TaskDetails({ work }: { work: Task }) {
  const { state, close, dismiss, open, act, url, goSession } = useHub()
  const id = work.id
  const [member, set] = useState(work.agent_id)
  const children = state.tasks.filter((t) => t.parent_id === id)
  const parent = state.tasks.find((t) => t.id === work.parent_id)
  const active = busy(work.state)
  function update(next: string, reassign?: string) {
    void act(async () => {
      await api(url + '/tasks/' + id, { state: next, reassign }, 'PATCH')
      close()
    }, '任务已更新')
  }
  return (
    <Frame title="任务详情">
      <div className="form-content">
        <div className="row">
          <Status state={work.state} />
          <span className="grow" />
          {!!work.audience.length && <LockKeyhole size={14} />}
          <small>{formatDate(work.updated_at, true)}</small>
        </div>
        <h2>{work.title}</h2>
        <p className="hint">工具范围 · {toolScopes[work.metadata.tool_scope || 'all'].name}</p>
        {work.metadata.deliverable && <p className="hint path">交付文件 · {work.metadata.deliverable}</p>}
        {work.text !== work.title && <p className="plain">{work.text}</p>}
        {work.excluded && <div className="warn">此任务依赖的证据已失效。请检查最新信息并创建后续任务。</div>}
        {parent && (
          <button className="link" onClick={() => open({ type: 'taskInfo', id: parent.id }, true)}>
            上级 · {parent.title}
          </button>
        )}
        {work.requester_name && <span className="muted">委派人 · {work.requester_name}</span>}
        {active ? (
          <p>负责人 · {work.agent_name}</p>
        ) : (
          <div className="row">
            <label className="grow">
              负责人
              <AgentSelect value={member} change={set} />
            </label>
            {member !== work.agent_id && (
              <button className="btn" onClick={() => update('open', member)}>
                确认重新分配
              </button>
            )}
          </div>
        )}
        <button className="link" onClick={() => goSession(work.session_id)}>
          查看执行会话 <ArrowRight size={14} />
        </button>
        {work.result_id && (
          <div className="result-box">
            <b>执行结果 {work.result_excluded ? '· 已失效' : ''}</b>
            <p className="plain">{work.result}</p>
            <button className="link" onClick={() => open({ type: 'source', id: work.result_id! }, true)}>
              查看来源
            </button>
          </div>
        )}
        <div>
          <div className="row">
            <b className="grow">子任务 · {children.length}</b>
            <button className="link" onClick={() => open({ type: 'task', parent: work }, true)}>
              <Plus size={14} />
              添加子任务
            </button>
          </div>
          {children.map((t) => (
            <button
              className="history-line"
              key={t.id}
              onClick={() => open({ type: 'taskInfo', id: t.id }, true)}
            >
              <span className="truncate grow">{t.title}</span>
              <Status state={t.state} />
            </button>
          ))}
        </div>
      </div>
      {!active && (
        <footer className="modal-actions">
          {work.state !== 'cancelled' && (
            <button className="link danger" onClick={() => update('cancelled')}>
              取消任务
            </button>
          )}
          <span className="grow" />
          {['done', 'cancelled'].includes(work.state) ? (
            <button className="btn" onClick={() => update('open')}>
              重新打开
            </button>
          ) : (
            <>
              <button className="btn" onClick={() => update('done')}>
                {work.metadata.deliverable ? '手动验收' : '标记完成'}
              </button>
              <button
                disabled={!!work.excluded}
                className="btn primary"
                onClick={() =>
                  void act(async () => {
                    await api(url + '/sessions/' + work.session_id + '/runs', {
                      task_id: id,
                      provider_consent: providerConsent(state.agents.find((a) => a.id === work.agent_id)),
                    })
                    dismiss()
                    goSession(work.session_id)
                  })
                }
              >
                <Play size={14} />
                开始任务
              </button>
            </>
          )}
        </footer>
      )}
    </Frame>
  )
}

function Importer() {
  const { url, state, close, refresh, goSession, notify } = useHub()
  const [file, pick] = useState<File>(),
    [format, set] = useState('auto')
  const [audience, allow] = useState<string[]>([]),
    [result, show] = useState<ImportResult>()
  async function run() {
    if (!file) return
    if (file.size > 64 * 1024 * 1024) throw new Error('请选择 64 MiB 以内的 UTF-8 文件。')
    const data = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    const next = await api<ImportResult>(url + '/imports', {
      filename: file.name,
      data,
      format,
      audience,
      preview: !result,
    })
    if (!result) {
      show(next)
      return
    }
    await refresh()
    if (next.session_id) {
      goSession(next.session_id)
      notify('已导入 ' + next.count + ' 条，跳过重复 ' + next.duplicates + ' 条。')
    } else show(next)
  }
  return (
    <Frame title="导入历史会话" caption={'导入到 ' + state.project.name + '，仅处理你选择的单个文件。'}>
      <Form
        submit={run}
        ok={!result ? '预览导入' : result.count ? '导入 ' + result.count + ' 条' : '没有新增记录'}
        disabled={!file || !!(result && !result.count)}
        close={close}
      >
        <label className="drop">
          <FileInput size={23} />
          <b>{file?.name || '选择 JSON 或 JSONL 文件'}</b>
          <small>Codex rollout、Claude Code 或通用消息 · 64 MiB 以内</small>
          <input
            type="file"
            aria-label="选择会话文件"
            accept=".json,.jsonl,.ndjson"
            onChange={(e) => {
              const f = e.target.files?.[0]
              pick(f)
              show(undefined)
            }}
          />
        </label>
        <label>
          格式
          <select
            value={format}
            onChange={(e) => {
              set(e.target.value)
              show(undefined)
            }}
          >
            <Options
              values={{
                auto: '自动识别',
                codex: 'Codex JSONL',
                claude: 'Claude Code JSONL',
                generic: '通用 JSON / JSONL',
              }}
            />
          </select>
        </label>
        <Visibility
          value={audience}
          set={(value) => {
            allow(value)
            show(undefined)
          }}
        />
        {result && (
          <div className="import-review">
            <b>
              {result.format} · 新增 {result.count} · 重复 {result.duplicates} · 其他跳过 {result.skipped}
            </b>
            {!!result.error_count && (
              <div className="warn">
                <TriangleAlert size={15} />
                {result.error_count} 条异常
                {result.errors.slice(0, 4).map((issue, i) => (
                  <p key={i}>
                    第 {issue.line} 行 · {issue.message}
                  </p>
                ))}
              </div>
            )}
            {result.sample.map((s, i) => (
              <p key={i}>
                <b>{label(s.role)}</b> · {s.text}
              </p>
            ))}
            {result.session_id && (
              <button type="button" className="link" onClick={() => goSession(result.session_id)}>
                查看现有会话
              </button>
            )}
          </div>
        )}
        <p className="hint">
          历史记录可能包含敏感内容。请核对预览和可见范围。增量导入使用同一原始会话 ID，没有 ID 时使用文件名。
        </p>
      </Form>
    </Frame>
  )
}
