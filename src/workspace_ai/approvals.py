"""Host-only approval evidence. No grant is loaded from a project or model output."""
import json
import math
import time
import uuid
import win32crypt
from .steps import digest, encode, quota

TERMS = ("personal subscription, included models only, no paid credits or overages, "
         "no auto-purchase, API fallback, paid speed modes or unmanaged hooks, "
         "reviewed native permissions. Revoke immediately upon change.")


class QuotaUnavailable(PermissionError):
    """Allowance is insufficient or stale; no new dispatch is permitted."""


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS owner_evidence(
        seq INTEGER PRIMARY KEY, subject TEXT NOT NULL, sealed BLOB NOT NULL)""")


def latest(db,key):
    row=db.execute("SELECT sealed FROM owner_evidence WHERE subject=? ORDER BY seq DESC LIMIT 1",
                   (key,)).fetchone()
    if not row:
        return {}
    value=json.loads(win32crypt.CryptUnprotectData(row[0],None,None,None,1)[1])
    if value["subject"]!=key:
        raise PermissionError("Mismatched authorization evidence")
    return value


def append(db,key,scope,minutes,source,*,permanent=False):
    now=time.time()
    value=dict(subject=key,scope=scope,issued=now,expires=OPEN_END if permanent else now+60*minutes,source=source,
               id=uuid.uuid4().hex)
    blob=win32crypt.CryptProtectData(encode(value).encode(),None,None,None,None,1)
    db.execute("INSERT INTO owner_evidence(subject,sealed) VALUES(?,?)",(key,blob))
    return value


def revoke(ledger,key):
    with ledger.transaction() as db:
        setup(db)
        if not latest(db,key):
            raise KeyError("Unknown approval")
        append(db,key,None,0,"owner-revoked")
        append(db,"revoked/"+key,None,0,"owner-revoked")


def binding(info):
    if (not info.get("signed_in") or not info.get("account") or not info.get("version")
            or info.get("included_usage_only") is False):
        raise PermissionError("Account, version or spending boundary unavailable")
    return digest([info["account"],info["version"],TERMS])


def observation(ledger,provider,info,remaining,valid_until,source,ttl=900):
    now=time.time()
    if (not math.isfinite(remaining) or not 0<=remaining<=100 or
            not math.isfinite(valid_until) or valid_until<=now or not 0<ttl<=900):
        raise ValueError("Invalid allowance observation")
    scope=dict(account=binding(info),remaining=remaining,until=valid_until)
    with ledger.transaction() as db:
        setup(db)
        append(db,"quota/"+provider,scope,min(ttl,valid_until-now)/60,source)
        if source=="native-status":
            from .strategy import observe
            observe(db,provider,scope["account"],remaining,valid_until,now)


def check_quota(db,p,identity,heavy=False):
    row=latest(db,"quota/"+p)
    data=row.get("scope") or {}
    now=time.time()
    operator=quota(db,p,heavy)
    if (not row or not row["issued"]<=now<row["expires"] or data.get("account")!=identity
            or data["until"]<=now or data["remaining"]<=0
            or heavy and data["remaining"]<=operator.get("threshold",10)
            or operator["hold"]):
        raise QuotaUnavailable("Missing, stale or insufficient allowance for "+p)
    return row


# A finite deadline for existing timeout arithmetic. Durable consent itself has no deadline.
OPEN_END = 253402300799


def durable_scope(db,grant):
    key="restore/"+grant.project
    marker=latest(db,key)
    record=marker.get("scope")
    scope=record.get("required") if isinstance(record,dict) else None
    if (not isinstance(scope,dict) or marker["source"]!="owner-dashboard"
            or scope.get("project/"+grant.project)!=digest(grant.model_dump())):
        return None
    for subject,value in scope.items():
        if latest(db,subject).get("scope")!=value or latest(db,"revoked/"+subject).get("id")!=record["revocations"].get(subject):
            return None
    return scope


class Approval:
    def __init__(self,ledger,grant,observations,*,native_claude=False):
        # Specialized terminal releases retain their separate evidence contract.
        self.durable=native_claude and getattr(grant,"until_revoked",False) and grant.remember_access
        self.native_claude=native_claude
        self.ledger=ledger
        self.grant=grant
        self.ids={}
        self.accounts={}
        self.required={"project/"+grant.project:digest(grant.model_dump())}
        for route in grant.routes:
            p=route.provider
            info=observations[p]
            account=binding(info)
            self.accounts[p]=account
            if (p!="claude" or native_claude) and route.model not in info["models"]:
                raise PermissionError("Model no longer available")
            if (p=="codex" or p=="claude" and native_claude) and not set(route.efforts) <= set(info.get("efforts",{}).get(route.model, [])):
                raise PermissionError("Requested effort no longer available")
            self.required["subscription/"+p]=account
            self.required["model/"+p+"/"+route.model]=account
            if route.model in info.get("owner_models",[]):
                self.required["owner-model/"+p+"/"+route.model]=account
        with ledger.transaction() as db:
            setup(db)

    def missing(self,db):
        if self.durable:
            if durable_scope(db,self.grant)==self.required:
                return {}
            return dict(self.required)
        now=time.time()
        return {key:scope for key,scope in self.required.items()
                if not ((row:=latest(db,key)) and row["scope"]==scope and row["issued"]<=now<row["expires"])}

    def authorize(self,confirm,source="owner-terminal"):
        with self.ledger.transaction() as db:
            if self.durable and source!="owner-dashboard":
                raise PermissionError("Dashboard consent required")
            pending=self.missing(db)
            before={key:latest(db,key).get("id") for key in self.required}
        if pending and confirm(tuple(pending)) is not True:
            raise PermissionError("Owner evidence missing")
        with self.ledger.transaction() as db:
            if before!={key:latest(db,key).get("id") for key in self.required} or self.missing(db)!=pending:
                raise PermissionError("Evidence changed during review")
            for key,scope in pending.items():
                if self.durable and not key.startswith("project/") and latest(db,key).get("scope")==scope:
                    continue
                minutes=self.grant.minutes if key.startswith("project/") else self.grant.evidence_minutes
                append(db,key,scope,minutes,source)
            if self.durable:
                key="restore/"+self.grant.project
                if pending:
                    revocations={k:latest(db,"revoked/"+k).get("id") for k in self.required}
                    append(db,key,dict(required=self.required,revocations=revocations),0,source,permanent=True)
                self.ids={key:latest(db,key)["id"]}
                self.expires=OPEN_END
            else:
                self.ids={key:latest(db,key)["id"] for key in self.required}
                self.expires=min(latest(db,key)["expires"] for key in self.required)

    def check(self,db,provider=None,heavy=False):
        if not self.ids or self.missing(db) or any(latest(db,k)["id"]!=v for k,v in self.ids.items()):
            raise PermissionError("Expired, changed or revoked approval")
        if provider:
            row=check_quota(db,provider,self.accounts[provider],heavy)
            if provider=="claude" and self.native_claude and row["source"]!="native-status":
                raise QuotaUnavailable("Native Claude allowance required")
            return row

    def active(self):
        try:
            with self.ledger.transaction() as db:
                self.check(db)
            return True
        except PermissionError:
            return False


def main():
    import argparse
    from .providers import STATE,inspect_provider
    from .state import Ledger
    parser=argparse.ArgumentParser(description="Local owner evidence. No provider inference.")
    actions=parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--status",action="store_true")
    actions.add_argument("--revoke",metavar="SUBJECT")
    actions.add_argument("--claude-remaining",type=float,metavar="PERCENT")
    args=parser.parse_args()
    ledger=Ledger(STATE/"databases/operations.sqlite")
    if args.revoke:
        revoke(ledger,args.revoke)
    elif args.claude_remaining is not None:
        info=inspect_provider("claude",binding=True)
        observation(ledger,"claude",info,args.claude_remaining,time.time()+900,"owner-current-window")
    else:
        from datetime import datetime,timezone
        with ledger.transaction() as db:
            setup(db)
            for key, in db.execute("SELECT DISTINCT subject FROM owner_evidence ORDER BY subject"):
                row=latest(db,key)
                print(key,row["source"],datetime.fromtimestamp(row["issued"],timezone.utc),
                      "expires",datetime.fromtimestamp(row["expires"],timezone.utc),
                      (row["scope"] or {}).get("remaining","") if key.startswith("quota/") else "")


if __name__=="__main__":
    main()
