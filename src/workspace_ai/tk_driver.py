"""Runs only in the disposable project AppContainer, on its own private Windows desktop.

Actions address widgets directly. No OS-wide input, focus or screen capture is involved.
"""
import base64
import ctypes as c
import json
import runpy
import struct
import os
import sys
import time
import tkinter as tk
from tkinter import commondialog, messagebox, simpledialog
import zlib


MESSAGES=[]
ERRORS=[]
KINDS={"Button":"button","TButton":"button","Checkbutton":"check","TCheckbutton":"check",
       "Radiobutton":"check","TRadiobutton":"check","Entry":"entry","TEntry":"entry","Spinbox":"entry",
       "TSpinbox":"entry","Text":"entry","TCombobox":"choice","Listbox":"choice","Menubutton":"choice",
       "TMenubutton":"choice","Treeview":"choice","TNotebook":"choice"}


class StepError(ValueError):
    pass


def screenshot(root):
    width,height=root.winfo_width(),root.winfo_height()
    if not (1<=width<=1600 and 1<=height<=1200):
        raise StepError("The window is too large to capture")
    user,gdi=c.windll.user32,c.windll.gdi32
    ptr=c.c_void_p
    gdi.CreateCompatibleDC.restype=gdi.CreateDIBSection.restype=gdi.SelectObject.restype=ptr
    dc=ptr(gdi.CreateCompatibleDC(None))
    header=struct.pack("<IiiHH6I",40,width,-height,1,32,0,0,0,0,0,0)
    data=ptr()
    bitmap=ptr(gdi.CreateDIBSection(dc,header,0,c.byref(data),None,0))
    if not dc or not bitmap:
        raise RuntimeError
    previous=ptr(gdi.SelectObject(dc,bitmap))
    try:
        if not user.PrintWindow(ptr(root.winfo_id()),dc,3):
            raise RuntimeError
        gdi.GdiFlush()
        pixels=c.string_at(data,width*height*4)
    finally:
        gdi.SelectObject(dc,previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)
    rgb=bytearray(width*height*3)
    rgb[0::3],rgb[1::3],rgb[2::3]=pixels[2::4],pixels[1::4],pixels[0::4]
    if len(set(rgb))<2:
        raise RuntimeError("Blank capture")
    raw=b"".join(b"\0"+rgb[i:i+width*3] for i in range(0,len(rgb),width*3))

    def chunk(name,value):
        return struct.pack(">I",len(value))+name+value+struct.pack(">I",zlib.crc32(name+value))

    png=(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">2I5B",width,height,8,2,0,0,0))
         +chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b""))
    return base64.b64encode(png).decode()


def widgets(container):
    for child in container.winfo_children():
        if child.winfo_ismapped() or child.winfo_class()=="Menu":
            yield child
            yield from widgets(child)


def option(widget,name,default=""):
    try:
        return str(widget.cget(name))
    except tk.TclError:
        return default


def rows(tree,parent=""):
    for item in tree.get_children(parent):
        yield item," ".join(str(v) for v in (tree.item(item,"text"),*tree.item(item,"values")) if str(v))
        yield from rows(tree,item)


def commands(menu,prefix=""):
    end=menu.index("end")
    for index in range(0 if end is None else end+1):
        kind=menu.type(index)
        if kind=="cascade":
            child=menu.nametowidget(menu.entrycget(index,"menu"))
            yield from commands(child,prefix+menu.entrycget(index,"label")+" > ")
        elif kind in ("command","checkbutton","radiobutton"):
            yield menu,index,prefix+menu.entrycget(index,"label")


def choices(widget):
    """Visible options and the current one."""
    kind=widget.winfo_class()
    if kind=="TCombobox":
        return [str(v) for v in widget.tk.splitlist(widget.cget("values"))],widget.get()
    if kind=="Listbox":
        items=[str(v) for v in widget.get(0,"end")]
        return items,", ".join(items[i] for i in widget.curselection())
    if kind=="Treeview":
        found=dict(rows(widget))
        return list(found.values()),", ".join(found[i] for i in widget.selection() if i in found)
    if kind=="TNotebook":
        names=[widget.tab(t,"text") for t in widget.tabs()]
        return names,widget.tab(widget.select(),"text") if names else ""
    menu=option(widget,"menu")
    names=[label for _,_,label in commands(widget.nametowidget(menu))] if menu else []
    return names,option(widget,"text")


def value(widget):
    if widget.winfo_class()=="Text":
        return widget.get("@0,0",f"@{widget.winfo_width()},{widget.winfo_height()} lineend")
    return widget.get()


def inventory(root):
    """Names follow the widget order, so every batch and replay sees the same ones."""
    found,counts={},{}

    def add(kind,label,widget,**extra):
        counts[kind]=counts.get(kind,0)+1
        found[f"{kind}-{counts[kind]}"]=dict(kind=kind,label=label,widget=widget,**extra)
    menu=option(root,"menu")
    if menu:
        for owner,index,label in commands(root.nametowidget(menu)):
            add("menu",label,owner,index=index)
    caption=""
    for widget in widgets(root):
        kind=KINDS.get(widget.winfo_class())
        text=option(widget,"text")
        if widget.winfo_class() in ("Label","TLabel"):
            caption=text
        if kind=="entry" and widget.winfo_class()!="Text" and option(widget,"show"):
            continue
        if kind:
            add(kind,text if kind in ("button","check") else caption,widget)
            caption=""
    return found


def disabled(widget):
    try:
        return bool(widget.instate(["disabled"]))
    except (AttributeError,tk.TclError):
        return option(widget,"state")=="disabled"


def resolve(root,name,kinds):
    found=inventory(root)
    if name in found:
        item=found[name]
        if item["kind"] not in kinds:
            raise StepError(name+" does not support this action")
    else:
        matches=[ref for ref,item in found.items() if item["kind"] in kinds and item["label"]==name]
        if not matches:
            raise StepError("No control has that name in the window now")
        if len(matches)>1:
            raise StepError("Several controls share that label. Use one of: "+", ".join(matches[:8]))
        item=found[matches[0]]
    if item["kind"]!="menu" and disabled(item["widget"]):
        raise StepError("That control is disabled")
    return item


def settle(root,seconds=.2):
    end=time.monotonic()+seconds
    while True:
        root.update()
        if time.monotonic()>=end:
            break
        time.sleep(.02)


def text_of(root):
    lines=[]
    for widget in widgets(root):
        kind=widget.winfo_class()
        if kind=="Toplevel":
            lines.append("[Window] "+widget.title())
        elif kind=="Canvas":
            lines.extend(widget.itemcget(i,"text") for i in widget.find_all() if widget.type(i)=="text")
        elif kind=="Text":
            lines.append(value(widget))
        elif kind in ("Listbox","Treeview"):
            lines.extend(choices(widget)[0][:50])
        elif kind not in ("Menu","Menubutton") and option(widget,"text"):
            lines.append(option(widget,"text"))
    return "\n".join(line for line in lines if line.strip())


def perform(root,action):
    if "type" in action:
        widget=resolve(root,action["target"],("entry",))["widget"]
        start="1.0" if widget.winfo_class()=="Text" else 0
        widget.delete(start,"end")
        widget.insert(start,action["type"])
        widget.event_generate("<KeyRelease>")
        settle(root)
        if value(widget).strip()!=action["type"].strip():
            raise StepError("The field did not keep the typed text")
        return action["target"]+" now contains the text"
    if "press" in action:
        widget=resolve(root,action["target"],("entry",))["widget"]
        widget.event_generate({"Enter":"<Return>","Escape":"<Escape>"}[action["press"]])
        settle(root)
        return "key delivered to "+action["target"]
    if "select" in action:
        widget=resolve(root,action["target"],("choice",))["widget"]
        names=choices(widget)[0]
        if action["select"] not in names:
            raise StepError("That option is not offered. Options: "+", ".join(names[:12]))
        index,kind=names.index(action["select"]),widget.winfo_class()
        if kind=="TCombobox":
            widget.set(action["select"])
            widget.event_generate("<<ComboboxSelected>>")
        elif kind=="Listbox":
            widget.selection_clear(0,"end")
            widget.selection_set(index)
            widget.see(index)
            widget.event_generate("<<ListboxSelect>>")
        elif kind=="Treeview":
            item=[i for i,_ in rows(widget)][index]
            widget.see(item)
            widget.selection_set(item)
        elif kind=="TNotebook":
            widget.select(index)
        else:
            menu,entry,_=list(commands(widget.nametowidget(widget.cget("menu"))))[index]
            menu.invoke(entry)
        settle(root)
        return action["target"]+" selected"
    if "scroll" in action:
        targets=[w for w in widgets(root) if hasattr(w,"yview") and w.yview()!=(0.0,1.0)]
        if not targets:
            raise StepError("Nothing in this window scrolls")
        widget=max(targets,key=lambda w:w.winfo_width()*w.winfo_height())
        before=widget.yview()
        if action["scroll"] in ("top","bottom"):
            widget.yview_moveto(0 if action["scroll"]=="top" else 1)
        else:
            widget.yview_scroll(1 if action["scroll"]=="down" else -1,"pages")
        settle(root)
        return "scrolled" if widget.yview()!=before else "already at the edge"
    if "wait" in action:
        settle(root,action["wait"])
        return "waited"
    if "expect" in action:
        shown=[text_of(root),*MESSAGES,*(str(state(item)) for item in inventory(root).values())]
        if " ".join(action["expect"].split()).casefold() not in " ".join(" ".join(shown).split()).casefold():
            raise StepError("Expected text is absent")
        return "expected text is present"
    item=resolve(root,action["click"],("button","check","menu"))
    failures=len(ERRORS)
    if item["kind"]=="menu":
        item["widget"].invoke(item["index"])
    else:
        item["widget"].invoke()
    settle(root)
    if len(ERRORS)>failures:
        raise StepError("The application raised "+ERRORS[-1])
    return "activated"


def state(item):
    widget=item["widget"]
    if item["kind"]=="entry":
        return value(widget)[:200]
    if item["kind"]=="choice":
        return choices(widget)[1][:200]
    if item["kind"]=="check":
        try:
            return "selected" in widget.state()
        except (AttributeError,tk.TclError):
            chosen=option(widget,"value") if widget.winfo_class()=="Radiobutton" else option(widget,"onvalue")
            return str(widget.getvar(option(widget,"variable")))==chosen
    return ""


def emit(**result):
    # Exit at once so that the application cannot append output or keep running.
    print("\n"+json.dumps(dict(result,messages=MESSAGES[-5:],errors=ERRORS[-3:])),flush=True)
    os._exit(0)


def drive(root=None,*args):
    root=(root or tk._default_root)._root()
    steps,png=[],None
    text,controls="",[]
    try:
        settle(root)
        replayed,actions=json.loads(sys.argv[2])
        for action in replayed:
            perform(root,action)
        before=text_of(root)
        for action in actions:
            step=dict(action=action)
            steps.append(step)
            try:
                if "screenshot" in action:
                    windows=[w for w in widgets(root) if w.winfo_class()=="Toplevel"]
                    png=screenshot(windows[-1] if windows else root)
                    detail="captured"
                else:
                    detail=perform(root,action)
                step.update(ok=True,detail=detail)
            except StepError as exc:
                step.update(ok=False,detail=str(exc))
                break
            if not root.winfo_exists():
                break
        text=text_of(root)
        for ref,item in list(inventory(root).items())[:40]:
            row=dict(ref=ref,label=item["label"][:120])
            if item["kind"] in ("entry","choice","check"):
                row["value"]=state(item)
            if item["kind"]=="choice":
                row["options"]=choices(item["widget"])[0][:12]
            if item["kind"]!="menu" and disabled(item["widget"]):
                row["disabled"]=True
            controls.append(row)
        emit(title=root.title()[:160],text=text[:6000],controls=controls,steps=steps,png=png,changed=text!=before)
    except StepError as exc:
        emit(failure="Earlier steps could not be repeated: "+str(exc),steps=[])
    except tk.TclError:
        if steps and "ok" not in steps[-1]:
            steps[-1].update(ok=False,detail="The application closed its window")
        emit(title="",text="The application closed its window.",controls=[],steps=steps,png=png,changed=True)


def dismissed(self,**options):
    """Native dialogs would block and leave the container's window. Record and decline them."""
    details={**getattr(self,"options",{}),**options}
    MESSAGES.append("Dialog: "+" ".join(str(details.get(k) or "") for k in ("title","message")).strip()[:300])
    return {"yesno":"no","okcancel":"cancel","retrycancel":"cancel","yesnocancel":"cancel",
            "abortretryignore":"abort","ok":"ok"}.get(str(details.get("type")),"")


def declined(title,prompt,**options):
    MESSAGES.append(f"Dialog: {title} {prompt}"[:300])


if __name__=="__main__":
    from pathlib import Path
    commondialog.Dialog.show=dismissed
    simpledialog.askstring=simpledialog.askinteger=simpledialog.askfloat=declined

    # The job blocks clipboard reads and writes, but Windows still lets a contained process
    # empty the clipboard. Give applications a private one instead.
    held=[]

    def paste(self,**options):
        if not held:
            raise tk.TclError("clipboard is empty")
        return "".join(held)

    tk.Misc.clipboard_clear=lambda self,**options:held.clear()
    tk.Misc.clipboard_append=lambda self,string,**options:held.append(string)
    tk.Misc.clipboard_get=paste

    def failed(self,kind,error,trace):
        ERRORS.append((kind.__name__+": "+str(error))[:300])

    tk.Tk.report_callback_exception=failed
    tk.Misc.mainloop=tk.mainloop=drive
    sys.path.insert(0,str(Path(sys.argv[1]).resolve().parent))
    application=sys.argv[1]
    try:
        runpy.run_path(application,run_name="__main__")
    except SystemExit:
        pass
    except BaseException as exc:
        emit(failure="The application stopped while starting: "+(type(exc).__name__+": "+str(exc))[:300],steps=[])
    emit(failure="The application ended without opening a Tkinter window",steps=[])
