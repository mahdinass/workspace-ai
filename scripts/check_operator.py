"""Exercise the operator dashboard in a local browser against isolated fixtures."""
import json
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
sys.path[:0]=[str(HERE.parent/'src'),str(HERE.parent/'tests')]
from workspace_ai import claude_metadata as metadata, console, intelligence, providers
from workspace_ai.control import Controller, Runtime
Runtime.own_tools=False      # The scripted agents send requests, as on a computer without the sandbox.
from test_workspace import FixturePolicy, prepare
from test_claude_metadata import HAIKU, OPUS, SONNET, frames, limits


def main():
    catalog=sys.argv[1:]==["--catalog"]
    claude=catalog or sys.argv[1:]==["--claude"]
    auto=sys.argv[1:]==["--auto"]
    staged=auto or sys.argv[1:] in (["--apply"],["--reject"],["--goal-edit"],["--simple"])
    approve=auto or sys.argv[1:] in (["--apply"],["--goal-edit"],["--simple"])
    provider="claude" if claude else "agy"
    planner,worker,integration=(OPUS,HAIKU,SONNET) if claude else (
        "gemini-neon-fixture","gemini-flash-fixture","gemini-fixture-medium")
    console.PORT=18765
    with tempfile.TemporaryDirectory(prefix='operator-browser-fixture-') as directory:
        root=Path(directory)
        ctl=Controller(prepare(root,setattr).store)
        source=root/"Projects/fixture-demo/calc.py"
        if staged:
            from test_project_plan import registry
            from workspace_ai import package_fetch, scan
            scan.known=lambda packages:{}
            _,packages=registry()
            package_fetch.download=packages.__getitem__
            source.with_name("requirements.txt").write_text("demo==1.0")
            source.write_text("def add(a,b): return a-b\n")
            for index in range(12):
                source.with_name(f"sample{index}.txt").write_text("fixture "*1500)
        refresh_after=[0.0]
        Runtime.QUOTA_POLL_SECONDS=.25
        def status(name, *, binding=False):
            if catalog and name=="agy":
                pool=[family+"-"+level for family in ("gemini-helium","gemini-4-neon","gemini-4-carbon","gemini-4-hydrogen")
                      for level in ("low","medium","high","xhigh")]
                return dict(account="fixture",signed_in=True,version="fixture",quota=(60,time.time()+3600),
                            models=list(filter(providers.gemini_pro,pool)))
            if name!=provider:
                raise PermissionError('Synthetic signed-out provider')
            assert binding
            quota=0 if time.monotonic()<refresh_after[0] else 60
            if claude:
                return dict(account='offline-account',version='fixture',signed_in=True,subscription="Fixture",
                            **metadata.decode(frames(limits(quota)).replace(HAIKU.encode(),b"claude-haiku-5-5")
                                              if catalog else frames(limits(quota))))
            return dict(account='offline-account',version='fixture',signed_in=True,included_usage_only=True,
                        models=[integration,'gemini-fixture-xhigh',worker,planner],
                        efforts={'gemini-flash-fixture':['low'],'gemini-neon-fixture':['high']},
                        quota=(quota,time.time()+3600))
        from workspace_ai import observations
        async def fixture_read(kind,page,gate):
            gate()
            assert (kind,page) in (("desktop",None),("browser","https://docs.example.org/guide"))
            return "Fixture status"
        observations.read=fixture_read
        def transport(self,args,data,event):
            assert self.authorize(self.req,self.session) and not self.cancel.is_set()
            if self.req.task=='planning':
                assert self.req.model==planner and args[args.index('--effort')+1]=='high'
            elif staged and self.req.task=='collect' and json.loads(data)["identity"]["attempt"]>=3:
                assert self.req.model==planner and args[args.index('--effort')+1]=='high'
            elif self.req.task in ('coordinator','collect'):
                assert self.req.model==worker and args[args.index('--effort')+1]=='low'
            elif self.req.task=='reconcile':
                assert self.req.model==integration and '--effort' not in args
            def with_usage(raw):
                item=json.loads(raw)
                if self.req.task=="decision":
                    assert auto
                    asked=json.loads(data)
                    time.sleep(1.2)
                    item["result"]["response"]=json.dumps(dict(decision="approve",reason="The test suite needs this public package.") if "python" in asked["proposal"]
                        else dict(decision="revise",reason="The function has no description.",note="Add a short docstring") if not asked["host_facts"]["earlier_requests_for_revision"]
                        else dict(decision="approve",reason="It fixes the addition and adds a test that passes."))
                if sys.argv[1:]==["--goal"] and self.req.task=="planning":
                    tasks=json.loads(item["result"]["response"])
                    item["result"]["response"]=json.dumps(dict(tasks=tasks,reads=["desktop","page-1"]))
                if sys.argv[1:]==["--goal"] and self.req.task=="collect":
                    assert len(json.loads(data)["untrusted_observations"])==2
                if sys.argv[1:] in (["--goal"],["--goal-edit"],["--simple"],["--auto"]) and self.req.task=="verification":
                    prompt=json.loads(data)
                    assert prompt["user_goal"]=="Compare the observations"
                    answers=json.loads(item["result"]["response"])["assessments"]
                    item["result"]["response"]=json.dumps(dict(assessments=dict(zip(
                        prompt["objectives"]["acceptance_criteria"],answers.values()))))
                if staged and self.req.task=="collect":
                    prompt=json.loads(data)
                    facts=prompt.get("untrusted_tool_response")
                    if facts and facts.get("changes_requested"):
                        assert facts["changes_requested"]=="Add a short docstring" if auto else prompt["user_updates"][-1].endswith("Add a short docstring")
                        item["result"]["response"]=json.dumps(dict(tool=dict(kind="implementation",name="stage",args=dict(command="test",
                            files={"calc.py":'def add(a,b):\n    """Add two numbers."""\n    return a+b\n'}))))
                    elif not facts or not facts["checks"]["passed"]:
                        assert "a-b" in prompt["untrusted_files"]["calc.py"]
                        changes={"calc.py":"def add(a,b): return a+b\n",
                                 "test_calc.py":"from calc import add\nimport leaf\ndef test_add(): assert add(2,3)==5 and leaf.value==42\n"}
                        if not facts:
                            changes.pop("calc.py")
                            changes["requirements.txt"]="demo==9.0"
                        else:
                            assert "assert add" in prompt["untrusted_files"]["test_calc.py"]
                            assert "a-b" in source.read_text()
                            if facts["checks"]["command"]=="dependencies":
                                assert "Installation failed" in facts["checks"]["diagnosis"]
                                changes={"requirements.txt":"demo==1.0"}
                            else:
                                assert "Test failure" in facts["checks"]["diagnosis"]
                                changes.pop("test_calc.py")
                        item["result"]["response"]=json.dumps(dict(tool=dict(kind="implementation",name="stage",
                            args=dict(files=changes,command="test"))))
                    else:
                        assert prompt["untrusted_tool_response"]["applied"]==approve
                usage=item["result"]["usage"]
                if claude:
                    usage.update(cache_creation_input_tokens=0,cache_read_input_tokens=0)
                    item=dict(type="result",model=self.req.model,result=item["result"]["response"],usage=usage)
                else:
                    usage["total_tokens"]=usage["input_tokens"]+usage["output_tokens"]
                event(json.dumps(item).encode())
            result=FixturePolicy(root).transport(self.req)(args,data,with_usage)
            if self.req.task=='coordinator':
                refresh_after[0]=time.monotonic()+7
            return result
        def prohibited(*args,**kwargs):
            raise AssertionError('Native provider access is prohibited')
        providers.inspect_provider=status
        providers.Transport.__call__=transport
        providers.absolute=prohibited
        key=secrets.token_urlsafe(32)
        def display(name):
            return intelligence.claude_report(status(name,binding=True)) if claude and name=='claude' else intelligence.blank(name)
        app=console.application(key,ctl,operator_reader=status,provider_reader=display)
        app.state.offline_fixture=True
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=console.PORT,log_level='error',access_log=False,timeout_keep_alive=3600))
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',console.PORT));listener.listen()
            thread=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);thread.start()
            try:
                for _ in range(100):
                    if server.started:break
                    time.sleep(.05)
                if not server.started:raise RuntimeError('Fixture server unavailable')
                subprocess.run([r'C:\Program Files\nodejs\node.exe',HERE/'check_operator.cjs',provider,planner,*sys.argv[1:]],
                    cwd=Path(sys.executable).parents[2]/'browser',input=key.encode(),check=True,timeout=150)
                assert not ctl.active and not ctl.store.ledger.pending()
                if sys.argv[1:]==["--goal"]:
                    app.state.operator.lock()
                    subprocess.run([r'C:\Program Files\nodejs\node.exe',HERE/'check_operator.cjs',provider,planner,'--resume-goal'],
                        cwd=Path(sys.executable).parents[2]/'browser',input=key.encode(),check=True,timeout=90)
                    assert not ctl.active and not ctl.store.ledger.pending()
                if sys.argv[1:]==["--simple"]:
                    # The state a killed process leaves: a running goal without a controller.
                    app.state.operator.lock()
                    with ctl.store.ledger.transaction() as db:
                        db.execute("UPDATE runs SET status='running'")
                    subprocess.run([r'C:\Program Files\nodejs\node.exe',HERE/'check_operator.cjs',provider,planner,'--continue-goal'],
                        cwd=Path(sys.executable).parents[2]/'browser',input=key.encode(),check=True,timeout=90)
                    assert not ctl.active and not ctl.store.ledger.pending()
                if auto:
                    # The walkthrough took the saved batch back at the end.
                    assert "a-b" in source.read_text() and not source.with_name("test_calc.py").exists()
                elif staged:
                    assert ("a+b" in source.read_text())==approve
                    assert source.with_name("test_calc.py").exists()==approve
            finally:
                app.state.operator.lock();server.should_exit=True;thread.join(10)


if __name__=='__main__':main()
