import { useState } from 'react'
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronsUpDown,
  Code2,
  FolderOpen,
  FolderPlus,
  Layers,
  Loader2,
  Monitor,
  Moon,
  Plus,
  Sun,
} from 'lucide-react'
import { api, label, runtimeNames } from './api'
import { Brand, IconButton, RuntimeIcon } from './ui'
import type { Shared } from './context'
import type { Agent, AgentConfig, Project, Runtime, Session } from './types'

type Template = 'solo' | 'code' | 'story' | 'blank'
const starters: { id: Template; title: string; info: string; icon: typeof Layers }[] = [
  { id: 'solo', title: '通用协作', info: '1 位 Agent', icon: Layers },
  { id: 'code', title: '软件开发', info: '3 位 Agent', icon: Code2 },
  { id: 'story', title: '长篇写作', info: '5 位 Agent', icon: BookOpen },
  { id: 'blank', title: '空项目', info: '自行配置', icon: Plus },
]
const roles: Record<Template, string[][]> = {
  solo: [['Atlas', '项目助手', '协助用户解决问题。重要结论注明依据，区分已确认决策、提案和仍需验证的假设。']],
  code: [
    ['Atlas', '技术负责人', '分解需求，维护架构决策与依据。可委派给团队成员并汇总结果，说明阻塞项。'],
    ['Nova', '开发工程师', '先阅读相关源码，再提出最小改动。保留既有行为，说明未运行的测试。'],
    ['Echo', '代码审查', '独立复核实现、回归风险与测试质量。定位具体文件，按严重性报告。'],
  ],
  story: [
    ['主编', '世界观', '维护世界观、术语与叙事规则。根据需要委派工作，明确设定中只有作者知道的部分。'],
    ['人物师', '人物设定', '维护人物动机、关系与知情边界。仔细区分作者事实和角色认知。'],
    ['策划', '剧情规划', '梳理时间线与事件因果，记录尚未回收的伏笔。'],
    ['执笔', '正文写作', '依据已有设定与指定视角写作。角色仅可使用在故事中已经获知的信息。'],
    ['审读', '一致性审查', '比对设定、历史剧情与当前章节，报告事件顺序和角色知识边界的矛盾。'],
  ],
  blank: [],
}

export function defaultConfig(rt: Runtime[], template: Template = 'solo', i = 0): AgentConfig {
  const runnable = rt.find((r) => r.available && r.models.length) || rt.find((r) => r.available) || rt[0]
  const [name, role, instructions] = roles[template][i] || ['', '协作者', '']
  const model = runnable?.models.includes('qwen3.5:9b') ? 'qwen3.5:9b' : runnable?.models[0] || 'qwen3.5:2b'
  return {
    name,
    role,
    instructions,
    orchestrator: i === 0,
    model,
    budget: 3200,
    provider: 'local',
    access: template === 'code' && i === 1 ? 'review' : template === 'story' ? 'none' : 'read',
    runtime: runnable?.id || 'ollama',
  }
}

export function ProjectStart({ shared, compact = false }: { shared: Shared; compact?: boolean }) {
  const [existing, setExisting] = useState(false)
  const [name, setName] = useState(''),
    [root, setRoot] = useState(''),
    [description, setDescription] = useState('')
  const [template, setTemplate] = useState<Template>('solo')
  const [progress, setProgress] = useState(''),
    [error, setError] = useState('')
  const [picking, setPicking] = useState(false)
  const rt = defaultConfig(shared.runtimes)
  const localReady = shared.runtimes.some((r) => r.available && r.models.length)
  async function directory() {
    setPicking(true)
    setError('')
    try {
      const { path } = await api<{ path: string }>('/pick-directory', {})
      if (path) {
        setRoot(path)
        if (!name) setName(path.split('/').filter(Boolean).at(-1) || '')
      }
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setPicking(false)
    }
  }
  async function create() {
    if (progress || !name.trim() || (existing && !root.trim())) return
    setProgress('创建项目')
    setError('')
    let p: Project | undefined
    try {
      p = await api<Project>('/projects', { name, description, root: existing ? root : '' })
      const url = '/projects/' + p.id
      for (let i = 0; i < roles[template].length; i++) {
        const cfg = defaultConfig(shared.runtimes, template, i)
        setProgress('准备 ' + cfg.name)
        const agent = await api<Agent>(url + '/agents', cfg)
        const session = await api<Session>(url + '/sessions', { agent_id: agent.id, title: '新会话' })
        if (!i) localStorage.setItem('astra.sid.' + p.id, session.id)
      }
      shared.choose(p.id)
    } catch (e) {
      if (p) {
        shared.notify('项目已创建，初始团队未完全建立。' + (e as Error).message, true)
        shared.choose(p.id)
      } else setError((e as Error).message)
    } finally {
      setProgress('')
    }
  }
  return (
    <form
      className={'start-form ' + (compact ? 'compact' : '')}
      onSubmit={(e) => {
        e.preventDefault()
        void create()
      }}
    >
      <div className="form-content">
        {!compact && (
          <div className="start-heading">
            <h1>创建你的项目</h1>
            <p>在独立会话中协作，共享可追溯的项目记忆。</p>
          </div>
        )}
        <div className="segmented wide-buttons">
          <button aria-pressed={!existing} type="button" onClick={() => setExisting(false)}>
            <FolderPlus size={16} />
            新建工作区
          </button>
          <button aria-pressed={existing} type="button" onClick={() => setExisting(true)}>
            <FolderOpen size={16} />
            使用已有目录
          </button>
        </div>
        {existing && (
          <label>
            工作区路径
            <div className="input-btn">
              <input
                placeholder="/path/to/project"
                value={root}
                required
                onChange={(e) => setRoot(e.target.value)}
              />
              <button type="button" className="btn" disabled={picking} onClick={() => void directory()}>
                {picking ? <Loader2 size={15} className="spin" /> : <FolderOpen size={15} />}选择
              </button>
            </div>
            <small>支持普通文件夹或 Git 仓库。不会自动导入外部会话。</small>
          </label>
        )}
        <label>
          项目名称
          <input
            data-focus
            required
            value={name}
            maxLength={96}
            placeholder="例如，北岸工作室"
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label>
          项目目标 <span className="optional">选填</span>
          <textarea
            placeholder="简述要完成的工作、团队共识或不可忽略的要求…"
            rows={3}
            value={description}
            maxLength={4000}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <div className="field">
          <b>初始团队</b>
          <div className="template-grid">
            {starters.map(({ id, title, info, icon: Glyph }) => (
              <button type="button" key={id} aria-pressed={template === id} onClick={() => setTemplate(id)}>
                <Glyph size={19} />
                <span>
                  {title}
                  <small>{info}</small>
                </span>
                {template === id && <Check size={15} className="tick" />}
              </button>
            ))}
          </div>
          {template !== 'blank' && (
            <small>
              {localReady
                ? '默认使用 ' + label(rt.runtime) + ' · ' + rt.model + '，创建后可单独更换。'
                : '创建后可为每位 Agent 选择本地模型或已配置的 CLI。'}
            </small>
          )}
        </div>
      </div>
      {error && (
        <div className="form-error" role="alert">
          {error}
        </div>
      )}
      <footer className="modal-actions">
        <button
          disabled={!name.trim() || !!progress || !!(existing && !root.trim())}
          className="btn primary start-submit"
        >
          {progress ? (
            <>
              <Loader2 className="spin" size={17} />
              {progress}
            </>
          ) : (
            <>
              创建项目 <ArrowRight size={17} />
            </>
          )}
        </button>
      </footer>
    </form>
  )
}

function Constellation({ runtimes }: { runtimes: Runtime[] }) {
  const nodes = [
    [50, 12],
    [86, 38],
    [73, 81],
    [27, 81],
    [14, 38],
  ]
  const ready = runtimes.filter((r) => r.available).length
  return (
    <div className="constellation">
      <div className="orbit">
        <svg viewBox="0 0 400 400" aria-hidden="true">
          {[80, 132, 177].map((r, i) => (
            <circle key={r} className={'ring ring-' + i} cx="200" cy="200" r={r} />
          ))}
          <ellipse cx="200" cy="200" rx="171" ry="67" transform="rotate(-34 200 200)" className="loop" />
          {nodes.map(([x, y], i) => (
            <path key={i} className="ray" d={'M200 200 L' + 4 * x + ' ' + 4 * y} />
          ))}
          {[
            [63, 87],
            [86, 206],
            [198, 319],
            [300, 282],
            [258, 95],
            [124, 158],
            [277, 182],
            [70, 274],
            [320, 102],
            [260, 376],
          ].map(([x, y], i) => (
            <circle cx={x} cy={y} key={i} r={i % 2 ? 2.7 : 1.4} className="dust" />
          ))}
        </svg>
        <span className="nucleus">
          <img width={74} height={74} alt="" src="/astra.svg" />
        </span>
        {runtimeNames.map((id, i) => {
          const available = runtimes.find((r) => r.id === id)?.available
          return (
            <span
              className={'satellite ' + (available ? '' : 'unavailable')}
              key={id}
              style={{ left: nodes[i][0] + '%', top: nodes[i][1] + '%' }}
            >
              <span>
                <RuntimeIcon runtime={id} size={25} />
                <i />
              </span>
              <b>{label(id)}</b>
            </span>
          )
        })}
      </div>
      <div className="orbit-caption">
        <h2>同一个项目，各自的视角</h2>
        <p>
          {runtimes.length ? '已检测到 ' + ready + ' 种可用运行时。' : '正在检查本机运行时。'}
          <br />
          知识保存在本机，随项目延续。
        </p>
      </div>
    </div>
  )
}

export function Landing({ shared }: { shared: Shared }) {
  const { projects, theme, toggleTheme } = shared
  return (
    <main className="landing">
      <header>
        <Brand />
        <span className="grow" />
        {projects.length > 0 && (
          <button className="btn flat" onClick={() => shared.choose(projects[0].id)}>
            已有项目
            <ChevronsUpDown size={14} />
          </button>
        )}
        <IconButton title="切换外观" onClick={toggleTheme}>
          {theme === 'light' ? <Moon size={18} /> : <Sun size={18} />}
        </IconButton>
      </header>
      <div className="start-layout">
        <ProjectStart shared={shared} />
        <Constellation runtimes={shared.runtimes} />
      </div>
      <footer>
        <span className="local-ready">
          <i />
          本机服务已连接
        </span>
        <span>
          <Monitor size={14} />
          Astra 0.1 · Local
        </span>
      </footer>
    </main>
  )
}
