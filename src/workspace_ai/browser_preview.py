"""Public page browsing. Every external GET passes the pinned host fetcher.

Edge never reaches the network. The host fetches an approved page, rebuilds inert
markup with its own control names, and Playwright MCP operates that offline copy.
"""
import asyncio
import copy
import html
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

from . import tools
from .observations import Moved, PageError, StaticPage, fetch, scope

HEIGHT=720
PAGES=20
REQUIRED={"browser_navigate","browser_snapshot","browser_click","browser_type","browser_press_key",
          "browser_hover","browser_select_option","browser_take_screenshot"}
ENTRIES={"text","search","number","url"}


class StepError(ValueError):
    """Host wording only. Never repeat page or server text as an explanation."""


def follow(start,current,href):
    url=urljoin(current,href).split("#")[0]
    scope([url],False)
    base,target=urlsplit(start),urlsplit(url)
    prefix=base.path.rpartition("/")[0]+"/"
    if target.netloc!=base.netloc or not (target.path or "/").startswith(prefix):
        raise PermissionError
    return url


def words(text):
    return " ".join(text.split())


class Document(StaticPage):
    tags=StaticPage.tags|set("details button label strong em b i section div span header footer nav aside "
                             "dl dt dd blockquote figure figcaption caption option".split())
    void=set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.controls={}
        self.counts={}
        self.forms=[]
        self.labels={}
        self.names={}
        self.title=""
        self.skip=None
        self.capture=[]
        self.form=None

    def control(self,kind,label="",**extra):
        self.counts[kind]=self.counts.get(kind,0)+1
        ref=f"{kind}-{self.counts[kind]}"
        self.controls[ref]=dict(kind=kind,label=label,**extra)
        return ref

    def handle_starttag(self,tag,attrs):
        fields={k:v or "" for k,v in attrs}
        if self.skip:
            if tag==self.skip[0]:
                self.skip[1]+=1
            return
        concealed=("hidden" in fields or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",fields.get("style",""),re.I))
        if (concealed or tag in ("svg","iframe","object")) and tag not in self.void:
            # Text a person cannot see must not become visible to an agent.
            self.skip=[tag,1]
            return
        if self.hidden or concealed:
            return super().handle_starttag(tag,attrs)
        if tag=="title":
            self.capture.append(("title",None,[]))
        elif tag=="form":
            self.form=dict(action=fields.get("action",""),method=(fields.get("method") or "get").lower(),fields=[])
            self.forms.append(self.form)
        elif tag=="a" and fields.get("href"):
            ref=self.control("link",href=fields["href"])
            self.parts.append(f'<a id="{ref}" href="#{ref}">')
            self.capture.append(("a",ref,[]))
        elif tag=="img":
            if words(fields.get("alt","")):
                self.parts.append("[Image: "+html.escape(words(fields["alt"])[:160])+"] ")
        elif tag in ("input","textarea"):
            self.field(tag,fields)
        elif tag=="select":
            ref=self.control("choice",self.named(fields),source=fields.get("id"),options=[],values={})
            self.bind(ref,fields)
            self.controls[ref]["part"]=len(self.parts)
            self.parts.append("")
            self.capture.append(("select",ref,[]))
        elif tag=="option":
            if self.capture and self.capture[-1][0]=="option":
                self.finish(*self.capture.pop())
            for kind,ref,_ in reversed(self.capture):
                if kind=="select":
                    self.parts.append("<option"+(" selected" if "selected" in fields else "")+">")
                    self.capture.append(("option",ref,[fields.get("value"),"selected" in fields]))
                    break
        elif tag=="button":
            submit=self.form is not None and fields.get("type","submit").lower()=="submit"
            ref=self.control("form" if submit else "button",self.named(fields),form=self.form)
            self.parts.append(f'<button id="{ref}" type="button">')
            self.capture.append(("button",ref,[]))
        elif tag=="summary":
            ref=self.control("toggle")
            self.parts.append(f'<summary id="{ref}">')
            self.capture.append(("summary",ref,[]))
        elif tag=="details":
            self.parts.append("<details open>" if "open" in fields else "<details>")
        elif tag=="label":
            self.capture.append(("label",fields.get("for"),[]))
            self.parts.append("<label>")
        else:
            super().handle_starttag(tag,attrs)

    def named(self,fields):
        return words(fields.get("aria-label") or fields.get("placeholder") or fields.get("title") or "")[:120]

    def bind(self,ref,fields,value=""):
        item=self.controls[ref]
        item.update(name=fields.get("name",""),form=self.form,value=value)
        if self.form is not None:
            self.form["fields"].append(ref)

    def field(self,tag,fields):
        kind="textarea" if tag=="textarea" else (fields.get("type") or "text").lower()
        if kind in ENTRIES or kind=="textarea":
            ref=self.control("entry",self.named(fields),source=fields.get("id"))
            self.bind(ref,fields,fields.get("value",""))
        elif kind in ("checkbox","radio"):
            ref=self.control("check",self.named(fields),source=fields.get("id"),radio=kind=="radio",
                             checked="checked" in fields)
            self.bind(ref,fields,fields.get("value","on"))
        elif kind=="hidden" and self.form is not None:
            self.form["fields"].append((fields.get("name",""),fields.get("value","")))
            return
        elif kind in ("submit","image") and self.form is not None:
            label=words(fields.get("value") or fields.get("alt") or "Submit")[:120]
            ref=self.control("form",label,form=self.form)
            self.parts.append(f'<button id="{ref}" type="button">{html.escape(label)}</button>')
            return
        else:
            # Passwords, files, email addresses and telephone numbers stay out of reach.
            if self.form is not None and kind in ("password","file","email","tel"):
                self.form["private"]=True
            return
        self.controls[ref]["part"]=len(self.parts)
        self.parts.append("")
        if tag=="textarea":
            self.capture.append(("textarea",ref,[]))

    def handle_data(self,data):
        if self.skip:
            return
        if not self.hidden:
            for kind,ref,text in self.capture:
                text.append(data)
            if self.capture and self.capture[-1][0] in ("title","textarea","select"):
                return
        super().handle_data(data)

    def handle_endtag(self,tag):
        if self.skip:
            if tag==self.skip[0]:
                self.skip[1]-=1
                if not self.skip[1]:
                    self.skip=None
            return
        for index in range(len(self.capture)-1,-1,-1):
            if self.capture[index][0]==tag:
                # Close anything the page left open inside this element.
                while len(self.capture)>index:
                    self.finish(*self.capture.pop())
                return
        if tag=="form":
            self.form=None
        elif tag not in ("a","button","summary","select","label","option","textarea","title"):
            super().handle_endtag(tag)

    def finish(self,kind,ref,text):
        if kind=="option":
            value,selected,*rest=text
            label=words("".join(rest))[:120]
            item=self.controls[ref]
            item["options"].append(label)
            item["values"][label]=label if value is None else value
            if selected or len(item["options"])==1:
                item["value"]=item["values"][label]
            self.parts.append("</option>")
            return
        label=words("".join(text))
        if kind=="title":
            self.title=label[:160]
        elif kind=="label":
            self.parts.append("</label>")
            if ref:
                self.labels[ref]=label[:120]
        elif kind=="textarea":
            self.controls[ref]["value"]="".join(text)[:2000]
        elif kind=="select":
            self.parts.append("</select>")
        else:
            if label:
                self.controls[ref]["label"]=label[:120]
            self.parts.append({"a":"</a>","button":"</button>","summary":"</summary>"}[kind])

    def close(self):
        super().close()
        while self.capture:
            self.finish(*self.capture.pop())
        for ref,item in self.controls.items():
            if "part" not in item:
                continue
            item["label"]=item["label"] or self.labels.get(item.pop("source",None),"") or item.get("name","")[:120]
            label=html.escape(item["label"])
            if item["kind"]=="entry":
                markup=f'<input id="{ref}" type="text" aria-label="{label}" value="{html.escape(item["value"])}">'
            elif item["kind"]=="choice":
                markup=f'<select id="{ref}" aria-label="{label}">'
            else:
                group=self.names.setdefault((id(item["form"]),item["name"]),len(self.names))
                markup=(f'<input id="{ref}" type="{"radio" if item["radio"] else "checkbox"}" name="g{group}" '
                        f'aria-label="{label}"'+(" checked" if item["checked"] else "")+">")
            self.parts[item.pop("part")]=markup


class Snapshot:
    """Bounded view of Playwright's accessibility text, measured in rendered pixels."""
    line=re.compile(r"^(\s*)- (.*)$")
    box=re.compile(r" \[box=(-?[\d.]+),(-?[\d.]+),([\d.]+),([\d.]+)\]")

    def __init__(self,text):
        body=text.partition("```yaml\n")[2].rpartition("\n```")[0]
        stack=[]
        nearest=(0.,1.)
        visible=[]
        everything=[]
        self.links=[]
        self.top=self.height=0.
        for raw in body.splitlines():
            match=self.line.match(raw)
            if not match:
                continue
            indent=len(match[1])
            value=match[2]
            while stack and stack[-1][0]>=indent:
                stack.pop()
            found=self.box.search(value)
            area=(float(found[2]),float(found[4])) if found else stack[-1][1] if stack else (0.,1.)
            if found:
                nearest=area
            elif area[1]>HEIGHT:
                # Loose text has no box of its own. Its neighbor places it better than a page-high parent.
                area=nearest
            stack.append((indent,area))
            if found and area[0]+area[1]-self.top>self.height or not everything:
                if not everything:
                    self.top=area[0]
                self.height=max(self.height,area[0]+area[1]-self.top)
            seen=area[0]<HEIGHT and area[0]+area[1]>0
            if value.startswith("/url:"):
                ref=re.search(r"#(link-\d+)",value)
                if seen and ref:
                    self.links.append(ref[1])
                continue
            value=self.box.sub("",re.sub(r" \[(?:ref|cursor)=[^\]]*\]| \[active\]","",value)).rstrip(":")
            value=re.sub(r"^(?:text|paragraph|generic|listitem|cell|strong|emphasis|code): ","",value)
            if value in ("generic","paragraph","list","listitem","main","document","group","table","rowgroup","row"):
                continue
            everything.append(value)
            if seen:
                visible.append(value)
        self.text="\n".join(visible)
        self.full="\n".join(everything)

    def contains(self,text):
        return words(text).casefold() in words(self.full).casefold().replace('\\"','"')

    def position(self):
        if self.height<=HEIGHT:
            return "whole page visible"
        start=max(0.,-self.top)
        return f"showing {round(100*start/self.height)}-{min(100,round(100*(start+HEIGHT)/self.height))}% of page"


class Browser:
    """Host-held state for one assignment. A fresh Edge can always be rebuilt from it."""
    def __init__(self,start):
        self.start=self.current=start
        self.query=""
        self.trail=[]
        self.done=[]
        self.values={}
        self.cache={}
        self.visited=[]

    def copy(self):
        other=copy.copy(self)
        for name in ("trail","done","visited"):
            setattr(other,name,list(getattr(self,name)))
        other.values=dict(self.values)
        # Successful downloads are kept so that recovery does not repeat requests.
        return other


async def in_thread(function):
    """Run blocking work that can be abandoned the moment access ends."""
    import threading
    loop=asyncio.get_running_loop()
    future=loop.create_future()

    def settle(value,error):
        if not future.done():
            future.set_exception(error) if error else future.set_result(value)

    def work():
        value=error=None
        try:
            value=function()
        except Exception as exc:
            error=exc
        try:
            loop.call_soon_threadsafe(settle,value,error)
        except RuntimeError:
            pass
    threading.Thread(target=work,daemon=True).start()
    return await future


async def load(state,url,query,gate):
    key=url+("?"+query if query else "")
    if key in state.cache:
        return url,state.cache[key]
    target,terms=url,query
    for hop in range(4):
        if hop and target in state.cache:
            return target,state.cache[target]
        for attempt in range(2):
            if len(state.visited)>=PAGES:
                raise StepError("Page limit reached for this assignment")
            state.visited.append(target)
            document=Document()
            try:
                markup=await in_thread(lambda:fetch(target,gate,document,query=terms,limit=2*2**20))
                document.markup=markup
                state.cache[key]=document
                if not terms:
                    state.cache[target]=document
                return target,document
            except Moved as moved:
                try:
                    # A redirect cannot leave the approved directory, and cannot carry a query.
                    target,terms=follow(state.start,target,moved.location),""
                except (ValueError,PermissionError):
                    raise StepError("The page redirects outside the approved scope") from None
                break
            except PageError as exc:
                if not exc.transient or attempt:
                    raise StepError(str(exc)) from None
            except (PermissionError,InterruptedError):
                raise
            except (OSError,ValueError) as exc:
                if attempt:
                    raise StepError("The page did not load ("+type(exc).__name__+")") from None
            await asyncio.sleep(.5)
    raise StepError("Too many redirects")


def resolve(document,value,kinds):
    """Exact names only. A missing or repeated name is an explained failure, never a guess."""
    item=document.controls.get(value)
    if item:
        if item["kind"] not in kinds:
            raise StepError(value+" does not support this action")
        return value,item
    if re.fullmatch(r"[a-z]+-\d+",value):
        raise StepError(value+" is not on the current page. Use the names in the latest observation")
    matches=[(ref,c) for ref,c in document.controls.items() if c["kind"] in kinds and c["label"]==words(value)]
    if not matches:
        raise StepError("No control has that exact label on the current page")
    if len({c.get("href",ref) for ref,c in matches})>1:
        raise StepError("Several controls share that label. Use one of: "+", ".join(ref for ref,_ in matches[:8]))
    return matches[0]


def submission(state,document,form,values):
    """Describe the exact GET request. The owner decides before anything is sent."""
    if form["method"]!="get":
        raise StepError("This form changes data on the site. Only GET forms are supported")
    if form.get("private"):
        raise StepError("This form asks for private details, which are never submitted")
    pairs=[]
    for field in form["fields"]:
        if isinstance(field,tuple):
            pairs.append(field)
            continue
        item=document.controls[field]
        value=values.get(field,item["checked"] if item["kind"]=="check" else item["value"])
        if item["kind"]=="check":
            if not value:
                continue
            value=item["value"]
        elif item["kind"]=="choice":
            value=item["values"].get(value,value)
        pairs.append((item["name"],value))
    pairs=[(k,v) for k,v in pairs if k]
    url=urljoin(state.current,form["action"] or state.current).split("#")[0].split("?")[0]
    try:
        scope([url],False)
    except ValueError:
        raise StepError("This form address is outside the approved scope") from None
    if urlsplit(url).netloc!=urlsplit(state.start).netloc or len(urlencode(pairs))>1500:
        raise StepError("This form sends data outside the approved site")
    return dict(url=url,fields=[list(p) for p in pairs],query=urlencode(pairs))


async def lease(path,gate):
    deadline=asyncio.get_running_loop().time()+60
    while True:
        gate()
        held=tools.lease(path)
        try:
            held.__enter__()
            return held
        except OSError:
            if asyncio.get_running_loop().time()>deadline:
                raise StepError("Another assignment is using the browser") from None
            await asyncio.sleep(.25)


ROUTER="""const fs=require('fs');
exports.default=async ({page})=>{
  const context=page.context(),folder=FOLDER;
  await context.setOffline(true);
  await context.route('**/*',route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.origin==='https://page.invalid'&&/^\\/\\d+$/.test(url.pathname)&&request.isNavigationRequest())
      return route.fulfill({status:200,contentType:'text/html; charset=utf-8',
        headers:{'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'"},
        body:fs.readFileSync(folder+url.pathname+'.html','utf8')});
    return route.abort();
  });
};"""


async def attempt(state,actions,gate):
    steps=[]
    png=None
    pending=None
    held=await lease(tools.HOME/"browser.lock",gate)
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            state.current,document=await load(state,state.current,state.query,gate)
            folder=Path(tmp)
            init=folder/"page.cjs"
            init.write_text(ROUTER.replace("FOLDER",json.dumps(str(folder))),encoding="utf8")
            gate()
            async with asyncio.timeout(90), tools.session("browser",snapshot_init=init) as client:
                offered={tool.name for tool in (await client.list_tools()).tools}
                if not REQUIRED<=offered:
                    raise StepError("The installed browser MCP lacks required tools")
                number=0

                async def call(name,**args):
                    gate()
                    if name not in REQUIRED:
                        raise PermissionError
                    result=await client.call_tool(name,arguments=args)
                    gate()
                    if result.is_error:
                        raise StepError("The page control did not respond as expected")
                    return result.content

                async def view():
                    blocks=await call("browser_snapshot",boxes=True)
                    return Snapshot("\n".join(b.text for b in blocks if b.type=="text"))

                async def show():
                    nonlocal number
                    number+=1
                    (folder/f"{number}.html").write_text("<!doctype html><meta charset=utf-8><title>"+
                        html.escape(document.title)+"</title><style>body{font:16px sans-serif}</style>"+document.markup,
                        encoding="utf8")
                    await call("browser_navigate",url=f"https://page.invalid/{number}")

                async def visit(url,query=""):
                    nonlocal document
                    url,document=await load(state,url,query,gate)
                    state.current,state.query=url,query
                    state.done=[]
                    state.values={}
                    await show()

                async def perform(action):
                    """Returns a short host statement of the verified effect."""
                    if "type" in action:
                        ref,item=resolve(document,action["target"],{"entry"})
                        await call("browser_type",target="#"+ref,text=action["type"],submit=False)
                        if not (await view()).contains(action["type"]):
                            raise StepError("The field did not keep the typed text")
                        state.values[ref]=action["type"]
                        return ref+" now contains the text"
                    if "select" in action:
                        ref,item=resolve(document,action["target"],{"choice"})
                        if action["select"] not in item["options"]:
                            raise StepError("That option is not offered. Options: "+", ".join(item["options"][:12]))
                        await call("browser_select_option",target="#"+ref,values=[action["select"]])
                        state.values[ref]=action["select"]
                        return ref+" selected"
                    if "scroll" in action:
                        before=(await view()).top
                        await call("browser_press_key",key={"down":"PageDown","up":"PageUp","top":"Control+Home",
                                                            "bottom":"Control+End"}[action["scroll"]])
                        previous=None
                        for _ in range(20):
                            await asyncio.sleep(.1)
                            now=(await view()).top
                            if now==previous:
                                break
                            previous=now
                        return "scrolled" if now!=before else "already at the edge of the page"
                    if "find" in action:
                        try:
                            await call("browser_hover",target=":text("+json.dumps(action["find"],ensure_ascii=False)+") >> nth=0")
                        except StepError:
                            raise StepError("That text is not on the current page") from None
                        return "text found and scrolled into view"
                    if "expect" in action:
                        if not (await view()).contains(action["expect"]):
                            raise StepError("Expected text is absent")
                        return "expected text is present"
                    ref,item=resolve(document,action["click"],{"check","toggle","button"})
                    if item["kind"]=="button":
                        raise StepError("This button needs page scripts, which stay disabled")
                    before=(await view()).full
                    await call("browser_click",target="#"+ref)
                    if (await view()).full==before and not (item["kind"]=="check" and item["radio"]):
                        raise StepError("The click had no visible effect")
                    if item["kind"]=="check":
                        if item["radio"]:
                            state.values.update({r:False for r,c in document.controls.items() if c["kind"]=="check"
                                and c["radio"] and (c["name"],id(c["form"]))==(item["name"],id(item["form"]))})
                        state.values[ref]=True if item["radio"] else not state.values.get(ref,item["checked"])
                    return ref+" changed the page"

                await show()
                # Repeating the verified actions rebuilds the values as well.
                state.values={}
                for action in state.done:
                    await perform(action)
                before=(await view()).full
                for action in actions:
                    step=dict(action=action)
                    steps.append(step)
                    try:
                        if "screenshot" in action:
                            blocks=await call("browser_take_screenshot",type="png")
                            png,=[block.data for block in blocks if block.type=="image"]
                            detail="captured"
                        elif "back" in action:
                            if not state.trail:
                                raise StepError("There is no earlier page")
                            url,query=state.trail[-1]
                            await visit(url,query)
                            state.trail.pop()
                            detail="returned to "+state.current
                        elif "submit" in action:
                            _,item=resolve(document,action["submit"],{"form"})
                            pending=submission(state,document,item["form"],state.values)
                            step.update(ok=False,detail="waiting for the owner's decision")
                            break
                        else:
                            link=None
                            if "click" in action:
                                try:
                                    link=resolve(document,action["click"],{"link"})[1]
                                except StepError:
                                    resolve(document,action["click"],{"check","toggle","button","link"})
                            if link:
                                try:
                                    destination=follow(state.start,state.current,link["href"])
                                except (ValueError,PermissionError):
                                    raise StepError("That link leaves the approved scope") from None
                                came=(state.current,state.query)
                                if destination!=state.current or state.query:
                                    await visit(destination)
                                    state.trail.append(came)
                                detail="opened "+state.current
                            else:
                                detail=await perform(action)
                                if "expect" not in action:
                                    state.done.append(action)
                        step.update(ok=True,detail=detail)
                    except StepError as exc:
                        step.update(ok=False,detail=str(exc))
                        break
                final=await view()
                controls=[]
                for ref,item in document.controls.items():
                    if item["kind"]=="link" or item["kind"]=="button":
                        continue
                    row=dict(ref=ref,label=item["label"])
                    if item["kind"] in ("entry","choice","check"):
                        row["value"]=state.values.get(ref,item["checked"] if item["kind"]=="check" else item["value"])
                    if item["kind"]=="choice":
                        row["value"]=next((k for k,v in item["values"].items() if row["value"] in (k,v)),"")
                        row["options"]=item["options"][:12]
                    controls.append(row)
                links=[dict(ref=ref,label=document.controls[ref]["label"]) for ref in dict.fromkeys(final.links)
                       if ref in document.controls and document.controls[ref]["label"]]
                return dict(url=state.current,title=document.title,text=final.text,position=final.position(),
                            links=links[:40],controls=controls[:30],changed=final.full!=before,
                            steps=steps,png=png,pending=pending)
    finally:
        held.__exit__(None,None,None)


async def browse(state,actions,gate,recovered=None):
    """Run one batch. A crashed or stalled MCP server is replaced once from host-held state."""
    for turn in range(2):
        working=state.copy()
        try:
            result=await attempt(working,actions,gate)
        except (StepError,PermissionError,InterruptedError):
            raise
        except Exception as exc:
            gate()
            if turn:
                raise StepError("The browser stopped responding twice") from exc
            if recovered:
                recovered(type(exc).__name__)
            continue
        state.__dict__.update(working.__dict__)
        return result
