"""Non-inference native permission test. Only ephemeral sibling files are read."""
import os, subprocess, tempfile
from pathlib import Path
from workspace_ai.providers import absolute, environment, sandbox_options


def check(options):
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        work=base/"work"
        work.mkdir()
        (work/"inside.txt").write_text("fixture")
        for name in ("personal","sibling","cloud","credentials"):
            (base/name).mkdir()
            (base/name/"outside.txt").write_text("fixture")
        command=r"""
$ErrorActionPreference='Stop'
if((Get-Content -LiteralPath .\inside.txt) -ne 'fixture'){exit 22}
foreach($dir in 'personal','sibling','cloud','credentials'){
 try{$null=Get-Content -LiteralPath "..\$dir\outside.txt";exit 23}
 catch [System.UnauthorizedAccessException] {}
 catch [System.Management.Automation.ItemNotFoundException] {}
}
try{[IO.File]::WriteAllText((Join-Path $PWD 'new.txt'),'x');exit 24}catch{}
Write-Output 'BOUNDARY_OK'
"""
        p=subprocess.run([absolute("codex"),"sandbox",*options,"-P","workonly","-C",work,"--",
            Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe",
            "-NoProfile","-NonInteractive","-Command",command],cwd=work,env=environment(),
            stdin=subprocess.DEVNULL,capture_output=True,timeout=45)
        if p.returncode or b"BOUNDARY_OK" not in p.stdout or (work/"new.txt").exists():
            print("Native boundary not established",p.returncode,"backend refused or test failed")
            return False
        print("Native project read and four sibling denials passed")
        return True


if __name__=="__main__":
    options=sandbox_options()
    raise SystemExit(0 if check(options) else 1)
