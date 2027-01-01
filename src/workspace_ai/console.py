"""Loopback control plane with a locked default execution policy."""
from pathlib import Path
import argparse
import getpass
import json
import os
import secrets
import sqlite3
from contextlib import closing
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from .config import Manifest, Slug
from pydantic import TypeAdapter

ROOT=Path(os.environ.get("WORKSPACE_AI_ROOT") or Path(__file__).resolve().parents[2]/"workspace")
STATE=Path(os.environ["LOCALAPPDATA"])/"WorkspaceAI"
PORT=8765


def status(root=ROOT, home=STATE):
    system=root/"_system"
    def registry(name):
        return json.loads((system/(name+"_REGISTRY.yaml")).read_text(encoding="utf-8"))
    projects=registry("PROJECT")["projects"]
    names=[TypeAdapter(Slug).validate_python(x) for x in projects]
    tools=[k for k in registry("TOOL")["tools"]]
    rows=[]
    db=home/"databases/operations.sqlite"
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as con:
            con.row_factory=sqlite3.Row
            rows=[dict(row) for row in con.execute(
                "select project,run,status,count(*) as operations,max(created) as latest "
                "from operations group by project,run,status order by latest desc limit 100")]
    return {"projects":names,"installed":tools,"activity":rows,"execution":"locked",
            "ledger":"available" if db.is_file() else "missing",
            "dependencies":{name:(home/path).is_file() for name,path in {
                "encoder":"models/embed/model_quantized.onnx",
                "reranker":"models/rank/model_quantized.onnx",
                "memory_worker":"environments/memory/Scripts/python.exe",
                "desktop":"environments/desktop/Scripts/windows-mcp.exe",
                "browser":"environments/browser/node_modules/@playwright/mcp/cli.js"}.items()}}


def application(secret, controller=None, *, provider_reader=None, operator_reader=None):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)

    @app.middleware("http")
    async def local(request,call_next):
        from starlette.responses import Response
        host=f"127.0.0.1:{PORT}"
        if request.headers.get("host")!=host or request.headers.get("origin",f"http://{host}")!=f"http://{host}":
            return Response(status_code=403)
        response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["Content-Security-Policy"]="default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        return response

    @app.get("/",response_class=HTMLResponse)
    def index():
        return Path(__file__).with_name("workspace.html").read_text(encoding="utf-8")

    @app.get("/advanced",response_class=HTMLResponse)
    def advanced():
        return Path(__file__).with_name("console.html").read_text(encoding="utf-8")

    @app.get("/workspace.css")
    def stylesheet():
        return FileResponse(Path(__file__).with_name("workspace.css"),media_type="text/css")

    @app.get("/workspace.js")
    def javascript():
        return FileResponse(Path(__file__).with_name("workspace.js"),media_type="text/javascript")

    @app.get("/workspace-visuals.js")
    def visuals():
        return FileResponse(Path(__file__).with_name("workspace-visuals.js"),media_type="text/javascript")

    def authorize(request):
        value=request.headers.get("authorization","").encode()
        if not secrets.compare_digest(value,("Bearer "+secret).encode()):
            raise HTTPException(401)

    @app.get("/status")
    def read(request: Request):
        authorize(request)
        result=status()
        app.state.clock.wake()      # The page asks for this once, when the owner signs in.
        if getattr(app.state,"offline_fixture",False):
            result["offline_fixture"]=True
        if app.state.operator.status(None)["unlocked"] or (controller is not None and
                not app.state.operator.enabled and getattr(controller.policy,"catalog",())):
            result["execution"]="supervised · explicit confirmation required"
        return result

    @app.post("/validate")
    async def validate(request: Request):
        authorize(request)
        if int(request.headers.get("content-length","999999"))>65536:
            raise HTTPException(413)
        try:
            m=Manifest.model_validate_json(await request.body())
        except ValueError:
            raise HTTPException(422,"Invalid project settings") from None
        return {"id":m.project.id,"criteria":len(m.objectives.acceptance_criteria),
                "mode":m.execution.autonomy,"live":False}
    from .api import attach
    attach(app,authorize,controller,provider_reader=provider_reader,operator_reader=operator_reader)
    return app


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["status","serve","schema","backup"])
    parser.add_argument("--operator-profile",type=TypeAdapter(Slug).validate_python)
    args=parser.parse_args()
    if args.command=="backup":
        from .resources import backup
        print(backup(STATE))
    elif args.command=="serve":
        import uvicorn
        password=getpass.getpass("Choose a temporary console passphrase (16+ characters, never reuse): ")
        if len(password)<16 or not password.isascii() or not password.isprintable():
            raise SystemExit("Use at least 16 printable ASCII characters")
        controller=None
        if args.operator_profile:
            from .authority import session
            controller=session(args.operator_profile)
        uvicorn.run(application(password,controller),host="127.0.0.1", port=PORT,
                    access_log=False,proxy_headers=False,log_level="warning")
    else:
        print(json.dumps(status() if args.command=="status" else Manifest.model_json_schema(),indent=2))
