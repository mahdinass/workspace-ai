"""Attached Word files and pictures. Every file here is made by the test."""
import io
import struct
import zipfile
import zlib

import pytest

from workspace_ai import documents, project_view, providers, workspace
from workspace_ai.control import Runtime
from test_workspace import manifest
from test_rooms import ended, room  # noqa: F401

W='xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
SPACES=W+(' xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
          ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"')


def png(width=4,height=3,shade=90):
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,0,0,0,0))+
            chunk(b"IDAT",zlib.compress((b"\0"+bytes([shade])*width)*height))+chunk(b"IEND",b""))


def p(text,extra=""):
    return f"<w:p>{extra}<w:r><w:t>{text}</w:t></w:r></w:p>"


def picture(rid):
    return f'<w:p><w:r><w:drawing><a:blip r:embed="{rid}"/></w:drawing></w:r></w:p>'


def r(text):
    return f"<m:r><m:t>{text}</m:t></m:r>"


BODY=(p("Methods",'<w:pPr><w:pStyle w:val="H1"/></w:pPr>')+
      '<w:p><w:r><w:t>We test </w:t></w:r><w:del><w:r><w:delText>old</w:delText></w:r></w:del><w:ins><w:r><w:t>new clips</w:t></w:r></w:ins>'
      '<w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
      f'<w:p><m:oMath>{r("y=")}<m:f><m:num>{r("a")}</m:num><m:den><m:rad><m:deg/><m:e>{r("b")}</m:e></m:rad></m:den></m:f>'
      f'<m:sSup><m:e>{r("x")}</m:e><m:sup>{r("12")}</m:sup></m:sSup></m:oMath></w:p>'
      "<w:tbl><w:tr><w:tc>"+p("Model")+"</w:tc><w:tc>"+p("F1")+"</w:tc></w:tr><w:tr><w:tc>"+p("Small")+"</w:tc><w:tc>"+p("0.99")+"</w:tc></w:tr></w:tbl>"
      +picture("p1")+p("Figure 1. Scores")+picture("p2")+picture("gone")+'<w:p><w:r><w:drawing><c:chart r:id="c1"/></w:drawing></w:r></w:p>')


def word(body=BODY,extra=None,pictures=(png(),png(shade=200))):
    rels="".join(f'<Relationship Id="{i}" Target="{t}" Type="x"/>' for i,t in (("p1","media/a.png"),("p2","media/b.png"),("c1","charts/c.xml")))
    rels+='<Relationship Id="gone" Target="https://tracker.example/x.png" TargetMode="External" Type="x"/>'
    parts={"word/document.xml":f"<w:document {SPACES}><w:body>{body}</w:body></w:document>",
           "word/_rels/document.xml.rels":f"<Relationships>{rels}</Relationships>",
           "word/styles.xml":f'<w:styles {W}><w:style w:styleId="H1"><w:name w:val="heading 1"/></w:style></w:styles>',
           "word/footnotes.xml":f'<w:footnotes {W}><w:footnote w:id="0">{p("line")}</w:footnote><w:footnote w:id="2">{p("Only public clips")}</w:footnote></w:footnotes>',
           "word/charts/c.xml":f"<c:chartSpace {SPACES}><c:ser><c:tx><c:v>Loss</c:v></c:tx><c:cat><c:v>1</c:v><c:v>2</c:v></c:cat><c:val><c:v>0.5</c:v><c:v>0.2</c:v></c:val></c:ser></c:chartSpace>",
           "word/media/a.png":pictures[0],"word/media/b.png":pictures[1],**(extra or {})}
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:
        for name,data in parts.items():
            z.writestr(name,data)
    return out.getvalue()


def test_a_word_file_keeps_text_tables_equations_notes_and_figures_in_order(tmp_path):
    file=tmp_path/"paper.docx"
    file.write_bytes(word())
    text,pictures=documents.load(file)
    assert text.startswith("# Methods\n\nWe test new clips[footnote 2]")
    assert "$y=(a)/(sqrt(b))x^{12}$" in text
    assert "| Model | F1 |\n| --- | --- |\n| Small | 0.99 |" in text
    assert text.index("[Picture 1 of this file]")<text.index("Figure 1. Scores")<text.index("[Picture 2 of this file]")
    assert "Loss: 1=0.5, 2=0.2" in text and text.endswith("[footnote 2] Only public clips")
    assert [d for _,d in pictures]==[png(),png(shade=200)] and "tracker" not in text


@pytest.mark.parametrize("data",[b"not a zip",word(extra={"word/document.xml":'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'}),word(extra={"word/document.xml":"<broken"})])
def test_damaged_or_tricky_files_are_refused_in_plain_words(tmp_path,data):
    (tmp_path/"x.docx").write_bytes(data)
    with pytest.raises(documents.Unreadable):
        documents.load(tmp_path/"x.docx")


def test_unpacked_size_is_bounded(tmp_path,monkeypatch):
    monkeypatch.setattr(documents,"PART_BYTES",1000)
    (tmp_path/"x.docx").write_bytes(word(extra={"word/document.xml":" "*5000}))
    with pytest.raises(documents.Unreadable):
        documents.load(tmp_path/"x.docx")


def test_pictures_are_made_to_fit_and_broken_ones_left_out():
    bmp=b"BM"+struct.pack("<IHHI",58,0,0,54)+struct.pack("<IiiHHIIiiII",40,1,1,1,24,0,4,0,0,0,0)+b"\1\2\3\0"
    shown=documents.viewable([("small",png()),("wide",png(documents.SIDE*2,10)),("bitmap",bmp),("broken",b"\x89PNG nothing")])
    assert [(s["label"],documents.measure(s["data"])) for s in shown]==[
        ("small",("image/png",4,3)),("wide",("image/png",documents.SIDE,5)),("bitmap",("image/png",1,1))]
    assert len(documents.viewable([("x",png())]*30))==documents.AT_ONCE


def test_long_files_share_the_room_and_say_where_they_were_cut(tmp_path):
    m=manifest("fixture-demo")
    (tmp_path/"long.md").write_text("a"*900)
    (tmp_path/"short.md").write_text("b"*100)
    long,short=workspace.attach(m,tmp_path,["long.md","short.md"],600)
    assert short["text"]=="b"*100 and not short["limited"]
    assert long["limited"] and long["text"].startswith("a"*500+"\n\n[Cut here") and "500 of 900" in long["text"]


def add(room,name,data,code=200):
    answer=room.client.post("/attach",params=dict(project_id="fixture-demo",name=name),content=data)
    assert answer.status_code==code,answer.text
    return answer.json()


def test_files_from_the_computer_are_copied_and_never_replace_anything(room,tmp_path):
    folder=tmp_path/"Projects/fixture-demo"
    assert add(room,"draft 2.docx",word())["path"]=="attachments/draft 2.docx"
    assert add(room,"draft 2.docx",word())["path"]=="attachments/draft 2.docx"
    assert add(room,"draft 2.docx",word(p("Other")))["path"]=="attachments/draft 2 (2).docx"
    assert add(room,"../../evil\\up.md",b"hello")["path"]=="attachments/evil up.md"
    for name,data,code in (("tool.exe",b"MZ",422),("paper.pdf",b"%PDF",422),("old.doc",b"x",422),("empty.md",b"",422),("fake.png",b"no",422),("bad.docx",b"no",422),
                           ("credentials.md",b"x",403),("CON.md",b"x",422)):
        add(room,name,data,code)
    assert sorted(f.name for f in (folder/"attachments").iterdir())==["draft 2 (2).docx","draft 2.docx","evil up.md"]
    assert room.client.post("/attach",params=dict(project_id="fixture-demo",name="a.md"),content=b"x",headers={"Authorization":"Bearer no"}).status_code==401
    shown=room.call("file_preview",path="attachments/draft 2.docx")
    assert "We test new clips" in shown["text"]


@pytest.fixture
def pictures(monkeypatch):
    """What each call would show, taken where the pictures meet the transport."""
    seen=[]
    scripted=providers.Transport.__call__
    def call(self,args,data,event):
        seen.append((self.req.provider,self.req.task,[d for _,d in self.images]))
        return scripted(self,args,data,event)
    monkeypatch.setattr(providers.Transport,"__call__",call)
    return seen


@pytest.fixture
def seen(room,pictures):
    return pictures


def test_everyone_in_the_room_reads_the_paper_and_sees_its_figures(room,seen):
    room.script=lambda me,prompt,n:f"{me} {n}\nNEXT: "+("owner" if n>2 else "")
    path=add(room,"paper.docx",word(BODY+p("long "*7000)))["path"]
    ended(room,room.say("Review this paper",attachments=[path]))
    assert {s[0] for s in seen}=={"claude","codex","agy"} and all(s[2]==[png(),png(shade=200)] for s in seen)
    for req,prompt,_ in room.prompts:
        assert prompt["attached_files"][path].count("long")==7000
        assert prompt["pictures"]["order"]==[f"1: {path}, picture 1",f"2: {path}, picture 2"]
    # The chat remembers the file. Nothing has to be attached again.
    ended(room,room.say("And the second figure?"))
    assert seen[-1][2]==[png(),png(shade=200)]
    assert not any("iVBOR" in str(e["data"]) or "PNG" in str(e["data"]) for r in room.ctl.store.summary() for e in room.ctl.store.events(r["id"]))


DETAILS="1: a bar chart. Small reaches 0.91."


def test_a_model_that_cannot_open_pictures_gets_them_described_by_one_that_can(room,seen):
    path=add(room,"paper.docx",word())["path"]
    room.opens=False        # Gemini answers, but nothing shows that it looked at the pictures.
    room.script=lambda me,prompt,n:DETAILS if prompt["assignment"]["id"]=="room-pictures" else f"{me} {n}\nNEXT: "+("Gemini" if n<8 else "owner")
    ended(room,room.say("What do the figures show?",attachments=[path]))
    gemini=[(s[1],s[2],q[1]) for s,q in zip(seen,room.prompts) if s[0]=="agy"]
    assert len(gemini[0][1])==2 and len(gemini)>2 and not any(g[1] for g in gemini[1:])     # Tried once, then told in words.
    assert all(g[2]["pictures"]["descriptions"]==DETAILS and "Claude looked" in g[2]["pictures"]["note"] for g in gemini[1:])
    writers=[(s,q[1]) for s,q in zip(seen,room.prompts) if s[1]=="room-pictures"]
    assert len(writers)==1 and writers[0][0][0]=="claude" and len(writers[0][0][2])==2 and "[Picture 1" in str(writers[0][1]["attached_files"])
    assert sum("full description by Claude" in m["text"] for m in room.messages())==1
    # Everyone else still sees the pictures. The next stretch uses the same description.
    assert all(len(s[2])==2 for s in seen if s[0]!="agy")
    ended(room,room.say("Gemini, anything odd?"))
    assert sum(s[1]=="room-pictures" for s in seen)==1
    # The words in the chat come only from answers that count.
    assert len([m for m in room.messages() if m["role"]=="room_message" and m["speaker"]=="agy"])==len([g for g in gemini if not g[1]])+1


def test_without_a_describer_the_model_says_what_it_cannot_see(room,seen):
    path=add(room,"figure.png",png())["path"]
    def script(me,prompt,n):
        if prompt["assignment"]["id"]=="room-pictures" or me=="Gemini" and "order" in prompt.get("pictures",{}):
            return OSError()
        return f"{me}\nNEXT: owner"
    room.script=script
    ended(room,room.say("Gemini, what is in this figure?",attachments=[path]))
    last=[q[1] for s,q in zip(seen,room.prompts) if s[0]=="agy" and s[1]=="room-gemini"][-1]
    assert "cannot be shown" in last["pictures"]["note"] and "attached_files" not in last
    assert any("answered without them" in m["text"] for m in room.messages())


def test_a_helper_opens_project_files_and_their_pictures(room,seen,tmp_path):
    (tmp_path/"Projects/fixture-demo/study.docx").write_bytes(word())
    def script(me,prompt,n):
        if prompt["assignment"]["id"].startswith("room-help"):
            return "It shows scores." if "looked_up" in prompt else '{"look":[{"read":"study.docx"}]}'
        return "Interesting." if "your_helpers_found" in prompt else "Let me check.\nHELP think: What does figure 1 in study.docx show?"
    room.script=script
    rid=room.say("ChatGPT, look at the study")
    ended(room,rid)
    calls=[(s[2],q[1]) for s,q in zip(seen,room.prompts) if s[1]=="room-help-1"]
    assert calls[0][0]==[] and calls[1][0]==[png(),png(shade=200)]
    assert "We test new clips" in str(calls[1][1]["looked_up"]) and calls[1][1]["pictures"]["order"][0]=="1: study.docx, picture 1"
    assert all(not s[2] for s in seen if not s[1].startswith("room-help"))


def test_a_goal_and_a_short_answer_get_the_file_too(room,pictures,tmp_path):
    path=add(room,"paper.docx",word())["path"]
    prompts=[]
    ask=Runtime.ask_once
    def record(self,req,prompt,*a,**k):
        prompts.append(prompt)
        return ask(self,req,prompt,*a,**k)
    Runtime.ask_once=record
    try:
        room.call("chat",conversation=room.cid,message="What does it test?",attachments=[path])
    finally:
        Runtime.ask_once=ask
    assert "We test new clips" in prompts[0] and "attached_pictures" in prompts[0] and pictures[0][2]==[png(),png(shade=200)]
    from test_controller import wait
    import time
    goal=room.call("goal",conversation=room.call("new_conversation",title="Goal")["id"],message="Summarize the attached paper",attachments=[path])["run"]
    for _ in range(1000):
        if len(pictures)>1:
            break
        time.sleep(.02)
    room.call("control",run=goal,action="cancel")
    wait(room.ctl,goal,20)
    assert pictures[-1][1]!="coordinator" and pictures[-1][2]==[png(),png(shade=200)]


def test_word_files_can_be_read_but_never_edited(tmp_path):
    m=manifest("fixture-demo")
    (tmp_path/"study.docx").write_bytes(word())
    view=project_view.View(tmp_path,m)
    assert project_view.search(view,"new clips")["hits"][0]["path"]=="study.docx"
    assert "complete" not in project_view.read(view,"study.docx")
    from workspace_ai.implementation import Refused, target
    with pytest.raises(Refused):
        target(tmp_path,m,"study.docx")


def pdf(pages,extra=""):
    """A small PDF. A page is its text, or None for a drawing without any text."""
    out,places=io.BytesIO(),[]
    out.write(b"%PDF-1.4\n")
    def write(body):
        places.append(out.tell())
        out.write(f"{len(places)} 0 obj\n".encode()+body+b"\nendobj\n")
    kids=" ".join(f"{4+2*i} 0 R" for i in range(len(pages)))
    write(b"<</Type/Catalog/Pages 2 0 R>>")
    write(f"<</Type/Pages/Count {len(pages)}/Kids[{kids}]>>".encode())
    write(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    for i,text in enumerate(pages):
        draw="0 0 1 rg 20 20 100 60 re f" if text is None else "BT /F1 10 Tf 20 170 Td 12 TL "+" ".join(f"({line}) Tj T*" for line in text.split("\n"))+" ET"
        write(f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents {5+2*i} 0 R/Resources<</Font<</F1 3 0 R>>>>>>".encode())
        write(f"<</Length {len(draw)}>>stream\n{draw}\nendstream".encode())
    at=out.tell()
    out.write(f"xref\n0 {len(places)+1}\n0000000000 65535 f \n".encode()+b"".join(f"{p:010} 00000 n \n".encode() for p in places))
    out.write(f"trailer<</Size {len(places)+1}/Root 1 0 R{extra}>>\nstartxref\n{at}\n%%EOF".encode())
    return out.getvalue()


LONG="\n".join(["The detector was tested on clips that nobody had heard."]*4)


def test_a_pdf_gives_its_text_and_the_pages_with_figures(tmp_path):
    file=tmp_path/"paper.pdf"
    file.write_bytes(pdf([LONG,LONG+"\nFigure 1. Scores",None,LONG]))
    text,pictures=documents.load(file)
    assert text.count("tested on clips")==12
    assert "[Page 2] [Picture 1 of this file shows this page]" in text and "[Page 3] [Picture 2" in text and "[Page 4]\n" in text
    assert len(pictures)==2 and all(documents.measure(data)[0]=="image/png" for _,data in pictures)
    assert pictures[0][1]!=pictures[1][1] and documents.load(file,pictures=False)[1]==[(".png",b"")]*2
    view=project_view.View(tmp_path,manifest("fixture-demo"))
    assert project_view.search(view,"nobody had heard")["hits"][0]["path"]=="paper.pdf"


def test_a_long_scan_shows_the_first_pages_and_says_so(tmp_path,monkeypatch):
    monkeypatch.setattr(documents,"AT_ONCE",2)
    (tmp_path/"scan.pdf").write_bytes(pdf([None]*4))
    text,pictures=documents.load(tmp_path/"scan.pdf",pictures=False)
    assert text.startswith("[4 pages have figures or are scans. 2 of them") and len(pictures)==2


def test_everyone_gets_the_pdf(room,seen):
    room.script=lambda me,prompt,n:f"{me} {n}\nNEXT: owner"
    path=add(room,"paper.pdf",pdf([LONG,LONG+"\nFigure 1. Scores"]))["path"]
    ended(room,room.say("Review this",attachments=[path]))
    assert {s[0] for s in seen}=={"claude","codex","agy"} and all(len(s[2])==1 for s in seen)
    assert "nobody had heard" in room.prompts[0][1]["attached_files"][path] and room.prompts[0][1]["pictures"]["order"]==[f"1: {path}, picture 1"]


def test_goals_prefer_models_that_surely_see(room):
    from workspace_ai.control import Stop
    from workspace_ai.graph import Task
    ended(room,room.say("Hi"))
    run=room.ctl.store.summary()[0]["id"]
    rt=Runtime(room.ctl.store,room.ctl.policy,run,room.ctl.store.run(run)[0],Stop())
    task=Task(id="collect",role="worker",capability="general",complexity=1,objective="Look")
    only=[c for c in rt.candidates() if c.provider=="agy"]
    rt.files=[dict(path="a.png",pictures=1)]
    assert rt.choose(task,rt.candidates()).provider!="agy" and rt.choose(task,only).provider=="agy"
