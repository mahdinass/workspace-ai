"""The run tool of a workbench, started by Claude Code as a small MCP server.

It is the only way Claude runs programs in a goal. Every command starts inside the AppContainer that the
host made for this workbench: it can write the project copy, has no internet and sees nothing else."""
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

SHOWN=12000


def main(folder,sid):
    import win32security as sec
    from mcp.server import MCPServer
    from workspace_ai.governance import free_mib
    from workspace_ai.windows_box import launch,bench_environment,shell
    folder,sid=Path(folder),sec.ConvertStringSidToSid(sid)
    busy=threading.Lock()
    server=MCPServer("bench")

    @server.tool()
    def run(command: str, minutes: int = 5) -> str:
        """Run one Windows command line (cmd.exe) in the project copy, such as: python -m pytest -q
        It has python and the project's packages, no internet, and cannot see anything outside the project copy.
        minutes is the time limit, up to 60. Returns the exit code and the end of the output."""
        with busy:
            (folder/"output").unlink(missing_ok=True)
            try:
                code,text=launch(folder,sid,shell(command),threading.Event(),max(1,min(60,minutes))*60,
                                 memory=max(1024,min(8192,free_mib()-1536)),tail=SHOWN*2,env=bench_environment(folder))
            except TimeoutError:
                return "Stopped: the time or output limit was reached."
        return f"exit code {code}\n{text[-SHOWN:]}"
    server.run("stdio")


if __name__=="__main__":
    main(*sys.argv[1:3])
