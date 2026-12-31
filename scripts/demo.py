"""Try the dashboard with an invented project and scripted replies. No account, model or network is used."""
import json
import secrets
import sys
import tempfile
import time
from pathlib import Path

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent/"src"),str(HERE.parent/"tests")]
from start import serve
from workspace_ai import apps, console, intelligence, providers, skills, vault
from workspace_ai.control import Controller, Runtime
from test_workspace import FixturePolicy, prepare

MODELS=["gemini-neon-fixture","gemini-flash-fixture","gemini-fixture-medium"]


def account(name,*,binding=False):
    if name!="agy":
        raise PermissionError("Not part of the demo")
    return dict(account="demo",version="Demo",signed_in=True,included_usage_only=True,models=MODELS,
                efforts={"gemini-flash-fixture":["low"],"gemini-neon-fixture":["high"]},quota=(60,time.time()+3600))


def native(*args,**kwargs):
    raise PermissionError("The demo never starts a provider tool")


def scripted(root):
    def transport(self,args,data,event):
        if not self.authorize(self.req,self.session) or self.cancel.is_set():
            raise PermissionError("Access ended")
        self.cancel.wait(3)
        def emit(raw):
            item=json.loads(raw)
            if self.req.task=="verification":
                # The scripted review answers the criteria that this goal really has.
                prompt=json.loads(data)
                answers=list(json.loads(item["result"]["response"])["assessments"].values())
                names=prompt["objectives"]["acceptance_criteria"]
                item["result"]["response"]=json.dumps(dict(assessments={
                    name:answers[index%len(answers)] for index,name in enumerate(names)}))
            usage=item["result"]["usage"]
            usage["total_tokens"]=usage["input_tokens"]+usage["output_tokens"]
            event(json.dumps(item).encode())
        return FixturePolicy(root).transport(self.req)(args,data,emit)
    return transport


def main():
    with tempfile.TemporaryDirectory(prefix="workspace-ai-demo-",ignore_cleanup_errors=True) as folder:
        root=Path(folder)
        controller=Controller(prepare(root,setattr).store)
        providers.inspect_provider=account
        providers.absolute=native
        providers.Transport.__call__=scripted(root)
        # The visitor's own skills, apps and keys stay out of the demo. The scripted agents ask for changes in text.
        Runtime.own_tools=False
        skills.PLACES,apps.LINES,vault.HOME=(),{name:native for name in apps.SERVICES},root/"keys"
        key=secrets.token_urlsafe(18)
        app=console.application(key,controller,operator_reader=account,provider_reader=intelligence.blank)
        app.state.offline_fixture=True
        app.state.database_status=lambda:"Demo data"
        serve(app,key,console.PORT)


if __name__=="__main__":
    main()
