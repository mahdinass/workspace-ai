"""Atomic operation claims. Crashed claims stay pending until human reconciliation."""
import sqlite3
from pathlib import Path
from contextlib import closing, contextmanager


class Ledger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("Unsupported schema")
            if version == 0:
                db.execute("""CREATE TABLE operations(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, run TEXT NOT NULL,
                    status TEXT NOT NULL, evidence TEXT,
                    created TEXT DEFAULT CURRENT_TIMESTAMP)""")
                db.execute("""CREATE TABLE events(
                    seq INTEGER PRIMARY KEY, operation TEXT REFERENCES operations(id),
                    event TEXT NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP)""")
                db.execute("PRAGMA user_version=1")

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    def claim(self, op, project, run):
        with self.transaction() as db:
            created = db.execute(
                "INSERT INTO operations(id,project,run,status) VALUES(?,?,?,'pending') "
                "ON CONFLICT(id) DO NOTHING", (op, project, run)).rowcount
            if created:
                db.execute("INSERT INTO events(operation,event) VALUES(?,'claimed')", (op,))
            return bool(created)

    def finish(self, op, status, evidence):
        if status not in ("completed", "failed", "cancelled") or not evidence:
            raise ValueError("Evidence required")
        with self.transaction() as db:
            if not db.execute("UPDATE operations SET status=?, evidence=? "
                              "WHERE id=? AND status='pending'", (status, evidence, op)).rowcount:
                raise ValueError("No open claim")
            db.execute("INSERT INTO events(operation,event) VALUES(?,?)", (op, status))

    def settle(self, run, evidence):
        """Close claims a stopped goal left open. Its provider calls are text-only."""
        with self.transaction() as db:
            rows = db.execute("SELECT id FROM operations WHERE run=? AND status='pending'", (run,)).fetchall()
            for op, in rows:
                db.execute("UPDATE operations SET status='cancelled', evidence=? WHERE id=?", (evidence, op))
                db.execute("INSERT INTO events(operation,event) VALUES(?,'cancelled')", (op,))
            return len(rows)

    def pending(self):
        with self.transaction() as db:
            return db.execute("SELECT id FROM operations WHERE status='pending'").fetchall()

    def backup(self, target: Path):
        target.touch(exist_ok=False)
        with closing(sqlite3.connect(self.path)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("Backup failed integrity check")
