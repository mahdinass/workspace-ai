"""Explicitly granted scopes only. Hindsight owns vectors, links and bank persistence."""
import hashlib
import json
import subprocess
import os
from .providers import STATE,environment
from .context import MemoryItem, context
from .tools import lease


def bank(m,scope,task):
    names={"project":[m.project.id],"domain":[m.project.domain],"global":[],
           "task":[m.project.id,task],"learning":[m.project.id,m.project.domain]}
    if scope=="task" and not task:
        raise ValueError("Missing task")
    return scope+"-"+hashlib.sha256(json.dumps(names[scope]).encode()).hexdigest()[:32]


import threading
_worker_lock=threading.Lock()


def local(op,storage,text,*,rehearsal=False):
    with _worker_lock,lease(STATE/"memory.lock"):
        data=json.dumps(dict(op=op,bank=storage,text=text),ensure_ascii=False).encode()
        if len(data)>60000:
            raise ValueError("Memory request too large")
        result=subprocess.run([STATE/"environments/memory/Scripts/python.exe","-I",
                               Path(__file__).resolve().parents[2]/"scripts/semantic.py","rehearsal" if rehearsal else "local"],
                              input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                              env=environment(),cwd=STATE,timeout=120,check=True)
        return json.loads(result.stdout)


class Memory:
    def __init__(self,m,grants,driver=local):
        self.m=m
        allowed={"project":m.memory.project_scope,"task":m.memory.project_scope,
                 "domain":m.memory.domain_scope,"global":m.memory.global_scope,
                 "learning":m.memory.project_scope}
        self.scopes={s for s in grants if allowed.get(s)}
        self.driver=driver

    def retain(self,item,*,approved=False,promotion=False):
        record=MemoryItem.model_validate(item)
        if not approved or record.scope not in self.scopes or record.project!=self.m.project.id:
            raise PermissionError
        if record.domain!=self.m.project.domain or record.validity!="active":
            raise PermissionError
        if record.scope in ("domain","global") and (not promotion or record.status!="verified"):
            raise PermissionError
        return self.driver("retain",bank(self.m,record.scope,record.task),record.model_dump_json())

    def search(self,query,task=None,conditions=(),*,relevant=None):
        if not query.strip() or len(query)>2048:
            raise ValueError("Invalid search")
        ranked=[]
        for scope in sorted(self.scopes):
            if scope=="task" and not task:
                continue
            rows=self.driver("recall",bank(self.m,scope,task),query)
            for pos,row in enumerate(rows):
                try:
                    item=MemoryItem.model_validate_json(row)
                except ValueError:
                    continue
                if item.scope==scope and (relevant is None or relevant(item)):
                    ranked.append((pos,item))
        ordered=[item for _,item in sorted(ranked,key=lambda pair:pair[0])]
        selected=context(self.m,task,query,ordered,grants=self.scopes,
                         conditions=conditions,semantic=True)
        return [x.model_dump(mode="json") for x in selected]
