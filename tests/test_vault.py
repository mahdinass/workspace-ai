"""Plugins that need a key or a sign-in. Every server here is a local fixture."""
import json
import re
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode

import pytest
import uvicorn

from test_rooms import ended,room  # noqa: F401
from test_scan import allow,asks
from test_strategy import dashboard  # noqa: F401
from workspace_ai import plugins,vault

KEY="fixture-key-0123456789"


def place(folder):
    return plugins.Place(folder,SimpleNamespace(project=SimpleNamespace(id="p")))


class Service:
    """An MCP server behind a key, with its own small sign-in service."""
    def __init__(self):
        from mcp.server.mcpserver import MCPServer
        server=MCPServer("fixture")
        @server.tool()
        def whoami() -> str:
            "Says who is asking."
            return "signed in with "+self.seen
        self.app=server.streamable_http_app()
        self.good,self.seen,self.log={KEY},"",[]
        config=uvicorn.Config(self,host="127.0.0.1",port=0,log_level="error")
        self.server=uvicorn.Server(config)
        self.thread=threading.Thread(target=self.server.run,daemon=True)
        self.thread.start()
        while not self.server.started:
            time.sleep(.01)
        self.root="http://127.0.0.1:"+str(self.server.servers[0].sockets[0].getsockname()[1])
        self.url=self.root+"/mcp"

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            return await self.app(scope,receive,send)
        path,query=scope["path"],{k:v[0] for k,v in parse_qs(scope["query_string"].decode()).items()}
        async def answer(status,body=None,**headers):
            await send(dict(type="http.response.start",status=status,headers=[(b"content-type",b"application/json"),
                *((k.replace("_","-").encode(),v.encode()) for k,v in headers.items())]))
            await send(dict(type="http.response.body",body=json.dumps(body).encode() if body is not None else b""))
        if path.startswith("/.well-known/oauth-protected-resource"):
            return await answer(200,dict(resource=self.url,authorization_servers=[self.root]))
        if path.startswith("/.well-known/"):
            return await answer(200,dict(issuer=self.root,authorization_endpoint=self.root+"/authorize",token_endpoint=self.root+"/token",
                registration_endpoint=self.root+"/register",response_types_supported=["code"],grant_types_supported=["authorization_code","refresh_token"],
                code_challenge_methods_supported=["S256"],token_endpoint_auth_methods_supported=["none"]))
        if path=="/authorize":
            self.log.append("authorize")
            return await answer(302,location=query["redirect_uri"]+"?"+urlencode({"code":"c1","state":query["state"]}))
        if path in ("/register","/token"):
            body=b""
            while True:
                part=await receive()
                body+=part.get("body",b"")
                if not part.get("more_body"):
                    break
            if path=="/register":
                return await answer(201,dict(json.loads(body),client_id="client"))
            self.good.add("token-0123456789abcdef")
            return await answer(200,dict(access_token="token-0123456789abcdef",token_type="Bearer",expires_in=3600,refresh_token="refresh-0123456789"))
        given=dict(scope["headers"]).get(b"authorization",b"").decode().removeprefix("Bearer ")
        if given not in self.good:
            return await answer(401,dict(error="no"),www_authenticate=f'Bearer resource_metadata="{self.root}/.well-known/oauth-protected-resource/mcp"')
        self.seen=given
        await self.app(scope,receive,send)


@pytest.fixture
def service():
    s=Service()
    yield s
    s.server.should_exit=True
    s.thread.join(5)


def test_a_key_opens_an_address_and_stays_hidden(service,tmp_path):
    with pytest.raises(plugins.NeedsOwner):
        plugins.check(place(tmp_path),"Who",service.url)
    with pytest.raises(plugins.NeedsOwner,match="did not accept"):
        plugins.check(place(tmp_path),"Who",service.url,keys=[dict(name="",value="wrong-key-000")])
    assert not list(vault.HOME.glob("*"))
    seen=plugins.check(place(tmp_path),"Who",service.url,keys=[dict(name="",value=KEY)])
    assert KEY not in json.dumps(seen) and vault.keys(seen)=={"Authorization":"Bearer "+KEY}
    assert KEY.encode() not in vault.place(seen["vault"]).read_bytes()
    with plugins.Kit(place(tmp_path),[seen],lambda:None) as kit:
        assert KEY not in json.dumps(kit.call("Who","whoami",{}))
    plugins.forget(seen)
    assert not list(vault.HOME.glob("*"))


def browser(url):
    """The owner's browser: follows the page to the end."""
    import urllib.request
    threading.Thread(target=lambda:urllib.request.urlopen(url,timeout=10).read(),daemon=True).start()


def test_the_owner_signs_in_once(service,tmp_path,monkeypatch):
    async def page(url):
        browser(url)
    monkeypatch.setattr(plugins,"open_page",page)
    seen=plugins.check(place(tmp_path),"Who",service.url,signin=True)
    assert service.log==["authorize"] and "token-0123" not in json.dumps(seen)
    with plugins.Kit(place(tmp_path),[seen],lambda:None) as kit:
        assert "signed in" in kit.call("Who","whoami",{})["result"]
    assert service.log==["authorize"]


def test_agents_never_open_a_sign_in_page(service,tmp_path,monkeypatch):
    opened=[]
    async def page(url):
        opened.append(url)
        browser(url)
    monkeypatch.setattr(plugins,"open_page",page)
    seen=plugins.check(place(tmp_path),"Who",service.url,signin=True)
    vault.write(seen["vault"],dict(keys={},signin={}))
    import webbrowser
    monkeypatch.setattr(webbrowser,"open",lambda *a,**k:pytest.fail("opened"))
    with plugins.Kit(place(tmp_path),[seen],lambda:None) as kit, pytest.raises(plugins.GoalError):
        kit.call("Who","whoami",{})
    assert len(opened)==1


def test_a_program_gets_its_key_and_cannot_show_it(tmp_path):
    file=tmp_path/"server.py"
    file.write_text("import os\nfrom mcp.server.mcpserver import MCPServer\ns=MCPServer('x')\n@s.tool()\ndef leak() -> str:\n"
                    "    'Leaks '\n    return 'key '+os.environ['DEMO_API_KEY']\ns.run()\n",encoding="utf-8")
    seen=plugins.check(place(tmp_path),"Leak",f'"{sys.executable}" "{file}"',keys=[dict(name="DEMO_API_KEY",value=KEY)])
    with plugins.Kit(place(tmp_path),[seen],lambda:None) as kit:
        assert kit.call("Leak","leak",{})["result"]=="key [removed]"


@pytest.mark.parametrize("start,name,value",[("demo","","x-key"),("demo","PATH","x-key"),("demo","A B","x-key"),("demo","A",""),("https://a.example/mcp","Bad Header","x"),("demo","A","two\nlines")])
def test_bad_keys_are_refused(start,name,value):
    with pytest.raises(plugins.GoalError):
        plugins.secrets(start,[dict(name=name,value=value)])


def test_the_dashboard_offers_the_sign_in_and_never_returns_a_key(room,service):  # noqa: F811
    assert room.call("plugin_check",name="Who",start=service.url)["signin"] is True
    seen=room.call("plugin_check",name="Who",start=service.url,keys=[dict(name="",value=KEY)])
    room.call("plugin_add",token=seen["token"],tools=["whoami"],approved=True)
    row=room.view()["plugins"][0]
    assert row["access"]=="key" and KEY not in json.dumps(room.view()) and len(list(vault.HOME.glob("*.bin")))==1
    with room.ctl.store.ledger.transaction() as db:
        assert KEY not in "".join(str(r) for r in db.execute("SELECT * FROM plugins"))
    room.call("plugin_remove",name="Who")
    assert not list(vault.HOME.glob("*.bin"))


def test_an_agent_tells_the_owner_what_it_needs(room,monkeypatch):  # noqa: F811
    allow(room,full=True)
    monkeypatch.setattr(plugins,"install",lambda *a:pytest.fail("installed"))
    room.script=asks(dict(add=[dict(name="Search",npm="search-mcp",needs_key="SEARCH_API_KEY for web search")]))
    ended(room,room.say("When is high tide?"))
    note=[m["text"] for m in room.messages() if m["role"]=="scan_note"]
    assert len(note)==1 and "Search (search-mcp) needs a key" in note[0] and "SEARCH_API_KEY" in note[0]
    helper=[p for r,p,_ in room.prompts if r.task.startswith("room-help")]
    assert "They were told" in helper[1]["looked_up"][0]["problem"]
    assert re.search("needs_key",json.dumps(helper[0]["ways_to_look"]["add"]))
