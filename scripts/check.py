"""Run the offline test suite and report metrics for this Python process."""
import ctypes as c
import time
import sys
from pathlib import Path

start = time.process_time()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import pytest

code = pytest.main(["-q"])
# PROCESS_MEMORY_COUNTERS begins with cb, PageFaultCount, PeakWorkingSetSize.
counters = (c.c_size_t * 10)()
size = c.sizeof(counters)
counters[0] = size
if not c.windll.psapi.GetProcessMemoryInfo(c.c_void_p(-1), c.byref(counters), size):
    raise c.WinError()
print(f"Peak working set {counters[1]/2**20:.2f} MiB, CPU {time.process_time()-start:.3f} s")
raise SystemExit(code)
