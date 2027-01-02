"""Durable, agent-private plans and delegated task status."""

from contextlib import closing, contextmanager
import json
import os
import sqlite3
import time

from .settings import ArvexError


ACTIVE = ("queued", "running")
MAX_SUBAGENTS = 8
ACTIVITIES = ("chatting", "analysing", "planning", "developing", "supervising", "researching", "testing", "reviewing", "executing")


def operation_activity(operation):
    if operation in ("plan", "plan_step", "cancel_plan"):
        return "planning"
    if operation in ("spawn_subagent", "spawn_subagents", "message_subagent", "wait_subagents", "list_subagents", "cancel_subagent"):
        return "supervising"
    if operation == "review_subagent":
        return "reviewing"
    if operation in ("create", "edit", "delete", "mkdir", "patch"):
        return "developing"
    if operation in ("list", "read", "read_range", "search", "load_skill", "find_tools", "describe_tool", "read_artifact"):
        return "researching"
    if operation in ("execute", "mcp", "desktop"):
        return "executing"
    if operation in ("final", "ask_user", "send_parent"):
        return "chatting"
    return "analysing"


class WorkflowStore:
    def __init__(self, agent):
        self.agent = agent
        self.path = agent.state_dir / "work.sqlite3"

    @contextmanager
    def connect(self):
        self.agent.check_identity()
        if self.path.is_symlink() or (self.path.exists() and (not self.path.is_file() or self.path.stat().st_nlink != 1)):
            raise ArvexError("Workflow state must be a regular private database.")
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript('''
                CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, template TEXT NOT NULL,
                    task TEXT NOT NULL, tier TEXT NOT NULL, scope TEXT NOT NULL, access TEXT NOT NULL,
                    status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    pid INTEGER NOT NULL, deadline REAL NOT NULL, created REAL NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, sender TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_history (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS model_calls (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, worker TEXT NOT NULL,
                    created REAL NOT NULL, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turn_runs (
                    id TEXT PRIMARY KEY, channel TEXT NOT NULL, revision TEXT NOT NULL,
                    started REAL NOT NULL, finished REAL, status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_actions (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, operation TEXT NOT NULL,
                    status TEXT NOT NULL, duration_seconds REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS run_actions_by_run ON run_actions(run_id);
                CREATE TABLE IF NOT EXISTS task_requests (
                    request_id TEXT PRIMARY KEY, signature TEXT NOT NULL, task_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turn_effects (
                    message_id TEXT PRIMARY KEY, signature TEXT NOT NULL,
                    operation TEXT NOT NULL, status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_artifacts (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, worker TEXT NOT NULL,
                    created REAL NOT NULL, operation TEXT NOT NULL, content TEXT NOT NULL,
                    original_chars INTEGER NOT NULL, sha256 TEXT NOT NULL
                );
            ''')
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            for name, definition in (("review_status", "TEXT NOT NULL DEFAULT 'pending'"),
                                     ("verification", "TEXT NOT NULL DEFAULT ''"),
                                     ("history_cleared", "INTEGER NOT NULL DEFAULT 0"),
                                     ("activity", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            if "history_cleared" not in columns:
                db.execute("INSERT INTO task_history(task_id, role, content, created) SELECT id, 'user', task, created FROM tasks")
                db.execute("INSERT INTO task_history(task_id, role, content, created) SELECT id, 'assistant', result, updated FROM tasks WHERE result != ''")
            db.commit()
            yield db

    def state(self):
        if not self.path.exists():
            return {"status": "idle", "plan": None}
        with self.connect() as db:
            row = db.execute("SELECT value FROM state WHERE id = 1").fetchone()
        state = json.loads(row[0]) if row else {"status": "idle", "plan": None}
        if state.get("status") == "running" and state.get("pid"):
            dead = time.time() > (state.get("deadline") or 0)
            try:
                os.kill(state["pid"], 0)
            except ProcessLookupError:
                dead = True
            except PermissionError:
                pass
            if dead:
                state = self.update_state(status="interrupted")
        return state

    def update_state(self, **changes):
        if "status" in changes and changes["status"] != "running":
            changes["activity"] = None
        with self.connect() as db:
            row = db.execute("SELECT value FROM state WHERE id = 1").fetchone()
            state = json.loads(row[0]) if row else {"status": "idle", "plan": None}
            state.update(changes, updated=time.time())
            db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)", (json.dumps(state),))
        return state

    def set_activity(self, value, *, task_id=None):
        if value not in ACTIVITIES:
            raise ArvexError("Choose a known activity: " + ", ".join(ACTIVITIES) + ".")
        with self.connect() as db:
            if task_id is not None:
                db.execute("UPDATE tasks SET activity = ?, updated = ? WHERE id = ? AND status = 'running'",
                           (value, time.time(), task_id))
            else:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT value FROM state WHERE id = 1").fetchone()
                state = json.loads(row[0]) if row else {}
                if state.get("status") == "running":
                    state.update(activity=value, updated=time.time())
                    db.execute("UPDATE state SET value = ? WHERE id = 1", (json.dumps(state),))

    @staticmethod
    def _reap_tasks(db):
        now = time.time()
        running = db.execute("SELECT id, task, pid, deadline FROM tasks WHERE status IN (?, ?)", ACTIVE).fetchall()
        for task in running:
            if not task["task"].strip():
                status, error = "cancelled", "The worker has no assignment."
            else:
                status, error = "interrupted", "The worker stopped or reached its time limit."
                if task["pid"] > 0 and task["deadline"] > now:
                    try:
                        os.kill(task["pid"], 0)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        continue
                    else:
                        continue
            db.execute("UPDATE tasks SET status = ?, error = ?, activity = NULL, updated = ? "
                       "WHERE id = ? AND status IN (?, ?)", (status, error, now, task["id"], *ACTIVE))

    @staticmethod
    def _task_details(row):
        task = dict(row)
        task["scope"] = json.loads(task["scope"])
        task["history_cleared"] = bool(task["history_cleared"])
        task["archived"] = task["status"] not in ACTIVE
        if task["status"] != "running":
            task["activity"] = None
        task.pop("pid", None)
        task.pop("deadline", None)
        return task

    def tasks(self, *, archived=None, include=()):
        if not self.path.exists():
            return []
        with self.connect() as db:
            self._reap_tasks(db)
            where, values = "", ()
            order = "status NOT IN ('queued', 'running'), created DESC"
            if archived is not None:
                status_filter = "NOT IN" if archived else "IN"
                where, values = f"WHERE status {status_filter} (?, ?) ", ACTIVE
                order = "created DESC"
                if include:
                    where += "OR id IN (" + ", ".join("?" for _ in include) + ") "
                    values = (*values, *include)
            rows = db.execute("SELECT * FROM tasks " + where + "ORDER BY " + order + " LIMIT 100", values).fetchall()
        return [self._task_details(row) for row in rows]

    def task(self, task_id):
        if not self.path.exists():
            return None
        with self.connect() as db:
            self._reap_tasks(db)
            row = db.execute("SELECT * FROM tasks WHERE id = ? OR name = ?", (task_id, task_id)).fetchone()
        return self._task_details(row) if row is not None else None

    def append_history(self, task_id, role, content):
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        if len(text) > 12_000:
            text = text[:12_000] + "\n[truncated]"
        with self.connect() as db:
            db.execute("""INSERT INTO task_history(task_id, role, content, created)
                SELECT id, ?, ?, ? FROM tasks WHERE id = ? AND history_cleared = 0
                AND (SELECT COUNT(*) FROM task_history WHERE task_id = ?) < 100""",
                       (role, text, time.time(), task_id, task_id))

    def history(self, task_id):
        task = self.task(task_id)
        if task is None:
            raise ArvexError("No subagent with that ID belongs to this agent.")
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT role, content, created FROM task_history WHERE task_id = ? ORDER BY id", (task["id"],))]

    def review(self, task_id, *, verified=None, evidence="", clear_history=False):
        if (verified is not None and type(verified) is not bool) or type(clear_history) is not bool or not isinstance(evidence, str) or len(evidence) > 2000:
            raise ArvexError("Provide verified/clear_history booleans and verification evidence of at most 2,000 characters.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id = ? OR name = ?", (task_id, task_id)).fetchone()
            if row is None:
                raise ArvexError("No subagent with that ID belongs to this agent.")
            if row["status"] != "completed":
                raise ArvexError("Only completed subagent jobs can be verified or have their history cleared.")
            if verified and not evidence.strip() and row["review_status"] != "verified":
                raise ArvexError("Record what was checked or tested before marking a subagent verified.")
            if clear_history and not (verified is True or (verified is None and row["review_status"] == "verified")):
                raise ArvexError("Keep the history until the task has been verified and tested.")
            review_status = row["review_status"] if verified is None else "verified" if verified else "pending"
            db.execute("UPDATE tasks SET review_status = ?, verification = ?, updated = ? WHERE id = ?",
                       (review_status, evidence.strip() or row["verification"], time.time(), row["id"]))
            if clear_history:
                db.execute("DELETE FROM task_history WHERE task_id = ?", (row["id"],))
                db.execute("DELETE FROM messages WHERE task_id = ?", (row["id"],))
                db.execute("UPDATE tasks SET task = '', result = '', error = '', history_cleared = 1 WHERE id = ?", (row["id"],))
        return self.task(row["id"])

    def delete_task(self, task_id):
        if not self.path.exists():
            return None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM tasks WHERE id = ? OR name = ?", (task_id, task_id)).fetchone()
            if row is None:
                return None
            worker = (row["id"],)
            db.execute("DELETE FROM tasks WHERE id = ?", worker)
            db.execute("DELETE FROM messages WHERE task_id = ?", worker)
            db.execute("DELETE FROM task_history WHERE task_id = ?", worker)
            db.execute("DELETE FROM tool_artifacts WHERE worker = ?", worker)
            # Keep the request ID binding so a delayed retry cannot restart a deleted task.
            return row["id"]

    def update_task(self, task_id, **changes):
        if changes.keys() - {"status", "result", "error"}:
            raise ArvexError("Invalid subagent state update.")
        if "status" in changes and changes["status"] != "running":
            changes["activity"] = None
        with self.connect() as db:
            db.execute("UPDATE tasks SET " + ", ".join(key + " = ?" for key in changes)
                       + ", updated = ? WHERE id = ? AND status IN (?, ?)",
                       (*changes.values(), time.time(), task_id, *ACTIVE))

    def start_task(self, task_id):
        with self.connect() as db:
            return db.execute("UPDATE tasks SET status = 'running', activity = 'analysing', updated = ? WHERE id = ? AND status = 'queued' AND deadline > ?",
                              (time.time(), task_id, time.time())).rowcount == 1

    def snapshot(self, *, include_archived=False):
        from .settings import read_json
        data = read_json(self.agent.path / "agent.json")
        tasks = self.tasks(archived=None if include_archived else False)
        active = [task for task in tasks if not task["archived"]]
        state = self.state()
        state.pop("pid", None)
        state.pop("deadline", None)
        state.pop("pending_worker_archive", None)
        state.pop("paused_workers", None)
        state["own_status"] = state.get("status", "idle")
        state["activity"] = state.get("activity") if state["status"] == "running" else None
        state["own_activity"] = state["activity"]
        if active and state["status"] != "running":
            state["status"] = "delegating"
            state["activity"] = "supervising"
        if include_archived:
            state["archived_subagents"] = [task for task in tasks if task["archived"]][:32]
        return {"agent": self.agent.name, **state, "subagents": active[:32], "capabilities": {
            "planning": data.get("planning_enabled", False), "subagents": data.get("subagents_enabled", True),
            "subagent_access": data.get("subagent_access", "read"), "max_subagents": data.get("max_subagents", 3)}}


def project_subagents(project):
    from .agent import agent_names, load_agent
    return [{**task, "parent": name} for name in agent_names(project)
            for task in WorkflowStore(load_agent(name, project)).tasks(archived=False)]


class AgentActivity:
    def __init__(self, agent, *, enabled=True):
        self.store, self.enabled = WorkflowStore(agent), enabled

    def __enter__(self):
        if self.enabled:
            self.store.update_state(status="running", activity="chatting", question="", pid=os.getpid(), deadline=time.time() + 600)
        return self

    def set(self, value):
        if self.enabled:
            self.store.set_activity(value)

    def __exit__(self, kind, value, traceback):
        if self.enabled:
            status = "failed" if kind else "waiting" if self.store.state().get("status") == "waiting" else "completed"
            self.store.update_state(status=status)


class Planning:
    def __init__(self, store):
        self.store = store

    def create(self, data):
        steps = data.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12 or any(not isinstance(step, str) or not step.strip() or len(step) > 400 for step in steps):
            raise ArvexError("Plans need 1–12 nonempty steps, each at most 400 characters.")
        current = self.store.state().get("plan")
        if current and current.get("status") != "cancelled" and any(step["status"] != "completed" for step in current["steps"]) and data.get("replace") is not True:
            raise ArvexError("Finish or update the current plan before creating another one.")
        plan = {"steps": [{"title": step.strip(), "status": "pending"} for step in steps], "question": "", "status": "active"}
        self.store.update_state(plan=plan)
        return plan

    def update(self, data):
        plan = self.store.state().get("plan")
        index, status = data.get("index"), data.get("status")
        if not plan or type(index) is not int or not 0 <= index < len(plan["steps"]) or status not in ("in_progress", "completed", "blocked"):
            raise ArvexError("Choose a valid plan step index and status: in_progress, completed, or blocked.")
        if any(step["status"] != "completed" for step in plan["steps"][:index]):
            raise ArvexError("Complete earlier plan steps before advancing.")
        plan["steps"][index]["status"] = status
        plan["status"] = "completed" if all(step["status"] == "completed" for step in plan["steps"]) else "active"
        plan["question"] = ""
        self.store.update_state(plan=plan)
        return plan

    def question(self, text):
        plan = self.store.state().get("plan")
        if plan:
            plan["question"] = text
        self.store.update_state(plan=plan, status="waiting", question=text)

    def pending(self):
        plan = self.store.state().get("plan")
        return bool(plan and plan.get("status") != "cancelled" and any(step["status"] != "completed" for step in plan["steps"]))

    def cancel(self):
        plan = self.store.state().get("plan")
        if plan:
            plan.update(status="cancelled", question="")
            self.store.update_state(plan=plan)
        return plan
