export type Project = {
  id: string
  name: string
  root: string
  description: string
  archived: number
  git: number
  branch: string
  files: string[]
  updated_at: string
  agent_count?: number
  running?: number
}
export type Runtime = {
  id: string
  name: string
  available: boolean
  providers: string[]
  models: string[]
  version: string
  detail: string
}
export type AgentConfig = {
  name: string
  role: string
  instructions: string
  runtime: string
  provider: string
  model: string
  orchestrator: boolean
  access: 'none' | 'read' | 'review'
  budget: number
}
export type Agent = Omit<AgentConfig, 'orchestrator'> & {
  updated_at: string
  id: string
  project_id: string
  archived: number
  orchestrator: number
}
export type Session = {
  id: string
  title: string
  agent_id: string | null
  private: number
  imported: number
  archived: number
  last_run_id: string | null
  state: string | null
  message_count: number
  updated_at: string
}
export type ToolScope = 'all' | 'workspace' | 'read' | 'answer'
export type Evidence = {
  id: string
  seq: number
  type: 'memory' | 'message' | 'task' | 'workspace'
  title: string
  text: string
  role: string
  session_id: string | null
  session_title: string | null
  agent_id: string | null
  agent_name: string | null
  task_id: string | null
  created_at: string
  expires_at: string | null
  run_id: string | null
  audience: string[]
  excluded: string
  imported?: number
  metadata: {
    aliases?: string[]
    deliverable?: string
    tool_scope?: ToolScope
    tool?: string
    import_id?: string
    line?: number
  }
  aliases?: string[]
  kind?: string
  category?: string
  version?: number
  memory_state?: string
  task_state?: string
  reasons?: string[]
  score?: number
  previous_id?: string
}
export type Citation = {
  id: string
  item_id: string | null
  actor_name: string | null
  note: string
  created_at: string
}
export type Memory = Evidence & {
  pinned: number
  kind: string
  version: number
  category: string
  reason: string
  state: string
  source_count: number
  changed_at: string | null
  change_reason: string | null
  changed_by?: string
  sources?: Citation[]
}
export type Task = Evidence & {
  agent_id: string
  session_id: string
  state: string
  parent_id: string | null
  requester_name: string | null
  requester_id: string | null
  result_id: string | null
  result: string | null
  updated_at: string
  result_excluded: string | null
}
export type PacketItem = Evidence & {
  tokens: number
  cross_session: boolean
  truncated: boolean
  updated: boolean
}
export type Packet = {
  as_of?: string
  since?: string
  query: string
  items: PacketItem[]
  used: number
  budget: number
  rendered: string
  restricted: boolean
  workspace_used?: boolean
  omitted: { id: string; title: string; reason: string }[]
  retired: { id: string; version: number; title: string; state: string }[]
  tool_context?: { query: string; items: PacketItem[]; budget: number; used: number }[]
}
export type Call = {
  id: string
  prompt: string
  output: string
  ordinal: number
  created_at: string
  ended_at: string | null
  usage: {
    input_tokens?: number
    output_tokens?: number
    astra?: {
      input: number
      feedback: number
      results: {
        tool: string
        ok: boolean | null
        tokens: number
        path?: string
        sha256?: string
        offset?: number
        next_offset?: number
        truncated?: boolean
      }[]
    }
  }
}
export type Journal = {
  seq: number
  session_id: string | null
  run_id: string | null
  kind: string
  created_at: string
  data: Record<string, unknown> & {
    text?: string
    tool?: string
    call_id?: string
    id?: string
    error?: string
    ok?: boolean
  }
}
export type Run = {
  id: string
  session_id: string
  task_id: string | null
  input_id: string
  output_id: string
  agent_id: string
  state: string
  error: string
  created_at: string
  ended_at: string
  used?: number
  budget?: number
  runtime: string
  model: string
  provider: string
  restricted: number
  writes?: number | null
  blocked_write?: 'conflict' | 'rejected' | 'failed' | null
  uncertain?: number
}
export type Trace = Run & {
  config?: { tool_scope?: ToolScope }
  context: Partial<Packet>
  calls: Call[]
  events: Journal[]
  approvals: Approval[]
  stale: { id: string; title: string; excluded: string; state: string | null; changed_by: string | null }[]
}
export type Timeline = { session: Session; messages: Evidence[]; has_more: boolean; runs: Run[] }
export type Approval = {
  id: string
  agent_id: string
  run_id: string
  operation: string
  state: string
  path: string
  payload: { path: string; diff: string; text: string; base_sha256: string; restricted: boolean }
}
export type Snapshot = {
  project: Project
  agents: Agent[]
  sessions: Session[]
  cursor: number
  tasks: (Pick<Task, 'id' | 'title' | 'agent_id' | 'session_id' | 'agent_name' | 'parent_id' | 'state'> & {
    tool_scope: ToolScope
  })[]
  memory: Memory[]
  approvals: Approval[]
  counts: Record<string, number>
}
export type FileEntry = { name: string; path: string; kind: 'dir' | 'file'; size: number }
export type Source = {
  item: Evidence
  session: Session | null
  parents: Evidence[]
  origin: { format: string; filename: string; line: number; external_id: string; raw: unknown } | null
}
export type ImportResult = {
  count: number
  total: number
  session_id: string
  format: string
  errors: { line: number; message: string }[]
  error_count: number
  skipped: number
  duplicates: number
  sample: { line: number; role: string; text: string }[]
}
export type Page = 'chat' | 'memory' | 'tasks' | 'search' | 'archive'
export type Panel = 'context' | 'inspector' | 'files'
export type Overlay =
  | { type: 'agent'; agent?: Agent }
  | { type: 'session'; aid?: string }
  | { type: 'rename'; session?: Session }
  | { type: 'task'; parent?: Task; agent?: Agent }
  | { type: 'taskInfo'; id: string }
  | { type: 'note'; original?: Memory; source?: Evidence; resolve?: Memory }
  | { type: 'versions'; id: string }
  | { type: 'source'; id: string }
  | { type: 'trace'; id: string; section?: 'prompt' | 'events' }
  | { type: 'approval'; id: string }
  | { type: 'import' }
  | { type: 'settings' }
  | { type: 'project' }
  | { type: 'switch' }
  | { type: 'send'; agent?: Agent }
  | { type: 'confirm'; title: string; message: string; action: string; next: () => Promise<void> }
