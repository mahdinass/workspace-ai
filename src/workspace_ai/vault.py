"""Keys and sign-ins of plugins. Windows encrypts them for this Windows account, outside every project.

Only the owner puts something in, through the dashboard. Nothing here is logged, shown again or sent to a model.
"""
import json
import re
import threading
import time
import uuid

from .providers import STATE

HOME=STATE/"keys"
LOCK=threading.RLock()


def place(ref):
    if not re.fullmatch("[0-9a-f]{32}",ref):
        raise ValueError
    return HOME/(ref+".bin")


def write(ref,value):
    import win32crypt
    path=place(ref)
    path.parent.mkdir(parents=True,exist_ok=True)
    spare=path.with_suffix("."+uuid.uuid4().hex)
    spare.write_bytes(win32crypt.CryptProtectData(json.dumps(value).encode(),"Workspace AI",None,None,None,1))
    spare.replace(path)


def read(ref):
    import win32crypt
    path=place(ref)
    if not path.exists():
        return {}
    try:
        return json.loads(win32crypt.CryptUnprotectData(path.read_bytes(),None,None,None,1)[1])
    except Exception:
        return {}       # Written by another Windows account or damaged. The owner connects the plugin again.


def keep(keys):
    ref=uuid.uuid4().hex
    with LOCK:
        write(ref,dict(keys=keys,signin={}))
    return ref


def keys(plugin):
    return read(plugin["vault"]).get("keys",{}) if plugin.get("vault") else {}


def drop(ref):
    with LOCK:
        place(ref).unlink(missing_ok=True)


def hide(plugin,text):
    """A plugin could repeat its own key. Agents never see it."""
    for value in keys(plugin).values():
        bare=re.sub(r"(?i)^(?:bearer|basic|token) ","",value)
        for form in sorted({value,json.dumps(value)[1:-1],bare,json.dumps(bare)[1:-1]},key=len,reverse=True):
            if len(form)>3:
                text=text.replace(form,"[removed]")
    return text


class SignIn:
    """What the sign-in library needs to keep, in the shape it asks for."""
    def __init__(self,ref):
        self.ref=ref

    async def get(self,key):
        with LOCK:
            value,until=read(self.ref).get("signin",{}).get(str(key),(None,None))
        return value if until is None or time.time()<until else None

    async def compare_and_set(self,key,expected,value,ttl):
        with LOCK:
            if await self.get(key)!=expected:
                return False
            body=read(self.ref) or dict(keys={},signin={})
            if value is None:
                body["signin"].pop(str(key),None)
            else:
                body["signin"][str(key)]=(value,time.time()+ttl if ttl else None)
            write(self.ref,body)
            return True
