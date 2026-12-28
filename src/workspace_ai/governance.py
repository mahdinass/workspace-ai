"""Control-plane limits, evidence checks and domain-specific offline metrics."""
import hashlib
import json
import time
import ctypes
from contextlib import ExitStack, contextmanager
from .config import checked_path
from .tools import lease


def free_mib():
    # MEMORYSTATUSEX: DWORD length/load, uint64 total physical, available physical.
    buf=(ctypes.c_uint64*8)()
    buf[0]=64
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(buf):
        raise ctypes.WinError()
    return buf[2]//2**20


def evidence(root, expected):
    """Expected hashes must be supplied by an independent reviewer."""
    findings={}
    for criterion, checks in expected.items():
        if not checks:
            findings[criterion]="human"
            continue
        passed=[]
        for path, digest in checks.items():
            file=checked_path(root,path)
            if not file.is_file():
                passed.append(False)
                continue
            with file.open("rb") as f:
                passed.append(hashlib.file_digest(f,"sha256").hexdigest()==digest)
        findings[criterion]="passed" if all(passed) else ("partial" if any(passed) else "failed")
    return findings


class Governor:
    def __init__(self,ledger,limits):
        self.ledger,self.limits=ledger,limits
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS metrics(
            operation TEXT PRIMARY KEY REFERENCES operations(id), domain TEXT, category TEXT,
            complexity INTEGER, role TEXT, provider TEXT, requested TEXT, actual TEXT,
            duration REAL, usage TEXT, status TEXT, outcome TEXT, errors TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS cooldown(provider TEXT PRIMARY KEY, until REAL)")

    def exhausted(self,provider,seconds):
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO cooldown VALUES (?,?) ON CONFLICT(provider) "
                       "DO UPDATE SET until=max(until,excluded.until)",(provider,time.time()+max(1,seconds)))

    @contextmanager
    def slot(self, provider, *, waits_for_quota=False):
        if free_mib()<self.limits.free_ram_mib:
            raise BlockingIOError("Memory reserve reached")
        with self.ledger.transaction() as db:
            if not waits_for_quota and db.execute("SELECT 1 FROM cooldown WHERE provider=? AND until>?",
                          (provider,time.time())).fetchone():
                raise BlockingIOError("Provider cooldown")
        with ExitStack() as group:
            for prefix,count in [("all",self.limits.concurrency),
                                 (provider,self.limits.provider_runs.get(provider,self.limits.concurrency))]:
                for i in range(count):
                    try:
                        group.enter_context(lease(self.ledger.path.parent/f"{prefix}-{i}.lock"))
                        break
                    except OSError:
                        continue
                else:
                    raise BlockingIOError("Capacity reached")
            yield

    def record(self,op,m,task,result):
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (op,m.project.domain,task.capability,task.complexity,task.role,
                        result.request.provider,result.request.model,result.actual_model,
                        result.elapsed,json.dumps(result.usage) if result.usage is not None else None,
                        result.status,None,json.dumps([e for e in result.errors if e in
                            ('TimeoutError','InterruptedError','ValueError','PermissionError')])))

    def assess(self,op,passed):
        if type(passed) is not bool:
            raise ValueError("Independent boolean finding required")
        with self.ledger.transaction() as db:
            if db.execute("UPDATE metrics SET outcome=? WHERE operation=? AND outcome IS NULL",
                          ("passed" if passed else "failed",op)).rowcount!=1:
                row=db.execute("SELECT outcome FROM metrics WHERE operation=?",(op,)).fetchone()
                if row != ("passed" if passed else "failed",):
                    raise ValueError("Unknown or conflicting review")

    def report(self,domain,category,minimum=10):
        with self.ledger.transaction() as db:
            return db.execute("""SELECT provider,actual,complexity,role,count(*),
                   avg(outcome='passed'),avg(duration) FROM metrics
                   WHERE domain=? AND category=? AND actual IS NOT NULL AND outcome IS NOT NULL
                   GROUP BY provider,actual,complexity,role HAVING count(*)>=?""",
                   (domain,category,max(2,minimum))).fetchall()
