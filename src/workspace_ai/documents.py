"""Text and pictures out of files the owner attaches. Only reads: no macro, link or program in a file runs."""
import functools
import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import zipfile
from pathlib import Path
from posixpath import join, normpath
from xml.etree import ElementTree as xml

WORD={".docx"}
PAGES={".pdf"}
DOCUMENTS=WORD | PAGES
PICTURES={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp",
          ".gif":"image/gif",".bmp":"image/bmp",".tif":"image/tiff",".tiff":"image/tiff"}
FILE_BYTES=25*2**20
PART_BYTES=40*2**20      # One part of a Word file, unpacked.
SIDE=2000                # Models shrink larger pictures anyway.
PICTURE_BYTES=3*2**20
AT_ONCE=16               # Pictures in one call.
TOTAL_BYTES=15*2**20
W="{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M="{http://schemas.openxmlformats.org/officeDocument/2006/math}"
R="{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
C="{http://schemas.openxmlformats.org/drawingml/2006/chart}"
MARKS={"\u0302":"hat","\u0303":"tilde","\u0304":"bar","\u0305":"bar","\u203e":"bar","\u00af":"bar","^":"hat","~":"tilde","\u20d7":"vec","\u0307":"dot"}


class Unreadable(ValueError):
    pass


def readable(name):
    return Path(name).suffix.lower() in DOCUMENTS | PICTURES.keys()


def group(text):
    return text if len(text)==1 else "{"+text+"}"


def math(node):
    """An equation as one line, close to LaTeX, so that a model can follow and check it."""
    tag=node.tag.removeprefix(M)
    part=lambda name:"".join(math(x) for x in node.findall(M+name))
    def setting(name,default=""):
        found=node.find(f"{M}{tag}Pr/{M}{name}")
        return default if found is None else found.get(M+"val","")
    if tag=="t":
        return node.text or ""
    if tag=="f":
        return "("+part("num")+")/("+part("den")+")"
    if tag in ("sSup","sSub","sSubSup"):
        return part("e")+("_"+group(part("sub")) if "Sub" in tag else "")+("^"+group(part("sup")) if "Sup" in tag else "")
    if tag=="sPre":
        return "_"+group(part("sub"))+"^"+group(part("sup"))+part("e")
    if tag=="rad":
        return "sqrt"+("["+part("deg")+"]" if part("deg") else "")+"("+part("e")+")"
    if tag=="nary":
        low,high=part("sub"),part("sup")
        return setting("chr","\u222b")+("_"+group(low) if low else "")+("^"+group(high) if high else "")+" "+part("e")
    if tag=="d":
        return setting("begChr","(")+setting("sepChr","|").join(math(x) for x in node.findall(M+"e"))+setting("endChr",")")
    if tag=="func":
        return part("fName")+"("+part("e")+")"
    if tag in ("limLow","limUpp"):
        return part("e")+("_" if tag=="limLow" else "^")+group(part("lim"))
    if tag=="acc":
        mark=setting("chr","\u0302")
        return MARKS.get(mark,mark)+"("+part("e")+")"
    if tag=="bar":
        return "bar("+part("e")+")"
    if tag=="m":
        return "["+"; ".join(", ".join(math(e) for e in row.findall(M+"e")) for row in node.findall(M+"mr"))+"]"
    if tag=="eqArr":
        return "; ".join(math(x) for x in node.findall(M+"e"))
    return "" if tag.endswith("Pr") else "".join(math(x) for x in node)


class Word:
    def __init__(self,path):
        self.parts=[]       # Names of picture parts, in reading order.
        self.notes={}
        with zipfile.ZipFile(path) as self.zip:
            self.names=set(self.zip.namelist())
            main="word/document.xml"
            if main not in self.names:
                raise Unreadable("This is not a readable Word file.")
            self.links=self.relations(main)
            self.headings=self.styles()
            body=self.tree(main).find(W+"body")
            text=self.blocks(body if body is not None else ())
            for kind in ("footnote","endnote"):
                name=f"word/{kind}s.xml"
                if name in self.names:
                    self.links=self.relations(name)
                    for note in self.tree(name).findall(W+kind):
                        content=self.blocks(note).strip()
                        if content and (kind,note.get(W+"id")) in self.notes:
                            text+=f"\n\n[{kind} {note.get(W+'id')}] {content}"
            self.text=re.sub(r"\n{3,}","\n\n",text).strip()
            self.pictures=[(Path(p).suffix.lower(),self.bytes(p)) for p in self.parts]

    def bytes(self,name):
        if self.zip.getinfo(name).file_size>PART_BYTES:
            raise Unreadable("This Word file has a part that is too large to read.")
        with self.zip.open(name) as stream:
            data=stream.read(PART_BYTES+1)
        if len(data)>PART_BYTES:
            raise Unreadable("This Word file has a part that is too large to read.")
        return data

    def tree(self,name):
        data=self.bytes(name)
        # Word never writes one. It is only useful to make a small file unfold into a huge one.
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\0" in data[:200]:
            raise Unreadable("This Word file is built in an unusual way and was not opened.")
        return xml.fromstring(data)

    def relations(self,name):
        folder,_,file=name.rpartition("/")
        rels=f"{folder}/_rels/{file}.rels"
        if rels not in self.names:
            return {}
        return {r.get("Id"):normpath(join(folder,r.get("Target",""))) if not r.get("Target","").startswith("/") else r.get("Target")[1:]
                for r in self.tree(rels) if r.get("TargetMode")!="External"}

    def styles(self):
        found={}
        if "word/styles.xml" in self.names:
            for style in self.tree("word/styles.xml").findall(W+"style"):
                name=style.find(W+"name")
                level=re.fullmatch(r"(?i)(?:heading ([1-6])|(title))",name.get(W+"val","") if name is not None else "")
                if level:
                    found[style.get(W+"styleId")]=int(level[1] or 1)
        return found

    def blocks(self,parent):
        rows=[]
        for node in parent:
            if node.tag==W+"p":
                rows.append(self.paragraph(node))
            elif node.tag==W+"tbl":
                rows.append(self.table(node))
            elif node.tag in (W+"sdt",W+"sdtContent",W+"ins",W+"customXml"):
                rows.append(self.blocks(node))
        return "\n\n".join(r for r in rows if r.strip())

    def paragraph(self,node):
        text=self.inline(node).strip()
        style=node.find(f"{W}pPr/{W}pStyle")
        level=self.headings.get(style.get(W+"val")) if style is not None else None
        if text and level:
            return "#"*level+" "+text
        return "- "+text if text and node.find(f"{W}pPr/{W}numPr") is not None else text

    def table(self,node):
        rows=[]
        for row in node.iter(W+"tr"):
            cells=[]
            for cell in row.findall(W+"tc"):
                span=cell.find(f"{W}tcPr/{W}gridSpan")
                cells.append(re.sub(r"\s*\n\s*"," / ",self.blocks(cell)).replace("|","\\|"))
                cells+=[""]*(min(50,int(span.get(W+"val","1")))-1 if span is not None else 0)
            rows.append("| "+" | ".join(cells)+" |")
            if len(rows)==1:
                rows.append("|"+" --- |"*len(cells))
        return "\n".join(rows)

    def inline(self,node):
        tag=node.tag
        if tag==W+"t":
            return node.text or ""
        if tag in (W+"tab",W+"ptab"):
            return "\t"
        if tag in (W+"br",W+"cr"):
            return "\n"
        if tag==W+"noBreakHyphen":
            return "-"
        if tag in (W+"pPr",W+"rPr",W+"del",W+"moveFrom",W+"instrText"):
            return ""
        if tag==M+"oMathPara":
            return "\n".join("$"+math(x)+"$" for x in node.findall(M+"oMath"))
        if tag==M+"oMath":
            return "$"+math(node)+"$"
        if tag in (W+"footnoteReference",W+"endnoteReference"):
            kind=tag.removeprefix(W).removesuffix("Reference")
            self.notes[kind,node.get(W+"id")]=True
            return f"[{kind} {node.get(W+'id')}]"
        if tag.endswith("}AlternateContent"):
            return self.inline(node[0]) if len(node) else ""     # The rest repeats the same thing for old programs.
        if tag==W+"txbxContent":
            return "\n"+self.blocks(node)+"\n"
        if tag==C+"chart" and node.get(R+"id"):
            return self.chart(self.links.get(node.get(R+"id")))
        shown=""
        link=node.get(R+"embed") if tag.endswith("}blip") else node.get(R+"id") if tag.endswith("}imagedata") else None
        name=self.links.get(link)
        if name in self.names:
            if name not in self.parts:
                self.parts.append(name)
            shown=f"[Picture {self.parts.index(name)+1} of this file]"
        if tag.endswith("}docPr") and node.get("descr"):
            shown="[Description: "+node.get("descr")[:500]+"] "
        return shown+"".join(self.inline(x) for x in node)

    def chart(self,name):
        """A chart drawn by Word itself has no picture, but it keeps its numbers."""
        if name not in self.names:
            return ""
        root=self.tree(name)
        def values(node,kind):
            found=node.find(C+kind)
            return [] if found is None else [v.text or "" for v in found.iter(C+"v")][:200]
        rows=[]
        for series in root.iter(C+"ser"):
            x,y=(values(series,"cat") or values(series,"xVal")),(values(series,"val") or values(series,"yVal"))
            rows.append(" ".join(values(series,"tx") or ["Series"])+": "+", ".join(f"{a}={b}" for a,b in zip(x,y)) if len(x)==len(y)
                        else " ".join(values(series,"tx") or ["Series"])+": "+", ".join(y))
        return "\n[Chart with these numbers]\n"+"\n".join(rows)+"\n"


# Runs alone, with a limit on time and memory, because a broken PDF can keep a reader busy for ever.
READER=r"""import json,re,pypdf
CAPTION=re.compile(r'(?im)^\s*(?:figure|fig\.?|chart|scheme|diagram|abbildung|abb\.?)\s*\d')
file=pypdf.PdfReader('in.pdf')
if file.is_encrypted and not file.decrypt(''): raise SystemExit(3)
def drawn(page):
    found=0
    for item in ((page.get('/Resources') or {}).get('/XObject') or {}).values():
        item=item.get_object()
        if item.get('/Subtype')=='/Image' and min(item.get('/Width',0),item.get('/Height',0))>=100: found+=1
        elif item.get('/Subtype')=='/Form' and len(item.get_data())>4000: found+=1
    return found
rows,total=[],0
for page in file.pages[:400]:
    try: text=page.extract_text() or ''
    except Exception: text=''
    try: pictures=drawn(page)
    except Exception: pictures=0
    # Captioned pages first, then pages with pictures, then pages without text, which are usually scans.
    rank=0 if CAPTION.search(text) else 1 if pictures else 2 if len(text.strip())<100 else None
    rows.append([text.encode('utf-8','replace').decode(),rank]);total+=len(text)
    if total>2000000: break
json.dump(dict(pages=len(file.pages),rows=rows),open('out.json','w',encoding='utf-8'))
"""


def alone(argv,folder,seconds):
    from .process import run
    env={k:os.environ[k] for k in ("SYSTEMROOT","TEMP","TMP","USERPROFILE","LOCALAPPDATA","APPDATA","PROGRAMDATA") if k in os.environ}
    return run(argv,b"",folder,seconds,env=env,memory_mib=2048)[0]


def shell():
    return [str(Path(os.environ["SYSTEMROOT"])/"System32/WindowsPowerShell/v1.0/powershell.exe"),"-NoProfile","-NonInteractive","-Command"]


@functools.lru_cache(maxsize=64)
def pdf_text(path,size,changed):
    """Text page by page, and the pages worth seeing as a picture."""
    with tempfile.TemporaryDirectory(prefix="pages-") as folder:
        (Path(folder)/"in.pdf").write_bytes(Path(path).read_bytes())
        try:
            code=alone([sys.executable,"-I","-c",READER],folder,90)
        except (OSError,RuntimeError,ValueError):
            code=1
        out=Path(folder)/"out.json"
        if code or not out.is_file():
            raise Unreadable("This PDF is locked with a password." if code==3 else "This PDF could not be opened. It may be damaged.")
        found=json.loads(out.read_text(encoding="utf-8"))
    ranked=sorted((rank,number) for number,(_,rank) in enumerate(found["rows"],1) if rank is not None)
    shown=sorted(number for _,number in ranked[:AT_ONCE])
    parts=[f"[Page {number}]"+(f" [Picture {shown.index(number)+1} of this file shows this page]" if number in shown else "")+"\n"+text.strip()
           for number,(text,_) in enumerate(found["rows"],1)]
    if len(ranked)>len(shown):
        parts.insert(0,f"[{len(ranked)} pages have figures or are scans. {len(shown)} of them are shown as pictures.]")
    if found["pages"]>len(found["rows"]):
        parts.append(f"[Only the first {len(found['rows'])} of {found['pages']} pages were read.]")
    return "\n\n".join(parts),tuple(shown)


DRAW=r"""$ErrorActionPreference='Stop';Add-Type -AssemblyName System.Runtime.WindowsRuntime
$wait=[WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1}
$op=$wait|Where-Object{$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'}|Select-Object -First 1
$act=$wait|Where-Object{$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'}|Select-Object -First 1
function Wait-Result($x,$t){$k=$op.MakeGenericMethod($t).Invoke($null,@($x));$k.Wait();$k.Result}
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime];$null=[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime];$here=(Get-Location).Path
$file=Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync("$here\in.pdf")) ([Windows.Storage.StorageFile])
$pdf=Wait-Result ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
foreach($n in NUMBERS){ try { $page=$pdf.GetPage($n-1);$s=New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
 $o=New-Object Windows.Data.Pdf.PdfPageRenderOptions;$z=1600/[double][Math]::Max($page.Size.Width,$page.Size.Height)
 $o.DestinationWidth=[Math]::Max(1,[Math]::Floor($page.Size.Width*$z));$o.DestinationHeight=[Math]::Max(1,[Math]::Floor($page.Size.Height*$z))
 $act.Invoke($null,@($page.RenderToStreamAsync($s,$o))).Wait()
 $f=[IO.File]::Create("$here\$n.png");[System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($s).CopyTo($f);$f.Close();$page.Dispose() } catch {} }"""     # Windows adds its own display scaling to these 1,600 pixels.


@functools.lru_cache(maxsize=4)
def pdf_pictures(path,size,changed,numbers):
    """Windows draws the pages, so drawn charts and scans are seen exactly as printed."""
    with tempfile.TemporaryDirectory(prefix="pages-") as folder:
        (Path(folder)/"in.pdf").write_bytes(Path(path).read_bytes())
        try:
            alone([*shell(),DRAW.replace("NUMBERS",",".join(map(str,numbers)))],folder,90)
        except (OSError,RuntimeError,ValueError):
            pass
        files=[Path(folder)/f"{n}.png" for n in numbers]
        # An empty entry keeps the numbers in the text right when one page cannot be drawn.
        return tuple(f.read_bytes() if f.is_file() else b"" for f in files)


def load(path,pictures=True):
    """Text and raw pictures of a document, or the picture itself. Without pictures, their place in the list stays empty."""
    path=Path(path)
    kind=path.suffix.lower()
    if path.stat().st_size>FILE_BYTES:
        raise Unreadable(f"Use files of up to {FILE_BYTES//2**20} MB.")
    if kind in PAGES:
        info=path.stat()
        text,numbers=pdf_text(str(path),info.st_size,info.st_mtime_ns)
        drawn=pdf_pictures(str(path),info.st_size,info.st_mtime_ns,numbers) if pictures and numbers else [b""]*len(numbers)
        return text,[(".png",data) for data in drawn]
    if kind in PICTURES:
        return "",[(kind,path.read_bytes())]
    if kind not in WORD:
        raise Unreadable("This kind of file cannot be read.")
    try:
        word=Word(path)
    except (zipfile.BadZipFile,xml.ParseError,KeyError,RuntimeError,NotImplementedError,RecursionError) as exc:
        raise Unreadable("This Word file could not be opened. It may be damaged or locked with a password.") from exc
    return word.text,word.pictures


def measure(data):
    """Type, width and height as the content says, whatever the name claims."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data)>24:
        return ("image/png",*struct.unpack(">II",data[16:24]))
    if data.startswith(b"RIFF") and data[8:12]==b"WEBP":
        return "image/webp",0,0
    if data.startswith(b"\xff\xd8\xff"):
        at=2
        while at+9<len(data) and data[at]==0xff:
            mark=data[at+1]
            if 0xc0<=mark<=0xcf and mark not in (0xc4,0xc8,0xcc):
                height,width=struct.unpack(">HH",data[at+5:at+9])
                return "image/jpeg",width,height
            at+=2+struct.unpack(">H",data[at+2:at+4])[0] if mark!=0xff else 1
        return "image/jpeg",SIDE+1,0
    return None,0,0


REDRAW=r"""$ErrorActionPreference='Stop';Add-Type -AssemblyName System.Drawing
Get-ChildItem -Filter '*.in' | ForEach-Object { try {
 $from=[Drawing.Image]::FromFile($_.FullName);$scale=[Math]::Min(1.0,SIDE/[double][Math]::Max($from.Width,$from.Height))
 if($from -is [Drawing.Imaging.Metafile]){$scale=1600/[double][Math]::Max($from.Width,$from.Height)}
 $to=New-Object Drawing.Bitmap ([Math]::Max(1,[int]($from.Width*$scale))),([Math]::Max(1,[int]($from.Height*$scale)))
 $pen=[Drawing.Graphics]::FromImage($to);$pen.Clear([Drawing.Color]::White);$pen.InterpolationMode='HighQualityBicubic'
 $pen.DrawImage($from,0,0,$to.Width,$to.Height);$name=[IO.Path]::ChangeExtension($_.FullName,'png');$to.Save($name,[Drawing.Imaging.ImageFormat]::Png)
 if((Get-Item $name).Length -gt BYTES){Remove-Item $name;$to.Save([IO.Path]::ChangeExtension($_.FullName,'jpg'),[Drawing.Imaging.ImageFormat]::Jpeg)}
 $pen.Dispose();$to.Dispose();$from.Dispose() } catch {} }""".replace("SIDE",str(SIDE)).replace("BYTES",str(PICTURE_BYTES))


def redraw(items):
    """Windows redraws large pictures smaller, and formats that models do not know as PNG."""
    found={}
    with tempfile.TemporaryDirectory(prefix="pictures-") as folder:
        for key,data in items.items():
            (Path(folder)/f"{key}.in").write_bytes(data)
        try:
            alone([*shell(),REDRAW],folder,60)
        except (OSError,RuntimeError,ValueError):
            pass
        for key in items:
            for end in ("png","jpg"):
                file=Path(folder)/f"{key}.{end}"
                if file.is_file() and file.stat().st_size<=PICTURE_BYTES:
                    found[key]=file.read_bytes()
    return found


def viewable(items):
    """(label, raw) pairs as pictures a model can open, in the same order. What cannot be shown is left out."""
    ready,later={},{}
    for index,(label,data) in enumerate(items):
        mime,width,height=measure(data)
        if mime and len(data)<=PICTURE_BYTES and max(width,height)<=SIDE:
            ready[index]=data
        elif data:
            later[index]=data
    ready.update(redraw(later) if later else {})
    shown,total=[],0
    for index,(label,_) in enumerate(items):
        data=ready.get(index)
        mime=measure(data)[0] if data else None
        if mime and len(shown)<AT_ONCE and total+len(data)<=TOTAL_BYTES:
            total+=len(data)
            shown.append(dict(label=label,mime=mime,data=data,sha256=hashlib.sha256(data).hexdigest()))
    return shown
