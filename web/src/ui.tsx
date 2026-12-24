import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import {
  Aperture,
  Asterisk,
  Binary,
  Boxes,
  Braces,
  Check,
  CodeXml,
  Copy,
  Hexagon,
  Loader2,
  LockKeyhole,
  Orbit,
  Origami,
  PencilRuler,
  ShieldQuestion,
  Shell,
  Sparkles,
  Waypoints,
  X,
} from 'lucide-react'
import { label, knowledgeColor } from './api'
import type { Agent, Snapshot } from './types'

export function Brand() {
  return (
    <span className="brand">
      <img alt="" src="/astra.svg" />
      <span>Astra</span>
    </span>
  )
}
export function IconButton({
  title,
  children,
  className = '',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { title: string }) {
  return (
    <button type="button" className={'icon-button ' + className} aria-label={title} title={title} {...props}>
      {children}
    </button>
  )
}
export function Empty({
  icon,
  title,
  children,
  action,
}: {
  icon?: ReactNode
  title: string
  children?: ReactNode
  action?: ReactNode
}) {
  return (
    <div className="empty">
      {icon && <span className="empty-icon">{icon}</span>}
      <h3>{title}</h3>
      {children && <div className="muted">{children}</div>}
      {action}
    </div>
  )
}
export function Loading({ error }: { error?: string }) {
  return error ? (
    <div className="warn" role="alert">
      {error}
    </div>
  ) : (
    <div className="loading" role="status">
      <Loader2 size={17} className="spin" />
      正在载入
    </div>
  )
}
export function Avatar({ agent, index = 0, size = 32 }: { agent?: Agent; index?: number; size?: number }) {
  const icons = [Sparkles, Origami, Hexagon, Aperture, PencilRuler, Waypoints, Boxes, Binary]
  const i = Math.max(0, index) % icons.length
  const Glyph = icons[i]
  return (
    <span
      className={'avatar paint-' + i}
      aria-hidden="true"
      title={agent?.name}
      style={{ width: size, height: size, borderRadius: Math.round(size * 0.32) }}
    >
      <Glyph size={Math.round(size * 0.58)} strokeWidth={1.9} />
    </span>
  )
}
export function RuntimeIcon({ runtime, size = 16 }: { runtime: string; size?: number }) {
  const Glyph =
    ({ ollama: Orbit, codex: CodeXml, claude: Asterisk, opencode: Shell, dsh: Braces } as const)[
      runtime as 'codex'
    ] || Boxes
  return (
    <Glyph size={size} strokeWidth={runtime === 'claude' ? 2.5 : 1.9} className={'runtime-icon ' + runtime} />
  )
}
export function Status({ state, dot = false }: { state?: string | null; dot?: boolean }) {
  return (
    <span className={'status ' + (state || 'idle')} title={label(state)}>
      <i />
      {!dot && label(state)}
    </span>
  )
}
export function Tag({ kind, text }: { kind?: string; text?: string }) {
  return <span className={'tag ' + knowledgeColor(kind)}>{text || label(kind)}</span>
}
export function LocalDate({ at }: { at: string }) {
  const date = new Date(at)
  const today = new Date()
  return (
    <time dateTime={at} title={date.toLocaleString()}>
      {date.toDateString() === today.toDateString()
        ? '今天'
        : date.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })}
    </time>
  )
}
export function CopyButton({ text }: { text: string }) {
  const [ok, set] = useState(false)
  return (
    <IconButton
      title={ok ? '已复制' : '复制'}
      onClick={() => {
        navigator.clipboard
          .writeText(text)
          .then(() => {
            set(true)
            setTimeout(() => set(false), 1300)
          })
          .catch(() => set(false))
      }}
    >
      {ok ? <Check size={14} /> : <Copy size={14} />}
    </IconButton>
  )
}
export function Access({ audience, state }: { audience?: string[]; state: Snapshot }) {
  if (!audience?.length) return null
  const names = audience.map((value) => {
    const [type, ...parts] = value.split(':')
    const key = parts.join(':')
    if (type === 'agent') return state.agents.find((a) => a.id === key)?.name || '指定 Agent'
    if (type === 'task') return '任务 · ' + (state.tasks.find((t) => t.id === key)?.title || key)
    if (type === 'workspace') return '具备工作区读取权限的成员'
    if (type === 'role') return '角色 · ' + key
    return '仅本人'
  })
  return (
    <span className="access" title={names.join('、')}>
      <LockKeyhole size={12} />
      {names.join('、')}
    </span>
  )
}
export function Modal({
  title,
  close,
  children,
  wide = false,
  caption,
  back,
}: {
  title: string
  close: () => void
  children: ReactNode
  wide?: boolean
  caption?: string
  back?: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const pressed = useRef(false)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    const focus = el.querySelector<HTMLElement>('[data-focus]')
    focus?.focus()
    return () => el.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={wide ? 'wide' : ''}
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
      onMouseDown={(e) => {
        pressed.current = e.target === ref.current
      }}
      onClick={(e) => {
        if (e.target === ref.current && pressed.current) close()
      }}
    >
      <div className="dialog-body">
        <header className="modal-head">
          {back}
          <div className="grow">
            <h2>{title}</h2>
            {caption && <p>{caption}</p>}
          </div>
          <IconButton title="关闭" onClick={close}>
            <X size={18} />
          </IconButton>
        </header>
        {children}
      </div>
    </dialog>
  )
}
export function Confirm({
  title,
  message,
  action,
  close,
  run,
}: {
  title: string
  message: string
  action: string
  close: () => void
  run: () => Promise<void>
}) {
  return (
    <Modal title={title} close={close}>
      <Form submit={run} ok={action} close={close}>
        <div className="callout">
          <ShieldQuestion size={20} />
          <span>{message}</span>
        </div>
      </Form>
    </Modal>
  )
}
export function Form({
  submit,
  close,
  ok,
  children,
  disabled = false,
  extra,
  formClass = '',
}: {
  submit: () => Promise<void>
  close: () => void
  ok: string
  children: ReactNode
  disabled?: boolean
  extra?: ReactNode
  formClass?: string
}) {
  const [busy, working] = useState(false)
  const [problem, warn] = useState('')
  return (
    <form
      className={formClass}
      onSubmit={async (e) => {
        e.preventDefault()
        if (disabled || busy) return
        working(true)
        warn('')
        try {
          await submit()
        } catch (err) {
          warn((err as Error).message)
        } finally {
          working(false)
        }
      }}
    >
      <div className="form-content">{children}</div>
      {problem && (
        <div className="form-error" role="alert">
          {problem}
        </div>
      )}
      <footer className="modal-actions">
        {extra}
        <span className="grow" />
        <button type="button" className="btn" onClick={close} disabled={busy}>
          取消
        </button>
        <button className="btn primary" disabled={disabled || busy}>
          {busy && <Loader2 size={15} className="spin" />}
          {ok}
        </button>
      </footer>
    </form>
  )
}
export function Toggle({
  value,
  onChange,
  title,
  detail,
}: {
  value: boolean
  onChange: (value: boolean) => void
  title: string
  detail?: string
}) {
  return (
    <label className="toggle-row">
      <span className="grow">
        <b>{title}</b>
        {detail && <small>{detail}</small>}
      </span>
      <input type="checkbox" checked={value} onChange={(e) => onChange(e.target.checked)} />
      <i />
    </label>
  )
}
export function Options({ values }: { values: Record<string, string> }) {
  return (
    <>
      {Object.entries(values).map(([k, v]) => (
        <option key={k} value={k}>
          {v}
        </option>
      ))}
    </>
  )
}
export function Json({ value }: { value: unknown }) {
  return <pre className="raw">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>
}
