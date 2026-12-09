"""State store in SQLite. Main reason it exists: the simulator CLEARS the inbox after every /plan,
so we must keep our own copy of every message, briefing, plan and result."""
import json
import os
import sqlite3
import time

DB_PATH = os.getenv("PLANNER_DB", os.path.join(os.path.dirname(__file__), "..", "data", "planner.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (            -- one 'run' = one play-through of a scenario from day 1
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario TEXT, started_at REAL
);
CREATE TABLE IF NOT EXISTS run_master (    -- master data used by a run (for the screens)
    run_id INTEGER PRIMARY KEY, json TEXT
);
CREATE TABLE IF NOT EXISTS briefings (
    run_id INTEGER, day INTEGER, json TEXT, saved_at REAL,
    PRIMARY KEY (run_id, day)
);
CREATE TABLE IF NOT EXISTS messages (        -- every inbox message, never deleted
    run_id INTEGER, msg_id TEXT, day INTEGER, sender TEXT, channel TEXT, text TEXT,
    parsed_json TEXT,                        -- filled in Phase 4 (AI message parser)
    PRIMARY KEY (run_id, msg_id)
);
CREATE TABLE IF NOT EXISTS explanations (  -- Phase 5: every plan version with its explanation
    run_id INTEGER, day INTEGER, version INTEGER, trigger TEXT, elapsed_ms REAL, json TEXT, created REAL,
    PRIMARY KEY (run_id, day, version)
);
CREATE TABLE IF NOT EXISTS approvals (      -- Phase 5: decisions a human should approve
    run_id INTEGER, item_id TEXT, day INTEGER, kind TEXT, text TEXT, status TEXT, decided_at REAL,
    PRIMARY KEY (run_id, item_id)
);
CREATE TABLE IF NOT EXISTS plans (
    run_id INTEGER, day INTEGER, plan_json TEXT, issues_json TEXT,
    dry_run_json TEXT, result_json TEXT, planner TEXT, elapsed_ms REAL,
    PRIMARY KEY (run_id, day)
);
"""


_READY = set()


class Store:
    def __init__(self, path=DB_PATH):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        key = os.path.abspath(path)
        if key not in _READY:                       # create tables once per process, not on every request
            self.db.executescript(SCHEMA)
            _READY.add(key)

    def new_run(self, scenario, master=None):
        cur = self.db.execute("INSERT INTO runs(scenario, started_at) VALUES (?, ?)", (scenario, time.time()))
        if master is not None:
            self.db.execute("INSERT OR REPLACE INTO run_master VALUES (?, ?)", (cur.lastrowid, json.dumps(master)))
        self.db.commit()
        return cur.lastrowid

    # ---- read helpers for the planner screens (dashboard.py)
    def runs(self):
        return [dict(r) for r in self.db.execute(
            "SELECT r.run_id, r.scenario, r.started_at, MAX(e.day) AS day, COUNT(e.version) AS versions "
            "FROM runs r LEFT JOIN explanations e ON e.run_id = r.run_id GROUP BY r.run_id ORDER BY r.run_id DESC")]

    def master(self, run_id):
        row = self.db.execute("SELECT json FROM run_master WHERE run_id=?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def briefing(self, run_id, day):
        row = self.db.execute("SELECT json FROM briefings WHERE run_id=? AND day=?", (run_id, day)).fetchone()
        return json.loads(row[0]) if row else None

    def versions(self, run_id, day):
        return [{"version": r[0], "trigger": r[1], "elapsed_ms": r[2], "created": r[3]} for r in self.db.execute(
            "SELECT version, trigger, elapsed_ms, created FROM explanations WHERE run_id=? AND day=? ORDER BY version",
            (run_id, day))]

    def explanation(self, run_id, day, version=None):
        if version is None:
            row = self.db.execute("SELECT json FROM explanations WHERE run_id=? AND day=? ORDER BY version DESC LIMIT 1",
                                  (run_id, day)).fetchone()
        else:
            row = self.db.execute("SELECT json FROM explanations WHERE run_id=? AND day=? AND version=?",
                                  (run_id, day, version)).fetchone()
        return json.loads(row[0]) if row else None

    def latest_change(self, run_id):
        """A number that changes whenever something new is saved (the dashboard polls it)."""
        a = self.db.execute("SELECT COALESCE(MAX(created),0) FROM explanations WHERE run_id=?", (run_id,)).fetchone()[0]
        b = self.db.execute("SELECT COALESCE(MAX(decided_at),0) FROM approvals WHERE run_id=?", (run_id,)).fetchone()[0]
        return max(a, b)

    def approvals(self, run_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM approvals WHERE run_id=? ORDER BY day DESC, item_id", (run_id,))]

    def cost_history(self, run_id):
        out = []
        for day, res in self.db.execute("SELECT day, result_json FROM plans WHERE run_id=? ORDER BY day", (run_id,)):
            r = json.loads(res or "{}")
            if "cost_so_far" in r:
                out.append({"day": day, "cost": r["cost_so_far"]})
        return out

    def save_briefing(self, run_id, b):
        self.db.execute("INSERT OR REPLACE INTO briefings VALUES (?,?,?,?)", (run_id, b["day"], json.dumps(b), time.time()))
        for m in b.get("inbox", []):
            self.db.execute("INSERT OR IGNORE INTO messages(run_id,msg_id,day,sender,channel,text) VALUES (?,?,?,?,?,?)",
                            (run_id, m["id"], m["day"], m.get("from_"), m.get("channel"), m["text"]))
        self.db.commit()

    def save_plan(self, run_id, day, plan, issues, dry, result, planner, elapsed_ms):
        self.db.execute("INSERT OR REPLACE INTO plans VALUES (?,?,?,?,?,?,?,?)",
                        (run_id, day, json.dumps(plan), json.dumps(issues), json.dumps(dry), json.dumps(result), planner, elapsed_ms))
        self.db.commit()

    def save_parsed(self, run_id, msg_id, record):
        """Phase 4: what the parser made of a message (facts, errors, held for approval)."""
        self.db.execute("UPDATE messages SET parsed_json=? WHERE run_id=? AND msg_id=?",
                        (json.dumps(record, default=str), run_id, msg_id))
        self.db.commit()

    def save_explanation(self, run_id, exp):
        self.db.execute("INSERT OR REPLACE INTO explanations VALUES (?,?,?,?,?,?,?)",
                        (run_id, exp["day"], exp["version"], exp["trigger"], exp.get("elapsed_ms"),
                         json.dumps(exp, default=str), time.time()))
        for a in exp["approvals"]:     # new items start pending; decisions already taken are kept
            self.db.execute("INSERT OR IGNORE INTO approvals VALUES (?,?,?,?,?,?,?)",
                            (run_id, a["id"], exp["day"], a["kind"], a["text"], "pending", None))
        self.db.commit()

    def decisions(self, run_id):
        """{item_id: status} for items a human has approved or rejected."""
        return {r[0]: r[1] for r in self.db.execute(
            "SELECT item_id, status FROM approvals WHERE run_id=? AND status != 'pending'", (run_id,))}

    def decide(self, run_id, item_id, status):
        if status not in ("approved", "rejected"):
            raise ValueError("status must be approved or rejected")
        self.db.execute("UPDATE approvals SET status=?, decided_at=? WHERE run_id=? AND item_id=?",
                        (status, time.time(), run_id, item_id))
        self.db.commit()

    def all_messages(self, run_id):
        """Every message since day 1: this is the system's 'memory'."""
        return [dict(r) for r in self.db.execute("SELECT * FROM messages WHERE run_id=? ORDER BY day, msg_id", (run_id,))]