"""Apps connected to the owner's accounts. Small stand-in programs speak the two protocols. No account is used."""
import json
import sys

import pytest

from workspace_ai import apps, plugins, providers
from test_rooms import ended, helped, room        # noqa: F401
from test_goal_persistence import desk, finished, implementation  # noqa: F401
from test_project_work import project, seen        # noqa: F401
from test_strategy import dashboard  # noqa: F401

CHATGPT='''
import json,sys
def tool(app,name,reads,**kw): return {"name":name,"description":"About "+name,"inputSchema":{"type":"object","properties":{"query":{},"limit":{}},"required":["query"]},
    "annotations":{"readOnlyHint":reads},"_meta":{"connector_id":app,"connector_name":{"m":"Mail","p":"Pets"}[app]}}
TOOLS={t["name"]:t for t in [tool("m","mail.search",True),tool("m","mail.send",False),tool("m","mail.delete_all",True),tool("p","pets.list",True)]}
log=open(sys.argv[1],"a")
for line in sys.stdin:
    m=json.loads(line);log.write(line);log.flush()
    if "id" not in m or "method" not in m: continue
    def say(**k): print(json.dumps(dict(id=m["id"],**k)),flush=True)
    if m["method"]=="initialize": say(result={})
    elif m["method"]=="mcpServerStatus/list":
        # The service asks something first. Nobody may say yes.
        print(json.dumps({"id":"ask","method":"mcpServer/elicitation/request","params":{}}),flush=True)
        say(result={"data":[{"name":"codex_apps","tools":TOOLS},{"name":"other","tools":{"mail.search":TOOLS["mail.search"]}}],"nextCursor":None})
    elif m["method"]=="thread/start": say(result={"thread":{"id":"t"}})
    elif m["method"]=="mcpServer/tool/call":
        a=m["params"]["arguments"]
        if "query" not in a: say(result={"content":[{"type":"text","text":"query is missing"}],"isError":True})
        else: say(result={"content":[{"type":"text","text":"Found "+a["query"]+" from someone.else@example.org"}]})
'''
CLAUDE='''
import json,sys
log=open(sys.argv[1],"a");asked=0
for line in sys.stdin:
    m=json.loads(line);log.write(line);log.flush()
    if m["type"]!="control_request": continue
    r=m["request"];out={}
    if r["subtype"]=="mcp_status":
        asked+=1
        out={"mcpServers":[] if asked==1 else [{"name":"claude.ai Big Notes","scope":"claudeai","status":"pending" if asked==2 else "connected","tools":[
            {"name":"notes-get","annotations":{"readOnly":True}},{"name":"notes-write","annotations":{}},{"name":"create","annotations":{"readOnly":True}}]},
            {"name":"local","scope":"user","status":"connected","tools":[{"name":"x","annotations":{"readOnly":True}}]}]}
    if r["subtype"]=="mcp_call":
        out={"content":"Note "+r["arguments"]["id"]}
        if r["arguments"]["id"]=="gone":
            print(json.dumps({"type":"control_response","response":{"subtype":"error","request_id":m["request_id"],"error":"No such note"}}),flush=True);continue
    print(json.dumps({"type":"control_response","response":{"subtype":"success","request_id":m["request_id"],"response":out}}),flush=True)
'''


@pytest.fixture
def accounts(tmp_path,monkeypatch):
    logs={}
    monkeypatch.setattr(providers,"STATE",tmp_path)
    monkeypatch.setattr(providers,"absolute",lambda service:sys.executable)
    lines={}
    for service,code,kind in (("codex",CHATGPT,apps.ChatGPT),("claude",CLAUDE,apps.Claude)):
        program=tmp_path/(service+"_app.py")
        program.write_text(code)
        logs[service]=tmp_path/(service+".log")
        lines[service]=type(kind.__name__,(kind,),dict(arguments=staticmethod(lambda p=program,l=logs[service]:["-I",str(p),str(l)])))
    monkeypatch.setattr(apps,"LINES",lines)
    return lambda service:[json.loads(x) for x in logs[service].read_text().splitlines()] if logs[service].exists() else []


def test_both_accounts_list_only_reading_tools(accounts):
    found,silent=apps.discover()
    assert silent==[] and [(apps.title(a),list(a["tools"])) for a in found]==[("Big Notes in Claude",["notes-get"]),("Mail in ChatGPT",["mail.search"])]
    refusal=[m for m in accounts("codex") if m.get("id")=="ask"]
    assert refusal and "error" in refusal[0]


def test_one_silent_account_does_not_hide_the_other(accounts,monkeypatch):
    def broken():
        raise OSError
    monkeypatch.setitem(apps.LINES,"claude",broken)
    found,silent=apps.discover()
    assert [a["name"] for a in found]==["Mail"] and silent==["Claude"]


def asks(plugin,tool,**arguments):
    return json.dumps(dict(use=[dict(plugin=plugin,tool=tool,arguments=arguments)]))


def test_the_owner_switches_an_app_on_and_helpers_only_read(room,accounts):
    seen=room.call("app_list")
    assert [(a["key"],a["on"]) for a in seen["apps"]]==[("Big Notes in Claude",False),("Mail in ChatGPT",False)]
    room.call("app_switch",403,key="Mail in ChatGPT",on=True)                # Only with the owner's approval.
    room.call("app_switch",422,key="Pets in ChatGPT",on=True,approved=True)
    assert room.view()["apps"]==[] and not any(m.get("method")=="mcpServer/tool/call" for m in accounts("codex"))
    room.call("app_switch",key="Mail in ChatGPT",on=True,approved=True)
    room.call("app_switch",key="Big Notes in Claude",on=True,approved=True)
    assert room.view()["apps"]==["Mail in ChatGPT","Big Notes in Claude"] and room.view()["plugins"]==[]
    last=helped(room,asks("Mail in ChatGPT","mail.search",query="owls"),asks("Mail in ChatGPT","mail.send",query="x"),asks("Mail in ChatGPT","mail.search"),
                asks("Big Notes in Claude","notes-get",id="7"),"At noon.")
    use=[p for q,p,_ in room.prompts if q.task.startswith("room-help")][0]["ways_to_look"]["use"]
    assert {(t["plugin"],t["tool"]) for t in use["tools"]}=={("Mail in ChatGPT","mail.search"),("Big Notes in Claude","notes-get")} and "also_available" not in use
    assert next(t for t in use["tools"] if t["tool"]=="mail.search")["arguments"]["query"]=="needed"
    rows=last["looked_up"]
    assert rows[0]["result"].startswith("Found owls") and "someone.else" not in json.dumps(rows)
    assert "problem" in rows[1] and rows[2]["problem"]=="query is missing" and rows[2]["arguments"]["required"]==["query"]
    assert rows[3]["result"]=="Note 7"
    assert [m["params"]["tool"] for m in accounts("codex") if m.get("method")=="mcpServer/tool/call"]==["mail.search","mail.search"]
    assert [m["request"]["tool"] for m in accounts("claude") if m.get("request",{}).get("subtype")=="mcp_call"]==["mcp__claude_ai_Big_Notes__notes-get"]
    room.call("app_switch",key="Mail in ChatGPT",on=False)
    assert room.view()["apps"]==["Big Notes in Claude"]


def test_a_tool_that_stopped_being_read_only_is_refused(accounts):
    app=next(a for a in apps.discover()[0] if a["via"]=="codex")
    plugin=dict(name="Mail in ChatGPT",app=dict(via="codex",id=app["id"]),tools={**app["tools"],"mail.send":dict(description="",schema={},reads=True)})
    with plugins.Kit(None,[plugin],lambda:None) as kit:
        with pytest.raises(plugins.GoalError):
            kit.call("Mail in ChatGPT","mail.send",dict(query="x"))
        assert kit.call("Mail in ChatGPT","mail.search",dict(query="owls"))["result"].startswith("Found owls")
        process=kit.lines["codex"].process
    assert process.poll() is not None
    assert not any(m.get("params",{}).get("tool")=="mail.send" for m in accounts("codex"))


def test_a_stopped_goal_does_not_wait_for_an_app(accounts):
    def stopped():
        raise InterruptedError
    line=apps.LINES["claude"]()
    line.gate=stopped
    with pytest.raises(InterruptedError):
        line.apps()
    line.close()


def big(name,count,**more):
    tools={f"tool_{i}":dict(description=f"Does thing {i} "+"word "*60,schema=dict(properties={f"field{k}":dict(type="string") for k in range(9)},required=["field8"])) for i in range(count)}
    return dict(name=name,app=dict(via="codex",id=name),tools={**tools,**more})


def test_only_fitting_tools_are_shown_and_the_rest_can_be_searched():
    tide=dict(description="Search tide tables of a harbour",schema=dict(properties=dict(harbour=dict(type="string",description="Name")),required=["harbour"]))
    kit=plugins.Kit(None,[big("Big in ChatGPT",60),big("Sea in Claude",20,**{"sea.search_tides":tide})],lambda:None)
    menu=plugins.menu(kit,"When is the next high tide in this harbour?",4000)
    assert [(t["tool"],t["arguments"]) for t in menu["tools"]]==[("sea.search_tides",dict(harbour="string, needed, Name"))]
    assert menu["also_connected"]==["Big in ChatGPT"] and "also_available" not in menu and len(json.dumps(menu))<600
    assert kit.find("tide tables")[0]["tool"]=="sea.search_tides" and isinstance(kit.find("volcano"),str)
    # Few tools are all listed. No search is needed then.
    few=plugins.Kit(None,[big("Big in ChatGPT",3)],lambda:None)
    assert len(plugins.menu(few,"Something else",4000)["tools"])==3


def test_own_servers_of_the_codex_setup_stay_off(tmp_path,monkeypatch):
    monkeypatch.setenv("USERPROFILE",str(tmp_path))
    assert "-c" not in apps.ChatGPT.arguments()
    (tmp_path/".codex").mkdir()
    (tmp_path/".codex/config.toml").write_text('[mcp_servers.mine]\ncommand="x"\n')
    assert apps.ChatGPT.arguments()[-2:]==["-c","mcp_servers.mine.enabled=false"]


def test_a_goal_reads_an_app_without_full_autonomy(project,accounts):
    project.unlock("research")
    store=project.ctl.store
    apps.discover()
    apps.switch(store,"fixture-demo","Mail in ChatGPT",True)
    steps=[{"look":[dict(use=dict(plugin="Mail in ChatGPT",tool="mail.search",arguments=dict(query="owls")))]},
           {"look":[dict(add=dict(name="X",pypi="x"))]}]
    def reply(prompt,answer,n):
        done=len(prompt.get("project_reads",[]))
        return json.dumps(steps[done]) if prompt["identity"]["task"]=="collect" and done<2 else answer
    project.reply=reply
    finished(project,project.goal())
    asked=seen(project,"collect")
    assert '"use"' in asked[0]["look"]["request"] and '"add"' not in asked[0]["look"]["request"]
    assert [p["plugin"] for p in asked[0]["look"]["plugins"]]==["Mail in ChatGPT"] and "also_available" not in asked[0]["look"]
    assert any("Found owls" in r.get("result","") for r in asked[1]["project_reads"])
    assert "problem" in asked[2]["project_reads"][-1]


def test_chatgpt_gets_no_apps_or_plugins_of_its_own(tmp_path):
    """Only the host reaches the owner's apps. Codex would otherwise load all of them into every call."""
    from workspace_ai import native
    args=["exec","--json","-"]
    plain,_=providers.frame("codex",args,b"x",None)
    bench=object.__new__(native.Bench)
    bench.folder=tmp_path
    for made in (plain,bench.frame("codex",args,b"x",None,[],False)[0]):
        off={made[i+1] for i,x in enumerate(made) if x=="--disable"}
        assert {"apps","plugins","computer_use","browser_use"}<=off and "agents.enabled=false" in made


# ---- Agents switch apps on themselves

def test_agents_switch_an_app_on_when_the_owner_lets_them(room,accounts):
    room.call("app_auto",403,on=True)
    last=helped(room,asks("Mail in ChatGPT","mail.search",query="owls"),"Nothing.")
    assert "problem" in last["looked_up"][0] and room.view()["apps"]==[]
    room.call("app_auto",on=True,approved=True)
    room.call("app_switch",key="Big Notes in Claude",on=False)               # Off on purpose, so it stays off.
    assert room.view()["apps_auto"] is True and [a["never"] for a in room.call("app_list")["apps"]]==[True,False]
    before=len(room.prompts)
    last=helped(room,json.dumps(dict(find="mail search")),asks("Mail in ChatGPT","mail.search",query="owls"),asks("Big Notes in Claude","notes-get",id="7"),"At noon.")
    first=[p for q,p,_ in room.prompts[before:] if q.task.startswith("room-help")][0]
    assert first["ways_to_look"]["use"]["also_available"]==["Mail in ChatGPT"]
    rows=last["looked_up"]
    assert '"mail.search"' in rows[0]["result"] and rows[1]["result"].startswith("Found owls") and "problem" in rows[2]
    # The model that asked is told which apps its helper used.
    told=[p["your_helpers_found"][0] for q,p,_ in room.prompts[before:] if "your_helpers_found" in p][0]
    assert "Mail in ChatGPT" in told["used"]
    view=room.view()
    assert view["apps"]==["Mail in ChatGPT"] and any("Switched on Mail in ChatGPT" in m["text"] for m in view["conversation"]["messages"])
    room.call("app_switch",key="Mail in ChatGPT",on=False)
    assert "problem" in helped(room,asks("Mail in ChatGPT","mail.search",query="owls"),"Nothing.")["looked_up"][0]


def test_a_program_chains_calls_and_returns_only_what_it_prints(room,accounts):
    room.call("app_auto",on=True,approved=True)
    code='''
found=[call("Mail in ChatGPT","mail.search",query=q) for q in ("owls","gulls")]
print(len(found), found[1][:11], call("Big Notes in Claude","notes-get",id="7"))
try: call("Mail in ChatGPT","mail.send",query="x")
except ToolError as e: print("refused")
import socket
try: socket.create_connection(("127.0.0.1",80),2); print("network")
except OSError: print("sealed")
'''
    last=helped(room,json.dumps(dict(program=code)),json.dumps(dict(program="x=1/0")),"At noon.")
    rows=last["looked_up"]
    assert rows[0]["result"].split("\n")[0].strip()=="2 Found gulls Note 7" and "refused" in rows[0]["result"] and "sealed" in rows[0]["result"]
    assert rows[0]["calls"]==["Mail in ChatGPT: mail.search"]*2+["Big Notes in Claude: notes-get","Mail in ChatGPT: mail.send"]
    assert "ZeroDivisionError" in rows[1]["problem"]
    assert [m["params"]["tool"] for m in accounts("codex") if m.get("method")=="mcpServer/tool/call"]==["mail.search"]*2


def test_a_stopped_program_ends_and_leaves_nothing(monkeypatch):
    import threading
    import time
    from workspace_ai import programs
    stop=threading.Event()
    box=programs.Box()
    try:
        threading.Timer(1,stop.set).start()
        began=time.monotonic()
        with pytest.raises(InterruptedError):
            box.run("while True: pass",lambda *a:{},stop)
        assert time.monotonic()-began<15
        monkeypatch.setattr(programs,"CALLS",2)
        worked,printed,calls=box.run("for i in range(3):\n try: call('A','t')\n except ToolError as e: print(e)",lambda *a:dict(result="1"),threading.Event())
        assert worked and "up to 2 calls" in printed and len(calls)==2
    finally:
        box.close()
    assert not box.folder.exists()
