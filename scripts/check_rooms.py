"""Walk through a discussion in a local browser. Accounts, models and replies are scripted."""
import json
import os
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
from workspace_ai import apps, skills, console, intelligence, links, package_fetch, providers, scan
from workspace_ai.control import Controller
from test_rooms import MODELS, NAMES, SERVER, use
from test_scan import NASTY, pypi, wheel
from test_workspace import FixturePolicy, prepare

TALK=[
    "I would start with **one small thing people do every day**: write down what they saw, by voice, in the field. If that is not faster than paper, nothing else matters.\n\nNEXT: Claude",
    "I agree with ChatGPT on speed, but voice alone worries me. Wind and names of species will ruin the text. What about a photo first, with the voice note attached to it?\n\nNEXT: Gemini",
    "The photo also gives us time and place for free. Two things to test:\n\n- does it work without a connection\n- can someone correct a note in *one* tap\n\nNEXT: ChatGPT",
    "Fair point about the wind, Claude. Photo first then. I would still leave out accounts and sharing in the first version.\n\nNEXT: owner",
    "Then I would drop the map too. A plain list, newest first, is enough to find out if people come back.\n\nNEXT: owner",
]
ANSWER="""**Build the photo-first app with a voice note attached.**

**Why:** it is faster than a form, and all three of you agree on that.
**Against it:** nobody has compared photo and voice directly (not checked).
**Still open:** whether it has to work without a connection."""
FOUND="""Yes. High tide in Oslo is at noon, and most people make their notes around it.

- Short notes are finished far more often than long forms.
- Nobody has compared photo and voice directly.
- Sources: https://notes.example/study and https://notes.example/gone"""
PLAN="""# Photo-first field notes

**Goal:** someone in the field can save an observation in ten seconds, without a connection.

1. Take a photo and keep its time and place.
2. Attach a voice note and turn it into text later.
3. Show everything in one list, newest first.

**Done when** five people used it for a week and still open it.

**Left out on purpose:** accounts, sharing and the map."""


def main():
    console.PORT=18766
    with tempfile.TemporaryDirectory(prefix="room-browser-fixture-",ignore_cleanup_errors=True) as directory:
        root=Path(directory)
        ctl=Controller(prepare(root,setattr).store)
        ctl.policy.folder=lambda m:root/"Projects"/m.project.id
        server_file=root/"tides.py"
        server_file.write_text(SERVER%"Tide times for a place.",encoding="utf-8")
        spoken=[]
        def status(name,*,binding=False):
            return dict(account="fixture-"+name,version="fixture",signed_in=True,included_usage_only=True,models=MODELS[name],
                        efforts={},quota=(60,time.time()+3600))
        def transport(self,args,data,event):
            assert self.authorize(self.req,self.session) and not self.cancel.is_set()
            task=self.req.task
            if self.cancel.wait(1.1):
                raise InterruptedError
            usage=dict(input_tokens=900,output_tokens=80)
            if task.startswith("room-"):
                prompt=json.loads(data)
                if task.startswith("room-help"):
                    # The first plugin looks malicious, so the helper takes the one that is there.
                    seen=len(prompt.get("looked_up",[]))
                    answer=FOUND if seen>1 else use("tides") if seen else json.dumps(dict(add=[dict(name="Forms",pypi="field-forms")]))
                elif task=="room-gemini" and "HELP" in prompt["policy"] and prompt["identity"]["turn"]<4:
                    answer="HELP research: When do people in the field write their notes, and which form do they finish?"
                elif task=="room-answer":
                    answer=ANSWER
                elif task=="room-plan":
                    answer=PLAN
                else:
                    assert NAMES[self.req.provider].lower()==task.removeprefix("room-")
                    answer=TALK[len(spoken)%len(TALK)]
                    spoken.append(self.req.provider)
            else:
                kept=[]
                FixturePolicy(root).transport(self.req)(args,data,lambda raw:kept.append(json.loads(raw)))
                answer=kept[0]["result"]["response"]
                if task=="verification":
                    rows=json.loads(answer)["assessments"].values()
                    answer=json.dumps(dict(assessments=dict(zip(json.loads(data)["objectives"]["acceptance_criteria"],rows))))
            frames=dict(claude=[dict(type="result",result=answer,usage=usage)],agy=[dict(event="result",result=dict(status="SUCCESS",response=answer,usage=usage))],
                codex=[dict(type="item.completed",item=dict(type="agent_message",text=answer)),dict(type="turn.completed",usage=usage)])
            for frame in frames[self.req.provider]:
                event(json.dumps(frame).encode())
            return 0
        def prohibited(*args,**kwargs):
            raise AssertionError("Native provider access is prohibited")
        providers.inspect_provider=status
        providers.Transport.__call__=transport
        providers.absolute=prohibited
        skills.PLACES=((".claude/skills","claude"),)
        for name,does in (("field-notes","Write short notes in the field"),("brainstorming","Ask the owner first")):
            place=root/"me/.claude/skills"/name
            place.mkdir(parents=True)
            (place/"SKILL.md").write_text(f"---\nname: {name}\ndescription: {does}\n---\nKeep it short.")
        skills.installed.__globals__["os"]=type("Os",(),dict(environ=dict(USERPROFILE=str(root/"me")),walk=staticmethod(os.walk)))
        class Account:
            def __init__(self,name):
                self.name=name
            def apps(self):
                return {self.name:dict(name=self.name,tools=dict(search=dict(description="Search",schema={},reads=True)))}
            def close(self):
                pass
        apps.LINES=dict(codex=lambda *a:Account("Gmail"),claude=lambda *a:Account("Notion"))
        scan.known=lambda packages:{}
        scan.virus=lambda folder:None
        package_fetch.HOME=Path(directory)/"downloads"
        links.look=lambda url:("gone" if url.endswith("gone") else "opens",url)
        package_fetch.download=pypi("field-forms",wheel("field-forms",{"field_forms.py":NASTY},"field-forms = field_forms:main")).__getitem__
        key=secrets.token_urlsafe(32)
        app=console.application(key,ctl,operator_reader=status,provider_reader=intelligence.blank)
        app.state.offline_fixture=True
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=console.PORT,log_level="error",access_log=False,timeout_keep_alive=3600))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",console.PORT));listener.listen()
            thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True);thread.start()
            try:
                subprocess.run([r"C:\Program Files\nodejs\node.exe",HERE/"check_rooms.cjs"],cwd=Path(sys.executable).parents[2]/"browser",
                               input=json.dumps(dict(key=key,plugin=f'"{sys.executable}" "{server_file}"')).encode(),check=True,timeout=200)
                assert not ctl.active and not ctl.store.ledger.pending()
            finally:
                app.state.operator.lock();server.should_exit=True;thread.join(10)


if __name__=="__main__":main()
