"""Bounded, user-DPAPI protected failure samples. No general-purpose payload logging."""
import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path

VERSION = "workspace-response/4"
MAX_FILES = 32
MAX_BYTES = 2 * 1024 * 1024
MAX_AGE = 7 * 86400
_lock = threading.Lock()
FIELDS = set(("tasks id role needs capability objective required_tools complexity context_chars "
              "required_terms require_memory require_evidence require_verified_inputs task deliverable "
              "artifacts evidence links sources next_actions memory confidence content entities scope "
              "name knowledge_type kind references sensitive assessments verdict reason answer lookup tool "
              "checks excerpt evaluation handoff").split())


class Fault(ValueError):
    def __init__(self, stage, code, rule, path="$", expected=None, actual=None, retry=False):
        self.info = dict(stage=stage, code=code, path=path, rule=rule, expected=expected, actual=actual)
        self.retry = retry
        super().__init__(f"{stage}/{code} {path}: {rule}" +
                         (f" (expected {expected}, received {actual})" if expected else ""))


def digest(text):
    return hashlib.sha256(text.encode("utf8", "surrogatepass")).hexdigest()


def parse(text,*,native=False):
    if not isinstance(text, str) or not text.strip():
        raise Fault("content","missing_content","Expected a nonempty final response")
    body=text.strip().removeprefix("\ufeff").strip()
    fenced=re.fullmatch(r"\x60{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n\x60{3}",body,re.I|re.S)
    if fenced and not native:
        body=fenced[1].strip()

    def pairs(items):
        result={}
        for name,value in items:
            if name in result:
                raise Fault("json","duplicate_key","Supply each JSON key once",retry=True)
            result[name]=value
        return result

    def reject(_):
        raise Fault("json","invalid_json","Use finite JSON numbers",retry=True)
    try:
        value=json.loads(body,object_pairs_hook=pairs,parse_constant=reject)
        json.dumps(value,ensure_ascii=False,allow_nan=False).encode()
        return value
    except Fault:
        raise
    except json.JSONDecodeError as exc:
        raise Fault("json","invalid_json",f"{exc.msg} at line {exc.lineno}, column {exc.colno}. "
                    "Return a single complete JSON value with no commentary.",retry=True) from None
    except (RecursionError,UnicodeError,ValueError):
        raise Fault("json","invalid_json","Unsupported depth, encoding or number") from None


def schema_error(exc,index=None):
    err=exc.errors(include_input=True,include_url=False,include_context=False)[0]
    loc=err["loc"]
    path="$" if index is None else f"$.tasks[{index}]"
    for key in loc:
        path+=f"[{key}]" if isinstance(key,int) else "."+(key if key in FIELDS else "<key>")
    t=err["type"]
    actual=type(err["input"]).__name__
    expected={"string_type":"string","int_type":"integer","list_type":"array","dict_type":"object",
              "model_type":"object","bool_type":"boolean","float_type":"number"}.get(t)
    code="incorrect_field_type" if expected else "unsupported_field_value"
    if t=="missing":
        code="missing_deliverable" if loc and loc[-1]=="deliverable" else "missing_required_field"
        actual="absent"
        expected={"id":"slug","role":"slug","objective":"string","capability":"slug",
                  "assessments":"object","deliverable":"string"}.get(loc[-1],"required field")
    elif loc and loc[-1] in ("id","task"):
        code="invalid_task_identity"
    elif loc and loc[-1]=="deliverable" and t=="string_too_short":
        code="missing_deliverable"
    rule={"extra_forbidden":"Remove the unsupported field",
          "string_pattern_mismatch":"Use lower-case slug syntax",
          "literal_error":"Use a permitted literal from the role contract"}.get(t,t)
    if loc and loc[-1]=="complexity":
        expected="integer 1..3"
    return Fault("schema",code,rule,path,expected,actual,retry=True)


def tokens(provider,usage):
    u=usage or {}
    def count(key):
        n=u.get(key)
        return n if type(n) is int and n>=0 else None
    total=uncached=read=created=None
    if provider=="claude":
        uncached=count("input_tokens")
        read=count("cache_read_input_tokens")
        created=count("cache_creation_input_tokens")
        if None not in (uncached,read,created):
            total=uncached+read+created
    elif provider=="codex":
        total=count("input_tokens")
        read=count("cached_input_tokens")
        if total is not None and read is not None and read<=total:
            uncached=total-read
    return dict(input_total=total,uncached=uncached,cache_read=read,cache_creation=created,
                output=count("output_tokens"),quota_percent=None)


def plain_count(provider,usage):
    """Tokens in the owner's terms: newly read, written, and reused text the model had already read.

    Antigravity reports cached text beside its input, so its total equals input plus output.
    """
    known=tokens(provider,usage)
    number=lambda value: value if type(value) is int and value>=0 else 0
    if provider=="agy":
        read,reused=(usage or {}).get("input_tokens"),(usage or {}).get("cache_read_tokens")
        read=read if type(read) is int and read>=0 else None
    else:
        read,reused=known["uncached"],known["cache_read"]
        if read is not None:
            read+=number(known["cache_creation"])
    if None in (read,known["output"]):
        return None
    return dict(read=read,written=known["output"],reused=number(reused))


# Pseudonymize arbitrary text even in malformed bodies. Preserve structural punctuation,
# safe schema terms and repeated symbolic relationships, never free prose or identifiers.
def sanitize(raw):
    symbols={}
    def mask(m):
        word=m[0]
        if word in FIELDS or word in {"true","false","null","json","worker","synthesizer","general",
                "reviewer","verification","researcher","planner","collector","integrator","corrector",
                "supported","contradicted","insufficient","project","task","observation","hypothesis"}:
            return word
        if word.isascii() and word.isdecimal():
            return word if word in {"0","1","2","3"} else "9"
        return symbols.setdefault(word,"x"+str(len(symbols)))
    return re.sub(r'[^\s{}\[\],:"\x60]+',mask,raw[:16384])[:24576]


def folder(home):
    from .config import checked_path
    import win32security as ws
    import win32api, win32con
    dest=checked_path(Path(home),"response-diagnostics")
    import win32file,pywintypes
    token=ws.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY)
    user=ws.GetTokenInformation(token,ws.TokenUser)[0]
    sid=ws.ConvertSidToStringSid(user)
    if not dest.exists():
        attrs=pywintypes.SECURITY_ATTRIBUTES()
        attrs.SECURITY_DESCRIPTOR=ws.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)",ws.SDDL_REVISION_1)
        win32file.CreateDirectory(str(dest),attrs)
    dacl=ws.GetFileSecurity(str(dest),ws.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
    allowed={ws.ConvertSidToStringSid(user),"S-1-5-18","S-1-5-32-544"}
    if dacl is None:
        raise PermissionError
    for n in range(dacl.GetAceCount()):
        ace=dacl.GetAce(n)
        if ace[0][0]!=ws.ACCESS_ALLOWED_ACE_TYPE or ws.ConvertSidToStringSid(ace[-1]) not in allowed:
            raise PermissionError("Unexpected diagnostic ACL")
    return dest


def purge(dest,needed=0):
    files=[]
    for p in dest.glob("*.dpapi"):
        if not re.fullmatch(r"[0-9a-f]{32}\.dpapi",p.name) or p.is_symlink() or not p.is_file():
            continue
        st=p.stat()
        files.append((st.st_mtime,st.st_size,p))
    used=needed
    count=int(needed>0)
    for ts,size,path in sorted(files,reverse=True):
        if time.time()-ts>MAX_AGE or count>=MAX_FILES or used+size>MAX_BYTES:
            path.unlink()
        else:
            count+=1
            used+=size


def expire(home):
    if (Path(home)/"response-diagnostics").exists():
        with _lock:
            purge(folder(home))


def save(home,meta,trace,info):
    import win32crypt
    raw=trace.get("content","")
    data={k:meta.get(k) for k in ("project","run","task","role","attempt","iteration","provider","requested_model")}
    masked=sanitize(raw)
    data.update(contract=VERSION,created=time.time(),untrusted=True,diagnostic=info,
                prompt_sha256=trace.get("prompt_sha256"),native=trace.get("native",[]),
                extracted_sha256=digest(raw) if raw else None,chars=len(raw),
                sanitized=masked,limited=len(raw)>16384 or len(masked)>=24576)
    blob=win32crypt.CryptProtectData(json.dumps(data).encode(),None,None,None,None,1)
    if len(blob)>MAX_BYTES:
        raise ValueError("Oversize record")
    with _lock:
        dest=folder(home)
        purge(dest,len(blob))
        ref=uuid.uuid4().hex
        with (dest/(ref+".dpapi")).open("xb") as out:
            out.write(blob)
        return ref
