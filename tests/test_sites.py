"""Pages that need JavaScript or a sign-in. A real Edge reads local fixture pages."""
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_rooms import ended,room  # noqa: F401
from test_strategy import dashboard  # noqa: F401
from workspace_ai import sites,vault
from workspace_ai.tools import HOME


@pytest.fixture
def web(monkeypatch):
    log=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path,self.headers.get("Cookie")))
            signed="session=ok" in (self.headers.get("Cookie") or "")
            body={"/js":"<title>Shop</title><div id=a>empty</div><a href='/next'>Next page</a><script>setTimeout(()=>{a.textContent='Made by a script '+'x'.repeat(13000)+'THE END'},300)</script>",
                  "/private":"<main>Members only: 42</main>" if signed else "<form>Sign in <input type=password></form>",
                  "/home":f"<script>fetch('{Handler.inner}').then(r=>r.text()).then(t=>document.body.append('GOT '+t)).catch(()=>document.body.append('blocked'))</script>",
                  }.get(self.path,"none")
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.send_header("Access-Control-Allow-Origin","*")
            self.end_headers()
            self.wfile.write(body.encode())
        def log_message(self,*a):
            pass
    Handler.inner=""
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    port=server.server_address[1]
    original=sites.public
    def public(host,wanted):
        """Only the fixture host is let through to this computer."""
        if host=="site.example":
            return "127.0.0.1"
        return original(host,wanted)
    monkeypatch.setattr(sites,"public",public)
    monkeypatch.setattr(sites,"ADDRESS",r"http://site\.example:\d+/\S*")
    monkeypatch.setenv("WORKSPACE_AI_BROWSER",str(real_modules()))
    server.log,server.root,server.handler=log,f"http://site.example:{port}",Handler
    yield server
    server.shutdown()


def real_modules():
    """Test runs use another folder for data. The browser is installed only once."""
    path=HOME/"environments/browser/node_modules"
    return path if path.exists() else Path.home()/"AppData/Local/WorkspaceAI/environments/browser/node_modules"


def read(store,url,web_allowed=True,**more):
    return sites.read(store,"p",dict(page=url,**more),web_allowed,threading.Event(),lambda:None)


@pytest.fixture
def store(room):  # noqa: F811
    return room.ctl.store


def test_scripts_run_and_long_pages_continue(web,store):
    row=read(store,web.root+"/js")
    assert row["text"].startswith("Made by a script") and row["title"]=="Shop" and row["links"]=={web.root+"/next":"Next page"}
    assert row["continues_at"]==sites.TEXT and "THE END" in read(store,web.root+"/js",**{"from":row["continues_at"]})["text"]


def test_a_page_cannot_reach_this_computer(web,store):
    secret=ThreadingHTTPServer(("127.0.0.1",0),web.handler)
    threading.Thread(target=secret.serve_forever,daemon=True).start()
    web.handler.inner=f"http://127.0.0.1:{secret.server_address[1]}/js"
    assert "blocked" in read(store,web.root+"/home")["text"]
    assert ("/js",None) not in web.log
    secret.shutdown()


@pytest.mark.parametrize("host",["127.0.0.1","localhost","10.0.0.1","192.168.1.1","169.254.169.254","::1"])
def test_private_addresses_are_refused(host):
    with pytest.raises((PermissionError,OSError)):
        sites.public(host,443)
    with pytest.raises(PermissionError):
        sites.public("1.1.1.1",22)


def test_a_sign_in_is_kept_encrypted_and_only_for_its_site(web,store,monkeypatch):
    assert "asks for a sign-in" in read(store,web.root+"/private")["note"]
    cookie=lambda domain,name:dict(name=name,value="ok",domain=domain,path="/",expires=-1,httpOnly=True,secure=False,sameSite="Lax")
    real=sites.open_browser
    monkeypatch.setattr(sites,"open_browser",lambda *a:dict(state=dict(cookies=[cookie("site.example","session"),cookie("accounts.other.example","sso")],origins=[])))
    assert sites.sign_in(store,"p",web.root+"/private")==dict(host="site.example")
    monkeypatch.setattr(sites,"open_browser",real)
    kept=sites.known(store,"p")[0]
    assert [c["name"] for c in vault.read(kept["vault"])["state"]["cookies"]]==["session"]
    assert b"session" not in vault.place(kept["vault"]).read_bytes()
    row=read(store,web.root+"/private",False)       # The site itself was allowed, not the whole web.
    assert row["text"]=="Members only: 42" and "session" not in json.dumps(row)
    assert vault.read(kept["vault"])["state"]["cookies"]
    assert sites.known(store,"another")==[]
    sites.remove(store,"p","site.example")
    assert not vault.read(kept["vault"]) and "problem" in read(store,web.root+"/private",False)


def test_an_empty_sign_in_is_not_kept(web,store,monkeypatch):
    monkeypatch.setattr(sites,"open_browser",lambda *a:dict(state=dict(cookies=[],origins=[])))
    with pytest.raises(sites.GoalError):
        sites.sign_in(store,"p",web.root+"/x")
    assert not list(vault.HOME.glob("*.bin"))


@pytest.mark.parametrize("url",["http://a.example/","file:///c:/x","https://user:pw@a.example/","https://a.example:8443/","javascript:1","https://a.example/\nx"])
def test_only_plain_https_addresses(url,store):
    assert "problem" in read(store,url)


@pytest.mark.parametrize("site,host,same",[("www.a.example","a.example",True),("a.example","b.a.example",True),("a.example","nota.example",False),("a.example","a.example.evil.example",False)])
def test_a_sign_in_covers_only_its_own_site(site,host,same):
    assert sites.covers(site,host) is same


def test_a_helper_opens_a_page(room,monkeypatch):  # noqa: F811
    from test_scan import allow,asks
    allow(room,full=True)
    monkeypatch.setattr(sites,"open_browser",lambda mode,url,*a:dict(title="Tides",text="High tide at noon. mail someone@example.org",login=False,links=[],url=url,status=200,state=None))
    room.script=asks(dict(page=[dict(page="https://tides.example/oslo")]))
    ended(room,room.say("When is high tide?"))
    helper=[p for r,p,_ in room.prompts if r.task.startswith("room-help")]
    assert "page" in helper[0]["ways_to_look"] and "High tide at noon" in helper[1]["looked_up"][0]["text"]
    assert "someone@example.org" not in json.dumps(helper[1])
