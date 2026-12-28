"""Create the local workspace folder and record where the installed CLIs are. Contacts no provider."""
import json
import os
import shutil
from pathlib import Path

ROOT=Path(os.environ.get("WORKSPACE_AI_ROOT") or Path(__file__).resolve().parents[1]/"workspace")
STATE=Path(os.environ["LOCALAPPDATA"])/"WorkspaceAI"
NAMES={"claude":"Claude Code","codex":"Codex CLI","agy":"Antigravity CLI"}


def main():
    system=ROOT/"_system"
    for folder in (ROOT/"Projects",ROOT/"knowledge",ROOT/"Shared_Resources",system,STATE/"databases"):
        folder.mkdir(parents=True,exist_ok=True)
    template=Path(__file__).resolve().parents[1]/"workspace/_system/templates/project"
    if not (system/"templates/project").exists():
        shutil.copytree(template,system/"templates/project")
    projects=system/"PROJECT_REGISTRY.yaml"
    if not projects.exists():
        projects.write_text(json.dumps(dict(schema_version=1,projects={}),indent=2),encoding="utf-8")
    path=system/"TOOL_REGISTRY.yaml"
    registry=json.loads(path.read_bytes()) if path.exists() else dict(schema_version=1,tools={})
    for name,title in NAMES.items():
        # npm installs codex as a .cmd wrapper. The program itself is found next to it.
        found=shutil.which(name+".cmd" if name=="codex" else name+".exe")
        if found:
            registry["tools"][name]=dict(executable=name,path=str(Path(found).resolve()),installation="standalone",verified=True)
        print(f"{title}: {'found' if found else 'not found'}")
    path.write_text(json.dumps(registry,indent=2),encoding="utf-8")
    print("Workspace:",ROOT)


if __name__=="__main__":
    main()
