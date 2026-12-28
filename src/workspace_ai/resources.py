"""Resource sampling and local checkpoint snapshots. No global process inventory."""
import ctypes as c
import os
import sqlite3
import json
import shutil
import time
import uuid
from pathlib import Path
from contextlib import closing,contextmanager,ExitStack
from .tools import lease
from .governance import free_mib


def sample(home):
    buf=(c.c_size_t*10)()
    buf[0]=c.sizeof(buf)
    if not c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(-1),c.byref(buf),c.sizeof(buf)):
        raise c.WinError()
    return dict(free_mib=free_mib(),working_mib=round(buf[2]/2**20,1),
                peak_mib=round(buf[1]/2**20,1),cpu_seconds=round(time.process_time(),3),
                disk_free_gib=round(shutil.disk_usage(home).free/2**30,2))


@contextmanager
def heavy(home,count):
    with ExitStack() as group:
        for idx in range(count):
            try:
                group.enter_context(lease(home/f"heavy-{idx}.lock"))
                break
            except OSError:
                continue
        else:
            raise BlockingIOError("Heavy project limit")
        yield


def backup(home):
    """Run with controller stopped. Each snapshot is database-consistent."""
    target=home/"recovery"/uuid.uuid4().hex
    target.mkdir(parents=True)
    for name in ("operations.sqlite","graph.sqlite"):
        source=home/"databases"/name
        if not source.is_file():
            continue
        with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as a, \
             closing(sqlite3.connect(target/name)) as b:
            a.backup(b)
            if b.execute("PRAGMA integrity_check").fetchone()!=("ok",):
                raise RuntimeError("Integrity check failed")
    return target
