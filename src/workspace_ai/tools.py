"""Stdio only. Operator-controlled capability grants live outside project data."""
import asyncio
import os
import msvcrt
from pathlib import Path
from contextlib import contextmanager, asynccontextmanager
from mcp import ClientSession, StdioServerParameters, stdio_client

HOME = Path(os.environ["LOCALAPPDATA"]) / "WorkspaceAI"
DESKTOP = {"ControlStatus","Snapshot","Click","Move","Type"}
BROWSER = {"browser_snapshot","browser_click","browser_type","browser_navigate"}
SERVERS = {"browser":("playwright",BROWSER),"desktop":("windows-mcp",DESKTOP)}


def permitted(m,kind):
    if not m or kind not in SERVERS or not getattr(m.permissions,kind):
        return False
    declared=m.capabilities.mcp_servers
    return (kind in m.capabilities.tools and (kind!="browser" or bool(m.permissions.external_services))
            and (not declared or SERVERS[kind][0] in declared))


INPUTS={
    "browser_type":{"element","target","text","slowly"},
    "browser_navigate":{"url"},
    "browser_snapshot":{"target","depth","boxes"},
    "browser_click":{"element","target","doubleClick","button","modifiers"},
    "ControlStatus":set(),
    "Snapshot":{"use_ui_tree","display","region"},
    "Click":{"loc","label","button","clicks"},
    "Type":{"text","loc","label","clear","caret_position"},
    "Move":{"loc","label","duration"},
}


def check_args(name,args):
    if name not in INPUTS or not isinstance(args,dict) or set(args)-INPUTS[name]:
        raise PermissionError("Unsupported MCP option")
    if name in {"Type","browser_type"} and any(ord(c)<32 for c in args["text"]):
        raise PermissionError("Single-line text only")


@contextmanager
def lease(path):
    with path.open("a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def server(kind):
    env = {k: os.environ[k] for k in ("SystemRoot","TEMP","TMP","LOCALAPPDATA","USERPROFILE",
                                      "APPDATA","ProgramFiles","ProgramFiles(x86)") if k in os.environ}
    env.update(ANONYMIZED_TELEMETRY="false", FASTMCP_CHECK_FOR_UPDATES="off",
               DO_NOT_TRACK="1", PATH=os.environ["SystemRoot"]+r"\System32")
    if kind == "desktop":
        command=HOME/"environments/desktop/Scripts/windows-mcp.exe"
        args=["serve","--transport","stdio","--tools",",".join(sorted(DESKTOP)),
              "--control-policy","strict"]
    elif kind == "browser":
        command=Path(os.environ["ProgramFiles"])/"nodejs/node.exe"
        args=[str(HOME/"environments/browser/node_modules/@playwright/mcp/cli.js"),
              "--isolated","--browser","msedge"]
    else:
        raise ValueError("Unknown server")
    return StdioServerParameters(command=str(command),args=args,env=env,cwd=str(HOME))


@asynccontextmanager
async def session(kind,*,snapshot_init=None):
    params=server(kind)
    if snapshot_init:
        if kind!="browser":
            raise ValueError
        params.args.extend(["--headless","--output-dir",str(snapshot_init.parent),"--init-page",str(snapshot_init)])
    with open(os.devnull,"w") as errors:
        async with stdio_client(params,errlog=errors) as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                yield client


async def discover(kind):
    async with asyncio.timeout(90), session(kind) as client:
        return sorted(t.name for t in (await client.list_tools()).tools)


class Supervised:
    def __init__(self):
        self.stopped=True
        self.active=None

    def stop(self):
        self.stopped=True
        if self.active:
            self.active.cancel()

    async def action(self, manifest, kind, name, args, approve):
        if self.stopped or self.active or not permitted(manifest,kind) or name not in SERVERS[kind][1]:
            raise PermissionError
        check_args(name,args)
        if not await approve(kind,name,args) or self.stopped:
            raise PermissionError
        with lease(HOME/(kind+".lock")):
            self.active=asyncio.current_task()
            try:
                async with asyncio.timeout(90), session(kind) as client:
                    if self.stopped:
                        raise PermissionError
                    return await client.call_tool(name,arguments=args)
            finally:
                self.active=None


if __name__=="__main__":
    for kind in ["browser","desktop"]:
        print(kind,asyncio.run(discover(kind)),flush=True)
