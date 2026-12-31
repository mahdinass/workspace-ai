"""Windows job containment for child lifetime only, not access control."""
import ctypes as c
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from ctypes import wintypes as w


def run(argv, data, cwd, timeout, cancel=None, progress=None, env=None, *, reply=None,memory_mib=None,room=8388608):
    # Trusted isolated launcher waits on stdin until job assignment succeeds.
    wrapper = ("import json,sys,subprocess;args=json.loads(sys.stdin.buffer.readline());"
               "raise SystemExit(subprocess.run(args,input=sys.stdin.buffer.read()).returncode)")
    if reply:
        # Pass the pipe through without reading ahead into the child's first frame.
        wrapper = ("import json,sys,subprocess;args=json.loads(sys.stdin.buffer.raw.readline());"
                   "raise SystemExit(subprocess.run(args).returncode)")
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    proc = None
    try:
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Windows x64.
        limits = c.create_string_buffer(144)
        c.c_uint.from_buffer(limits, 16).value = 0x2000  # kill on last handle close
        if memory_mib:
            c.c_uint.from_buffer(limits,16).value |= 0x200  # JOB_OBJECT_LIMIT_JOB_MEMORY
            c.c_size_t.from_buffer(limits,120).value=memory_mib*2**20
        if not kernel.SetInformationJobObject(job, 9, limits, len(limits)):
            raise c.WinError(c.get_last_error())
        if not Path(argv[0]).is_absolute() or Path(argv[0]).suffix.lower() != ".exe":
            raise ValueError("Absolute executable required")
        proc = subprocess.Popen([sys.executable, "-I", "-c", wrapper], cwd=cwd, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        if not kernel.AssignProcessToJobObject(job, int(proc._handle)):
            raise c.WinError(c.get_last_error())
        lines, faults = [], []
        def send():
            try:
                proc.stdin.write(json.dumps(argv).encode() + b"\n" + data)
                if reply:
                    proc.stdin.flush()
                else:
                    proc.stdin.close()
            except BrokenPipeError:
                pass

        def receive():
            total = 0
            try:
                for line in iter(lambda: proc.stdout.readline(max(1048576,room//8)+1), b""):
                    total += len(line)
                    if total > room or len(line) > max(1048576,room//8):
                        raise ValueError("Output limit")
                    lines.append(line)
                    if progress:
                        progress(line)
                    if reply and not proc.stdin.closed:
                        response = reply(line)
                        if response == b"":
                            proc.stdin.close()
                        elif response is not None:
                            proc.stdin.write(response)
                            proc.stdin.flush()
            except Exception as exc:
                faults.append(exc)

        threads = [threading.Thread(target=f, daemon=True) for f in (send, receive)]
        for thread in threads:
            thread.start()
        end = time.monotonic() + timeout
        while proc.poll() is None:
            if faults:
                raise faults[0]
            if cancel and cancel.is_set():
                raise InterruptedError("Cancelled")
            if time.monotonic() >= end:
                raise TimeoutError("Deadline reached")
            time.sleep(.025)
        kernel.TerminateJobObject(job, 1)
        for thread in threads:
            thread.join(2)
            if thread.is_alive():
                raise RuntimeError("Pipe did not close")
        if faults:
            raise faults[0]
        return proc.returncode, b"".join(lines)
    finally:
        kernel.CloseHandle(job)
        if proc:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            if not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
            proc.stdout.close()
