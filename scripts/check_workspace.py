"""Serve and exercise the actual v0.2 application using isolated fixtures only."""
import ctypes
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE.parent/"src"),str(HERE.parent/"tests")]
from workspace_ai import console
from test_workspace import prepare, provider_fixture


def main():
    console.PORT=18765
    ctypes.windll.user32.SetProcessDPIAware()
    width,height=(ctypes.windll.user32.GetSystemMetrics(i) for i in (0,1))
    if min(width,height)<600:
        raise RuntimeError("Display resolution unavailable")
    destination=HERE.parent/"artifacts/v0.2/refined"
    destination.mkdir(parents=True,exist_ok=True)
    browser=Path(sys.executable).parents[2]/"browser"
    print(f"Display resolution {width} × {height}",flush=True)
    with tempfile.TemporaryDirectory(prefix="workspace-ui-fixture-") as directory:
        root=Path(directory)
        ctl=prepare(root,setattr)
        ctl.policy.browser_delay=11
        key=secrets.token_urlsafe(32)
        app=console.application(key,ctl,provider_reader=provider_fixture)
        app.state.offline_fixture=True
        app.state.database_status=lambda:"Offline fixture · local memory fixture"
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=console.PORT,
            log_level="error",access_log=False,proxy_headers=False,timeout_keep_alive=3600))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",console.PORT));listener.listen()
            thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True);thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                if not server.started:raise RuntimeError("Fixture server did not start")
                subprocess.run([r"C:\Program Files\nodejs\node.exe",HERE/"check_workspace.cjs",str(width),str(height),str(destination)],
                               cwd=browser,input=key.encode(),check=True,timeout=120)
                if ctl.active or ctl.store.ledger.pending():raise RuntimeError("Fixture work still active or uncertain")
            finally:
                server.should_exit=True;thread.join(10)
                if thread.is_alive():raise RuntimeError("Fixture server failed to stop")


if __name__=="__main__":main()
