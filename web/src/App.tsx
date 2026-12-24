import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { AlertCircle, Check, PanelLeft, PanelRight, Plus, RefreshCw, Search, X } from 'lucide-react'
import { api, busy, sessionLink } from './api'
import { Hub, type Shared, type Workspace } from './context'
import { IconButton, Loading } from './ui'
import { Landing } from './ProjectStart'
import { ActivityBar, Sidebar } from './Sidebar'
import { Chat } from './Chat'
import { SidePanel } from './Panels'
import { Dialogs } from './Dialogs'
import { Archive, MemoryPage, SearchPage, TasksPage } from './Views'
import type { Project, Runtime, Snapshot, Overlay, Page, Panel, Journal, Trace } from './types'

function RootError({ error, retry }: { error: string; retry: () => void }) {
  return (
    <main className="fatal">
      <img src="/astra.svg" width={40} alt="Astra" />
      <h2>无法打开本地工作台</h2>
      <p>{error}</p>
      <button className="btn" onClick={retry}>
        <RefreshCw size={16} />
        重新连接
      </button>
    </main>
  )
}
export default function App() {
  const [theme, setTheme] = useState(() => localStorage.getItem('astra.theme') || 'light')
  const [projects, setProjects] = useState<Project[]>([]),
    [runtimes, setRuntimes] = useState<Runtime[]>([])
  const [pid, setPid] = useState(''),
    [failure, failed] = useState('')
  const [ready, setReady] = useState(false)
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null)
  const timer = useRef(0)
  const notify = useCallback((text: string, error = false) => {
    clearTimeout(timer.current)
    setNotice({ text, error })
    timer.current = window.setTimeout(() => setNotice(null), error ? 5200 : 2600)
  }, [])
  const select = useCallback((id: string) => {
    localStorage.setItem('astra.pid', id)
    setPid(id)
  }, [])
  const load = useCallback(
    async (initial = false) => {
      try {
        const items = await api<Project[]>('/projects')
        setProjects(items)
        if (initial) {
          const target = new URLSearchParams(location.search).get('project')
          const saved = localStorage.getItem('astra.pid')
          select(
            items.find((p) => p.id === target)?.id ||
              items.find((p) => p.id === saved && !p.archived)?.id ||
              items.find((p) => !p.archived)?.id ||
              items[0]?.id ||
              '',
          )
        }
        failed('')
        setReady(true)
      } catch (e) {
        if (initial) failed((e as Error).message)
      }
    },
    [select],
  )
  const refreshRuntime = useCallback(() => {
    api<Runtime[]>('/runtimes')
      .then(setRuntimes)
      .catch(() => notify('未能检查运行时', true))
  }, [notify])
  useEffect(() => {
    void load(true)
    refreshRuntime()
  }, [load, refreshRuntime])
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem('astra.theme', theme)
  }, [theme])
  const shared: Shared = {
    projects,
    runtimes,
    theme,
    toggleTheme: () => setTheme(theme === 'light' ? 'dark' : 'light'),
    refreshRuntime,
    notify,
    choose: (id) => {
      select(id)
      void load()
    },
    ready,
  }
  return (
    <>
      {failure ? (
        <RootError error={failure} retry={() => void load(true)} />
      ) : !ready ? (
        <Loading />
      ) : !pid ? (
        <Landing shared={shared} />
      ) : (
        <Desk key={pid} pid={pid} shared={shared} refreshProjects={load} />
      )}
      {notice &&
        createPortal(
          <div className={'toast ' + (notice.error ? 'problem' : '')} role="status">
            {notice.error ? <AlertCircle size={16} /> : <Check size={16} />}
            <span>{notice.text}</span>
            <IconButton title="关闭提示" onClick={() => setNotice(null)}>
              <X size={14} />
            </IconButton>
          </div>,
          document.querySelector('dialog[open]') || document.body,
        )}
    </>
  )
}

function Desk({
  pid,
  shared,
  refreshProjects,
}: {
  pid: string
  shared: Shared
  refreshProjects: () => Promise<void>
}) {
  const url = '/projects/' + pid
  const [state, setState] = useState<Snapshot>(),
    [failure, failed] = useState('')
  const [page, navigate] = useState<Page>('chat'),
    [tick, bump] = useState(0)
  const [sid, selectSession] = useState(() => {
    const target = new URLSearchParams(location.search)
    return (
      (target.get('project') === pid && target.get('session')) ||
      localStorage.getItem('astra.sid.' + pid) ||
      ''
    )
  })
  const [anchor, setAnchor] = useState('')
  const [panel, pickPanel] = useState<Panel>('context')
  const [right, setRight] = useState(() => window.innerWidth >= 1130)
  const [left, setLeft] = useState(() => window.innerWidth >= 820)
  const [online, connected] = useState(true)
  const [stack, modals] = useState<Overlay[]>([])
  const [focus, chooseRun] = useState('')
  const [run, setRun] = useState<Trace>()
  const request = useRef(0)
  const refresh = useCallback(async () => {
    const num = ++request.current
    const next = await api<Snapshot>(url + '/state?compact=true')
    if (num !== request.current) return
    setState(next)
    failed('')
    selectSession((prev) =>
      next.sessions.some((s) => s.id === prev)
        ? prev
        : next.sessions.find(
            (s) => !s.archived && !s.imported && !next.agents.find((a) => a.id === s.agent_id)?.archived,
          )?.id ||
          next.sessions[0]?.id ||
          '',
    )
    bump((n) => n + 1)
  }, [url])
  useEffect(() => {
    void refresh().catch((e) => failed(e.message))
  }, [refresh])
  const session = state?.sessions.find((s) => s.id === sid)
  const agent = state?.agents.find((a) => a.id === session?.agent_id)
  const rid = focus || session?.last_run_id || ''
  const trace = run?.id === rid && run?.session_id === sid ? run : undefined
  useEffect(() => {
    if (!rid) {
      setRun(undefined)
      return
    }
    let valid = true
    let timer = 0
    const poll = () =>
      api<Trace>(url + '/runs/' + rid)
        .then((r) => {
          if (!valid) return
          setRun(r)
          if (busy(r.state)) timer = window.setTimeout(poll, 1200)
        })
        .catch(() => {})
    void poll()
    return () => {
      valid = false
      clearTimeout(timer)
    }
  }, [url, rid, tick])
  const loaded = !!state
  useEffect(() => {
    if (!loaded) return
    if (sid) localStorage.setItem('astra.sid.' + pid, sid)
    // Each tab retains its own selection even when another tab changes localStorage.
    history.replaceState(null, '', sessionLink(pid, sid))
  }, [sid, pid, loaded])
  useEffect(() => {
    const nav = matchMedia('(min-width:820px)')
    const aside = matchMedia('(min-width:1130px)')
    const syncNavigation = () => setLeft(nav.matches)
    const syncAside = () => setRight(aside.matches)
    nav.addEventListener('change', syncNavigation)
    aside.addEventListener('change', syncAside)
    return () => {
      nav.removeEventListener('change', syncNavigation)
      aside.removeEventListener('change', syncAside)
    }
  }, [])
  useEffect(() => {
    if (state)
      document.title = (session?.title ? session.title + ' · ' : '') + state.project.name + ' · Astra'
  }, [session?.title, state])
  const cursor = useRef<number | undefined>(undefined)
  const activeSession = useRef(sid)
  activeSession.current = sid
  if (cursor.current === undefined && state) cursor.current = state.cursor
  useEffect(() => {
    if (!loaded) return
    let scheduled = 0
    let wasOffline = false
    const source = new EventSource('/api' + url + '/stream?after=' + cursor.current)
    function loadSoon() {
      if (!scheduled)
        scheduled = window.setTimeout(() => {
          scheduled = 0
          void refresh().catch(() => connected(false))
        }, 100)
    }
    source.onopen = () => {
      connected(true)
      if (wasOffline) {
        loadSoon()
        shared.refreshRuntime()
      }
      wasOffline = false
    }
    source.onerror = () => {
      connected(false)
      wasOffline = true
    }
    source.onmessage = (e) => {
      const record: Journal = JSON.parse(e.data)
      cursor.current = record.seq
      if (record.kind === 'delta') {
        setRun((prev) => {
          if (!prev || prev.id !== record.run_id || !busy(prev.state)) return prev
          const call = prev.calls.find((c) => c.id === record.data.call_id)
          if (!call) return prev
          // The server sends a persisted character offset so replay never doubles a chunk.
          const offset = record.data.offset
          if (typeof offset !== 'number' || call.output.length !== offset) return prev
          return {
            ...prev,
            calls: prev.calls.map((c) => (c === call ? { ...c, output: c.output + record.data.text } : c)),
          }
        })
      } else if (record.kind !== 'status' && record.kind !== 'usage') {
        loadSoon()
        if (record.kind === 'run.queued')
          chooseRun((prev) => (prev && record.session_id === activeSession.current ? '' : prev))
      }
    }
    return () => {
      clearTimeout(scheduled)
      source.close()
    }
  }, [loaded, url, refresh, shared.refreshRuntime])
  const setPage = useCallback((next: Page) => {
    navigate(next)
    if (window.innerWidth < 820) setLeft(false)
    if (window.innerWidth < 1130) setRight(false)
  }, [])
  function goSession(id: string, anchorId = '') {
    modals([])
    chooseRun('')
    selectSession(id)
    setPage('chat')
    setAnchor(anchorId)
    if (anchorId && id === sid && page === 'chat' && anchorId === anchor)
      document.getElementById('message-' + anchorId)?.scrollIntoView({ block: 'center' })
  }
  function showPanel(next: Panel) {
    pickPanel(next)
    setRight(true)
    if (window.innerWidth < 820) setLeft(false)
  }
  function inspect(id: string) {
    chooseRun(id)
    showPanel('inspector')
  }
  const open = useCallback(
    (dialog: Overlay, stack = false) => modals((prev) => (stack ? [...prev, dialog] : [dialog])),
    [],
  )
  const close = useCallback(() => modals((prev) => prev.slice(0, -1)), [])
  const dismiss = useCallback(() => modals([]), [])
  const overlay = stack.at(-1) || null
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (overlay) return
      if (e.key === 'Escape') {
        if (window.innerWidth < 1130) setRight(false)
        if (window.innerWidth < 820) setLeft(false)
      }
      if (!(e.metaKey || e.ctrlKey)) return
      if (e.key === 'k') {
        e.preventDefault()
        setPage('search')
        setTimeout(() => document.getElementById('search-input')?.focus(), 30)
      }
      if (e.key === 'b') {
        e.preventDefault()
        setLeft((v) => !v)
      }
      if (e.key === 'j') {
        e.preventDefault()
        open({ type: 'session', aid: agent?.id })
      }
    }
    window.addEventListener('keydown', keys)
    return () => window.removeEventListener('keydown', keys)
  }, [overlay, agent, open, setPage])
  async function act(fn: () => Promise<unknown>, note?: string) {
    try {
      await fn()
      await refresh()
      if (note) shared.notify(note)
    } catch (e) {
      shared.notify((e as Error).message, true)
    }
  }
  function archive(type: string, id: string, value: boolean) {
    const urlPath = type === 'projects' ? url : url + '/' + type + '/' + id
    const execute = async () => {
      await api(urlPath + '/archive', { archived: value })
      dismiss()
      await Promise.all([refresh(), refreshProjects()])
      shared.notify(value ? '已归档，可在归档区恢复' : '已恢复')
    }
    if (value)
      open(
        {
          type: 'confirm',
          title:
            '归档' +
            ({ agents: '这位 Agent', sessions: '这条会话', projects: '这个项目' }[type] || '') +
            '？',
          action: '确认归档',
          message: '执行记录与项目知识会保留。已归档的内容仍可搜索，恢复后可继续工作。',
          next: execute,
        },
        true,
      )
    else void act(execute)
  }
  if (failure) return <RootError error={failure} retry={() => shared.choose('')} />
  if (!state) return <Loading />
  const ctx: Workspace = {
    ...shared,
    state,
    url,
    online,
    page,
    setPage,
    session,
    agent,
    panel,
    showPanel,
    left,
    right,
    setLeft,
    setRight,
    overlay,
    open,
    close,
    dismiss,
    canBack: stack.length > 1,
    tick,
    refresh,
    goSession,
    anchor,
    trace,
    inspect,
    agentIndex: (id) => state.agents.findIndex((a) => a.id === id),
    act,
    archive,
    choose: (id) => {
      dismiss()
      shared.choose(id)
      void refreshProjects()
    },
    projects: shared.projects.map((p) =>
      p.id === pid ? { ...p, name: state.project.name, archived: state.project.archived } : p,
    ),
  }
  const chat = page === 'chat' && !state.project.archived
  return (
    <Hub.Provider value={ctx}>
      <div className={'workspace ' + (left ? 'with-left ' : '') + (right && chat ? 'with-right' : '')}>
        {left && (
          <>
            <button
              aria-label="收起导航"
              className="drawer-shade left-shade"
              onClick={() => setLeft(false)}
            />
            <Sidebar />
          </>
        )}
        <main className="main-area">
          <header className="main-head">
            {!left && (
              <IconButton title="展开导航" onClick={() => setLeft(true)}>
                <PanelLeft size={18} />
              </IconButton>
            )}
            {chat ? (
              <ActivityBar />
            ) : (
              <>
                <div className="breadcrumb page-breadcrumb">
                  <span title={state.project.name}>{state.project.name}</span>
                  <span className="divider">/</span>
                  <b>
                    {state.project.archived
                      ? '项目已归档'
                      : {
                          tasks: '任务',
                          search: '跨会话搜索',
                          memory: '项目记忆',
                          archive: '归档区',
                          chat: '对话',
                        }[page]}
                  </b>
                </div>
                <span className="grow" />
                {!state.project.archived && (
                  <button className="btn flat" onClick={() => setPage('chat')}>
                    返回对话
                  </button>
                )}
              </>
            )}
            {!online && <span className="tag amber">重新连接中</span>}
            {chat && (
              <>
                <IconButton title="搜索项目 ⌘ K" onClick={() => setPage('search')}>
                  <Search size={17} />
                </IconButton>
                <IconButton title="新建会话 ⌘ J" onClick={() => open({ type: 'session', aid: agent?.id })}>
                  <Plus size={19} />
                </IconButton>
                <i className="vline" />
                <IconButton
                  title={right ? '收起侧栏' : '展开侧栏'}
                  className={right ? 'selected' : ''}
                  onClick={() => setRight(!right)}
                >
                  <PanelRight size={18} />
                </IconButton>
              </>
            )}
          </header>
          {state.project.archived ? (
            <Archive />
          ) : page === 'chat' ? (
            <Chat key={sid} />
          ) : page === 'tasks' ? (
            <TasksPage />
          ) : page === 'search' ? (
            <SearchPage />
          ) : page === 'memory' ? (
            <MemoryPage />
          ) : (
            <Archive />
          )}
        </main>
        {chat && right && (
          <>
            <button
              aria-label="收起侧栏浮层"
              className="drawer-shade right-shade"
              onClick={() => setRight(false)}
            />
            <SidePanel />
          </>
        )}
      </div>
      {overlay && <Dialogs key={stack.length + overlay.type} />}
    </Hub.Provider>
  )
}
