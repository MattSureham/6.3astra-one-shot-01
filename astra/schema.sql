-- A project is the authorization boundary, even when two roots are identical.
CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, root TEXT NOT NULL, description TEXT NOT NULL,
 git INTEGER NOT NULL, branch TEXT NOT NULL, files TEXT NOT NULL DEFAULT '[]',
 archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 name TEXT NOT NULL COLLATE NOCASE, role TEXT NOT NULL, instructions TEXT NOT NULL,
 runtime TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
 access TEXT NOT NULL CHECK(access IN ('none','read','review')),
 orchestrator INTEGER NOT NULL DEFAULT 0, budget INTEGER NOT NULL,
 archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(project_id,name), UNIQUE(project_id,id)
);
CREATE TABLE IF NOT EXISTS sessions (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), agent_id TEXT,
 title TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0,
 archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 imported INTEGER NOT NULL DEFAULT 0, last_context_at TEXT,
 UNIQUE(project_id,id), FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id)
);
CREATE INDEX IF NOT EXISTS session_agent ON sessions(project_id,agent_id,updated_at DESC);

-- Canonical searchable objects. FTS stores tokens separately, never an authority.
CREATE TABLE IF NOT EXISTS items (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
 project_id TEXT NOT NULL REFERENCES projects(id),
 type TEXT NOT NULL CHECK(type IN ('message','memory','task')),
 title TEXT NOT NULL, text TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
 agent_id TEXT, session_id TEXT, task_id TEXT, run_id TEXT,
 audience TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,
 expires_at TEXT, excluded TEXT NOT NULL DEFAULT '', metadata TEXT NOT NULL DEFAULT '{}',
 UNIQUE(project_id,id),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(project_id,session_id) REFERENCES sessions(project_id,id)
);
CREATE INDEX IF NOT EXISTS item_scope ON items(project_id,type,seq DESC);
CREATE INDEX IF NOT EXISTS item_session ON items(project_id,session_id,type,seq DESC);
CREATE INDEX IF NOT EXISTS item_run ON items(project_id,run_id);
CREATE INDEX IF NOT EXISTS item_task ON items(project_id,task_id);
CREATE INDEX IF NOT EXISTS item_expiry ON items(expires_at) WHERE expires_at IS NOT NULL AND excluded='';
CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(title,body,tokenize='unicode61 remove_diacritics 2');

CREATE TABLE IF NOT EXISTS knowledge (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, key_norm TEXT NOT NULL, version INTEGER NOT NULL,
 kind TEXT NOT NULL, category TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('active','conflict','superseded','revoked','expired')),
 reason TEXT NOT NULL, previous_id TEXT, changed_by TEXT, changed_at TEXT, change_reason TEXT,
 pinned INTEGER NOT NULL DEFAULT 0, digest TEXT NOT NULL,
 UNIQUE(project_id,key_norm,version),
 FOREIGN KEY(project_id,id) REFERENCES items(project_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_knowledge ON knowledge(project_id,key_norm) WHERE state='active';
CREATE INDEX IF NOT EXISTS memory_state ON knowledge(project_id,state,pinned);
CREATE INDEX IF NOT EXISTS active_vocabulary ON knowledge(project_id,id)
 WHERE category='term' AND kind='fact' AND state='active';
CREATE TABLE IF NOT EXISTS sources (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, memory_id TEXT NOT NULL REFERENCES knowledge(id),
 item_id TEXT, actor_id TEXT, note TEXT NOT NULL, created_at TEXT NOT NULL,
 FOREIGN KEY(project_id,item_id) REFERENCES items(project_id,id)
);
CREATE INDEX IF NOT EXISTS source_memory ON sources(project_id,memory_id);
-- Invalidation can cross several generations of replies. Do not delete provenance.
CREATE TABLE IF NOT EXISTS dependencies (
 parent_id TEXT NOT NULL REFERENCES items(id), child_id TEXT NOT NULL REFERENCES items(id),
 PRIMARY KEY(parent_id,child_id)
);
CREATE INDEX IF NOT EXISTS deps_child ON dependencies(child_id);

-- Intersection of source permissions. Each row contains an OR list of grants.
-- The item itself AND every inherited rule must permit the current principal.
CREATE TABLE IF NOT EXISTS inherited_rules (
 item_id TEXT NOT NULL REFERENCES items(id),
 labels TEXT NOT NULL,
 PRIMARY KEY(item_id,labels)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, parent_id TEXT, requester_id TEXT,
 requester_session_id TEXT, state TEXT NOT NULL, result_id TEXT, updated_at TEXT NOT NULL,
 FOREIGN KEY(project_id,id) REFERENCES items(project_id,id),
 FOREIGN KEY(project_id,parent_id) REFERENCES items(project_id,id),
 FOREIGN KEY(project_id,requester_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(project_id,requester_session_id) REFERENCES sessions(project_id,id),
 FOREIGN KEY(project_id,result_id) REFERENCES items(project_id,id)
);
CREATE INDEX IF NOT EXISTS task_state ON tasks(project_id,state,updated_at DESC);

CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, session_id TEXT NOT NULL, agent_id TEXT NOT NULL,
 task_id TEXT, input_id TEXT NOT NULL, output_id TEXT, retry_of TEXT,
 runtime TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
 state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', restricted INTEGER NOT NULL DEFAULT 0,
 context TEXT NOT NULL DEFAULT '{}', config TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT,
 FOREIGN KEY(project_id,session_id) REFERENCES sessions(project_id,id),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(project_id,task_id) REFERENCES items(project_id,id),
 FOREIGN KEY(project_id,input_id) REFERENCES items(project_id,id),
 FOREIGN KEY(project_id,output_id) REFERENCES items(project_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS session_busy ON runs(session_id)
 WHERE state IN ('queued','running','waiting','stopping');
CREATE UNIQUE INDEX IF NOT EXISTS task_busy ON runs(task_id)
 WHERE task_id IS NOT NULL AND state IN ('queued','running','waiting','stopping');
CREATE INDEX IF NOT EXISTS run_session ON runs(project_id,session_id,created_at DESC);
CREATE INDEX IF NOT EXISTS run_project ON runs(project_id,created_at DESC);
CREATE TABLE IF NOT EXISTS calls (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
 ordinal INTEGER NOT NULL, prompt TEXT NOT NULL, output TEXT NOT NULL DEFAULT '',
 usage TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, ended_at TEXT,
 UNIQUE(run_id,ordinal)
);
CREATE TABLE IF NOT EXISTS approvals (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
 agent_id TEXT NOT NULL, operation TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
 result TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS approval_state ON approvals(project_id,state);
CREATE INDEX IF NOT EXISTS approval_run ON approvals(run_id,state);
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id),
 session_id TEXT, run_id TEXT, kind TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_project ON events(project_id,seq);
CREATE INDEX IF NOT EXISTS event_run ON events(project_id,run_id,seq);
CREATE TABLE IF NOT EXISTS imports (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, session_id TEXT NOT NULL, format TEXT NOT NULL,
 identity TEXT NOT NULL, filename TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(project_id,format,identity),
 FOREIGN KEY(project_id,session_id) REFERENCES sessions(project_id,id)
);
CREATE TABLE IF NOT EXISTS imported_records (
 import_id TEXT NOT NULL REFERENCES imports(id), external_id TEXT NOT NULL, item_id TEXT NOT NULL UNIQUE REFERENCES items(id),
 raw TEXT NOT NULL, line INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(import_id,external_id)
);
-- A generic transcript may lack a runtime session ID. Record aliases for
-- the exact contents and for renames without reviving already retired text.
CREATE TABLE IF NOT EXISTS import_aliases (
 project_id TEXT NOT NULL REFERENCES projects(id), format TEXT NOT NULL,
 alias TEXT NOT NULL, import_id TEXT NOT NULL REFERENCES imports(id),
 PRIMARY KEY(project_id, format, alias)
) WITHOUT ROWID;
PRAGMA user_version = 1;
