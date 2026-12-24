import { useState } from 'react'
import {
  Archive,
  Boxes,
  ChevronDown,
  ChevronRight,
  ChevronsUpDown,
  Ellipsis,
  FileInput,
  FolderGit2,
  FolderOpen,
  History,
  Layers3,
  ListChecks,
  LockKeyhole,
  MessageCircle,
  MessagesSquare,
  PanelLeftClose,
  Plus,
  Search,
  Settings2,
  ShieldAlert,
  SquarePen,
  Users,
} from 'lucide-react'
import { busy, label, sessionLink } from './api'
import { useHub } from './context'
import { Avatar, Brand, IconButton, RuntimeIcon, Status } from './ui'
import type { Agent, Page, Session } from './types'

function SessionEntry({ item }: { item: Session }) {
  const { session, goSession, page, state } = useHub()
  return (
    <a
      href={sessionLink(state.project.id, item.id)}
      className={'session-entry ' + (session?.id === item.id && page === 'chat' ? 'current' : '')}
      title={item.title}
      aria-current={session?.id === item.id && page === 'chat' ? 'page' : undefined}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
        e.preventDefault()
        goSession(item.id)
      }}
    >
      {busy(item.state) ? (
        <Status state={item.state} dot />
      ) : item.private ? (
        <LockKeyhole size={13} />
      ) : item.imported ? (
        <History size={14} />
      ) : (
        <MessageCircle size={13} />
      )}
      <span className="truncate">{item.title}</span>
      {item.state === 'failed' && <i className="fail-dot" />}
    </a>
  )
}
function AgentTree({ agent }: { agent: Agent }) {
  const { state, session, agentIndex, open, goSession } = useHub()
  const current = session?.agent_id === agent.id
  const [folded, fold] = useState(false)
  const [all, show] = useState(false)
  const sessions = state.sessions.filter((s) => s.agent_id === agent.id && !s.archived)
  const active = sessions.find((s) => s.state === 'waiting') || sessions.find((s) => busy(s.state))
  const visible = all ? sessions : sessions.filter((s, i) => i < 4 || s.id === session?.id)
  return (
    <div className={'agent-node ' + (current ? 'active' : '')}>
      <div className="agent-row">
        <button
          onClick={() => {
            if (!sessions.length) {
              open({ type: 'session', aid: agent.id })
            } else {
              fold(current && !folded)
              goSession(current ? session.id : sessions[0].id)
            }
          }}
          className="agent-identity"
          title={agent.role + ' · ' + agent.model}
        >
          <span className="avatar-state">
            <Avatar agent={agent} index={agentIndex(agent.id)} size={31} />
            <Status state={active?.state} dot />
          </span>
          <span className="grow truncate">
            <b className="truncate">
              {agent.name}
              {!!agent.orchestrator && <Boxes size={12} />}
            </b>
            <small className="truncate">{active ? label(active.state) : agent.role}</small>
          </span>
        </button>
        <div className="agent-tools">
          <IconButton
            title={'为 ' + agent.name + ' 新建会话'}
            onClick={() => {
              fold(false)
              open({ type: 'session', aid: agent.id })
            }}
          >
            <Plus size={15} />
          </IconButton>
          <IconButton title={'配置 ' + agent.name} onClick={() => open({ type: 'agent', agent })}>
            <Ellipsis size={15} />
          </IconButton>
        </div>
        {!!sessions.length && (
          <IconButton
            title={(folded ? '展开' : '折叠') + agent.name + ' 的会话'}
            className="tree-toggle"
            onClick={() => fold(!folded)}
          >
            {folded ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          </IconButton>
        )}
      </div>
      {!folded && !!sessions.length && (
        <div className="session-list">
          {visible.map((s) => (
            <SessionEntry item={s} key={s.id} />
          ))}
          {sessions.length > 4 && (
            <button className="link small" onClick={() => show(!all)}>
              {all ? '收起' : '查看全部 ' + sessions.length + ' 条'}
            </button>
          )}
        </div>
      )}
    </div>
  )
}

export function Sidebar() {
  const { state, open, page, setPage, setLeft, online, showPanel, goSession } = useHub()
  const { project, agents, approvals, sessions, counts } = state
  const visible = agents.filter((a) => !a.archived)
  const imports = sessions.filter((s) => s.imported && !s.archived)
  const [history, expand] = useState(false)
  const nav: [Page, string, typeof MessagesSquare, string | number | undefined][] = [
    ['chat', '会话工作台', MessagesSquare, undefined],
    ['tasks', '任务', ListChecks, state.tasks.filter((t) => !['done', 'cancelled'].includes(t.state)).length],
    ['memory', '项目记忆', Layers3, counts.conflict ? counts.conflict + ' 冲突' : counts.active],
    ['search', '跨会话搜索', Search, '⌘ K'],
  ]
  return (
    <aside className="sidebar">
      <div className="brand-row">
        <Brand />
        <span className="grow" />
        <IconButton title="收起导航 ⌘ B" onClick={() => setLeft(false)}>
          <PanelLeftClose size={17} />
        </IconButton>
      </div>
      <button className="project-switch" onClick={() => open({ type: 'switch' })}>
        <span className="project-icon">
          {project.git ? <FolderGit2 size={17} /> : <FolderOpen size={17} />}
        </span>
        <span className="grow truncate">{project.name}</span>
        <ChevronsUpDown size={15} />
      </button>
      <nav>
        {nav.map(([key, title, Glyph, count]) => (
          <button
            className={'nav-item ' + (page === key ? 'current' : '')}
            onClick={() => setPage(key)}
            key={key}
          >
            <Glyph size={17} />
            <span className="grow">{title}</span>
            {!!count && (
              <span
                className={
                  key === 'search'
                    ? 'shortcut'
                    : key === 'memory' && counts.conflict
                      ? 'number amber'
                      : 'number'
                }
              >
                {count}
              </span>
            )}
          </button>
        ))}
      </nav>
      {!!approvals.length && (
        <button className="review-banner" onClick={() => open({ type: 'approval', id: approvals[0].id })}>
          <ShieldAlert size={16} />有 {approvals.length} 项操作待审批 <ChevronRight size={14} />
        </button>
      )}
      <div className="section-label">
        <span className="grow">
          团队成员 <em>{visible.length}</em>
        </span>
        <IconButton title="成员间通信" onClick={() => open({ type: 'send' })} disabled={visible.length < 2}>
          <Users size={15} />
        </IconButton>
        <IconButton title="添加 Agent" onClick={() => open({ type: 'agent' })}>
          <Plus size={17} />
        </IconButton>
      </div>
      <div className="agent-scroll">
        {visible.map((agent) => (
          <AgentTree key={agent.id} agent={agent} />
        ))}
        {!visible.length && (
          <button className="btn dashed" onClick={() => open({ type: 'agent' })}>
            <Plus size={15} />
            添加 Agent
          </button>
        )}
        {!!imports.length && (
          <div className="import-tree">
            <button className="section-label" onClick={() => expand(!history)}>
              <span className="grow">
                导入的会话 <em>{imports.length}</em>
              </span>
              {history ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
            {history && imports.map((s) => <SessionEntry key={s.id} item={s} />)}
          </div>
        )}
      </div>
      <div className="sidebar-bottom">
        <button className="nav-item" onClick={() => open({ type: 'import' })}>
          <FileInput size={16} />
          导入历史
        </button>
        <button
          className={'nav-item ' + (page === 'archive' ? 'current' : '')}
          onClick={() => setPage('archive')}
        >
          <Archive size={16} />
          归档区
        </button>
        <div className="local-bar">
          <button
            title={project.root}
            onClick={() => {
              if (page !== 'chat') goSession(sessions.find((s) => !s.archived)?.id || '')
              showPanel('files')
            }}
          >
            <span className={'local-ready ' + (online ? '' : 'offline')}>
              <i />
              {online ? '本地服务已连接' : '正在重新连接'}
            </span>
          </button>
          <IconButton title="项目与运行时设置" onClick={() => open({ type: 'settings' })}>
            <Settings2 size={17} />
          </IconButton>
        </div>
      </div>
    </aside>
  )
}

export function ActivityBar() {
  const { state, session, agent, agentIndex, open } = useHub()
  if (!session)
    return (
      <div className="breadcrumb grow">
        <span>{state.project.name}</span>
        <span>/</span>
        <b>会话工作台</b>
      </div>
    )
  return (
    <>
      {agent ? <Avatar agent={agent} index={agentIndex(agent.id)} size={31} /> : <History size={19} />}
      <div className="breadcrumb">
        {agent && (
          <>
            <button className="truncate" title={agent.name} onClick={() => open({ type: 'agent', agent })}>
              {agent.name}
            </button>
            <span className="divider">/</span>
          </>
        )}
        {!!session.private && <LockKeyhole size={13} />}
        <b className="truncate" title={session.title}>
          {session.title}
        </b>
        {!!session.archived && <span className="tag">已归档</span>}
      </div>
      <div className="grow" />
      {agent && (
        <IconButton
          title="运行时与 Agent 设置"
          className="head-model"
          onClick={() => open({ type: 'agent', agent })}
        >
          <RuntimeIcon runtime={agent.runtime} />
          <span>{label(agent.runtime)}</span>
        </IconButton>
      )}
      {!session.imported && (
        <IconButton title="重命名或归档会话" onClick={() => open({ type: 'rename', session })}>
          <SquarePen size={16} />
        </IconButton>
      )}
    </>
  )
}
