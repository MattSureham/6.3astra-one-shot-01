import { createContext, useContext } from 'react'
import type { Agent, Overlay, Page, Panel, Project, Runtime, Session, Snapshot, Trace } from './types'

export type Shared = {
  projects: Project[]
  runtimes: Runtime[]
  refreshRuntime: () => void
  theme: string
  toggleTheme: () => void
  choose: (id: string) => void
  ready: boolean
  notify: (text: string, isError?: boolean) => void
}
export type Workspace = Shared & {
  url: string
  state: Snapshot
  page: Page
  setPage: (page: Page) => void
  panel: Panel
  showPanel: (panel: Panel) => void
  right: boolean
  setRight: (v: boolean) => void
  left: boolean
  setLeft: (v: boolean) => void
  online: boolean
  tick: number
  overlay: Overlay | null
  open: (overlay: Overlay, stack?: boolean) => void
  close: () => void
  dismiss: () => void
  canBack: boolean
  refresh: () => Promise<void>
  session?: Session
  agent?: Agent
  goSession: (id: string, anchor?: string) => void
  anchor: string
  trace?: Trace
  inspect: (id: string) => void
  agentIndex: (id?: string | null) => number
  act: (fn: () => Promise<unknown>, note?: string) => Promise<void>
  archive: (type: string, id: string, value: boolean) => void
}
export const Hub = createContext<Workspace | null>(null)
export function useHub() {
  const ctx = useContext(Hub)
  if (!ctx) throw new Error('Missing workspace')
  return ctx
}
