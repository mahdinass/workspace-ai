"""Open the dashboard on this computer. Agents stay off until you approve a project in it."""
import os
import secrets
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
os.environ.update(LANGCHAIN_TRACING_V2="false",LANGSMITH_TRACING="false")
import uvicorn
from workspace_ai import console


def serve(app,key,port):
    print(f"\nPassphrase for this session: {key}\nOpen http://127.0.0.1:{port}/ and paste it. Press Ctrl+C here to stop.\n",flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5,webbrowser.open,(f"http://127.0.0.1:{port}/",)).start()
    try:
        uvicorn.run(app,host="127.0.0.1",port=port,access_log=False,proxy_headers=False,log_level="warning",timeout_keep_alive=3600)
    finally:
        app.state.operator.lock()


if __name__=="__main__":
    if not (console.ROOT/"_system/PROJECT_REGISTRY.yaml").is_file():
        raise SystemExit("Run scripts/setup.py first")
    key=secrets.token_urlsafe(18)
    serve(console.application(key),key,console.PORT)
