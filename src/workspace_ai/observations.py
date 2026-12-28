"""Owner-scoped observations. Only approved read IDs can be selected by the planner."""
import asyncio
import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from . import tools
from .reliability import guard
from .steps import digest


def scope(pages,desktop,app=''):
    if not isinstance(pages,list) or len(pages)>3:
        raise ValueError
    hosts=[]
    for page in pages:
        if (not isinstance(page,str) or len(page)>400 or not re.fullmatch(
                r"https://(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,24}(?:/[\w./~-]*)?",page,re.ASCII)
                or ".." in page or page in pages[:len(hosts)]):
            raise ValueError
        host=urlsplit(page).hostname
        if host.endswith((".local",".localhost",".internal",".home",".lan",".onion")):
            raise ValueError
        hosts.append(host)
    return (dict(browser=bool(pages),desktop=bool(desktop or app),external_services=sorted(set(hosts))),
            (["playwright"] if pages else [])+(["windows-mcp"] if desktop else [])+(["project-desktop"] if app else []))


class PageError(ValueError):
    """Host wording for a page that could not be read."""
    def __init__(self,text,transient=False):
        super().__init__(text)
        self.transient=transient


class Moved(PageError):
    def __init__(self,location):
        super().__init__("The page redirects")
        self.location=location


class StaticPage(HTMLParser):
    """Rebuild inert semantic markup. Never pass active content or attributes to Edge."""
    tags=set("h1 h2 h3 h4 h5 h6 p table thead tbody tr th td ul ol li main article code pre br".split())

    def __init__(self):
        super().__init__()
        self.parts=[]
        self.hidden=0

    def handle_starttag(self,tag,attrs):
        if tag in ("script","style","template"):
            self.hidden+=1
        elif tag in self.tags and not self.hidden:
            self.parts.append("<"+tag+">")

    def handle_endtag(self,tag):
        if tag in ("script","style","template"):
            self.hidden=max(0,self.hidden-1)
        elif tag in self.tags and not self.hidden:
            self.parts.append("</"+tag+">")

    def handle_data(self,data):
        if not self.hidden:
            self.parts.append(html.escape(data))


def fetch(url,gate,parser=None,*,query='',limit=524288):
    scope([url],False)
    parsed=urlsplit(url)
    host=parsed.hostname
    # Pin a public IPv4 address while retaining certificate and Host checks.
    address=socket.getaddrinfo(host+".",443,socket.AF_INET,socket.SOCK_STREAM)[0][4][0]
    ip=ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        raise PermissionError
    conn=http.client.HTTPSConnection(host,timeout=10)
    try:
        gate()
        with socket.create_connection((address,443),timeout=10) as sock:
            conn.sock=ssl.create_default_context().wrap_socket(sock,server_hostname=host)
            gate()
            conn.request("GET",(parsed.path or "/")+("?"+query if query else ""),headers={"Accept":"text/html"})
            response=conn.getresponse()
            if response.status in (301,302,303,307,308):
                raise Moved(str(response.headers.get("Location") or ""))
            if response.status!=200:
                raise PageError(f"The site answered with status {response.status}",response.status>=500)
            if response.headers.get_content_type()!="text/html":
                raise PageError("This address is not an HTML page")
            body=response.read(limit+1)
            if len(body)>limit:
                raise PageError("The page is too large")
            parser=parser or StaticPage()
            charset=response.headers.get_content_charset()
            try:
                text=body.decode(charset if isinstance(charset,str) else "utf8","replace")
            except LookupError:
                text=body.decode("utf8","replace")
            parser.feed(text)
            parser.close()
            return "".join(parser.parts)
    finally:
        conn.close()


async def read(kind,page,gate):
    with tools.lease(tools.HOME/(kind+".lock")), tempfile.TemporaryDirectory() as tmp:
        options={}
        if kind=="browser":
            markup=fetch(page,gate)
            init=Path(tmp)/"snapshot.cjs"
            init.write_text("""exports.default = async ({page}) => {
              await page.context().setOffline(true);
              await page.setContent("""+json.dumps(markup)+"); };",encoding="utf8")
            options["snapshot_init"]=init
        gate()
        async with asyncio.timeout(45), tools.session(kind,**options) as client:
            gate()
            name="browser_snapshot" if kind=="browser" else "ControlStatus"
            result=await client.call_tool(name,arguments={})
            if result.is_error:
                raise ValueError
            if kind=="desktop":
                status=result.structured_content or json.loads(result.content[0].text)
                if isinstance(status.get("result"),dict):
                    status=status["result"]
                fields={k:status[k] for k in ("state","policy","enabled","ui_busy")
                        if isinstance(status.get(k),(str,bool))}
                if not fields:
                    raise ValueError
                return guard(json.dumps(fields)[:300])
            return guard("\n".join(c.text for c in result.content if c.type=="text")[:1600])


def options(rt,goal):
    grant=rt.policy.approval.grant
    if goal.get("observation_scope")!=digest(grant.model_dump()):
        return {}
    available={"page-"+str(i+1):url for i,url in enumerate(grant.browser_pages)}
    if grant.desktop_status:
        available["desktop"]="Windows MCP control status only"
    return available


def observe(rt,goal,selected=()):
    grant=rt.policy.approval.grant
    permissions,servers=scope(grant.browser_pages,grant.desktop_status,grant.desktop_app)

    def gate():
        rt.stop.gate()
        if (grant.project!=rt.m.project.id or goal["observation_scope"]!=digest(grant.model_dump())
                or any(getattr(rt.m.permissions,k)!=v for k,v in permissions.items())
                or rt.m.capabilities.mcp_servers!=servers or not rt.policy.candidates(rt.m)):
            raise PermissionError

    offered=options(rt,goal)
    if not set(selected)<=offered.keys():
        raise PermissionError
    requests=[("desktop",None) if key=="desktop" else ("browser",offered[key])
              for key in offered if key in selected]
    results=[]
    for kind,page in requests:
        if any((o["kind"],o["page"])==(kind,page) for o in getattr(rt,"observations",[])):
            continue
        gate()
        try:
            value=asyncio.run(read(kind,page,gate))
        except Exception:
            value=None
        gate()
        info=dict(kind=kind,page=page,available=bool(value))
        rt.log("mcp_observation",info)
        results.append(dict(info,excerpt=value))
    return results
