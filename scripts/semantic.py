"""One bounded offline Hindsight request per isolated worker."""
import sys,os,logging,json,asyncio,hashlib,traceback
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import database as db
logging.disable(logging.CRITICAL)
os.environ.clear()
os.environ.update(db.BASE, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
    HINDSIGHT_API_VECTOR_INDEX_MIN_ROWS="10000",HINDSIGHT_API_LLM_PROVIDER="none",
    HINDSIGHT_API_WORKER_ENABLED="false", HINDSIGHT_API_RUN_MIGRATIONS_ON_STARTUP="false",
    HINDSIGHT_API_OTEL_TRACES_ENABLED="false",TOKENIZERS_PARALLELISM="false")

def guard(name,args):
    if name in ("subprocess.Popen","os.system") or (name=="socket.connect" and args[1][0]!="127.0.0.1"):
        raise PermissionError("Local memory only")

from hindsight_api.engine.memory_engine import MemoryEngine,OperationValidationError
from hindsight_api.models import RequestContext
from encoders import Semantic,Rerank


def expand(port, bank, hits, limit=12):
    """Read-only one-hop expansion of the pinned Hindsight 1.3.3 graph."""
    if not hits:
        return []
    with db.closing(db.connect(db.APP,port=port)) as c,c.cursor() as cur:
        cur.execute("SET statement_timeout='3000ms'")
        cur.execute("""WITH seed AS (
            SELECT id,document_id FROM memory_units
            WHERE bank_id=%s AND text=ANY(%s)
        ), near AS (
            SELECT to_unit_id AS target,weight FROM memory_links
             WHERE bank_id=%s AND from_unit_id IN (SELECT id FROM seed)
            UNION ALL
            SELECT from_unit_id,weight FROM memory_links
             WHERE bank_id=%s AND to_unit_id IN (SELECT id FROM seed)
        )
        SELECT d.original_text
        FROM near n JOIN memory_units u ON u.id=n.target
        JOIN documents d ON d.bank_id=u.bank_id AND d.id=u.document_id
        WHERE u.bank_id=%s AND u.id NOT IN (SELECT id FROM seed)
        AND length(d.original_text)<60000
        GROUP BY d.original_text ORDER BY max(n.weight) DESC LIMIT %s""",
        (bank,hits,bank,bank,bank,limit))
        return [r[0] for r in cur.fetchall()]


async def request(port,op,bank,text):
    encoder,ranker=Semantic(),Rerank()
    engine=MemoryEngine(db_url=f"postgresql://{db.APP}:{db.password(db.APP)}@127.0.0.1:{port}/{db.DB}",
        memory_llm_provider="none", embeddings=encoder, cross_encoder=ranker,
        run_migrations=False, skip_llm_verification=True, pool_min_size=1,pool_max_size=3)
    await engine.initialize()
    try:
        ctx=RequestContext()
        if op=="retain":
            ref=hashlib.sha256(text.encode()).hexdigest()
            await engine.retain_async(bank,text,document_id=ref,request_context=ctx)
            return ref
        if op!="recall":
            raise ValueError()
        try:
            result=await engine.recall_async(bank,text,request_context=ctx,max_tokens=2048)
        except OperationValidationError as exc:
            if exc.status_code==404 and exc.reason==f"Bank '{bank}' not found":
                return []
            raise
        hits=[row.text for row in result.results[:12]]
        return list(dict.fromkeys(hits+expand(port,bank,hits)))[:24]
    finally:
        await engine.close()


async def verify():
    import secrets
    e,r=Semantic(),Rerank()
    await r.initialize()
    q="Which vehicle travels along railroad tracks?"
    answer="A train runs on steel rails."
    other="The blueberry cake recipe needs eggs."
    v=await e.encode([q,answer,other])
    assert len(v[0])==384 and sum(x*(y-z) for x,y,z in zip(*v))>0
    scores=await r.predict([(q,answer),(q,other)])
    assert scores[0]>scores[1]
    bank="offline-"+secrets.token_hex(6)
    for text in [other,answer,answer]:
        await request(55485,"retain",bank,text)
    rows=await request(55485,"recall",bank,q)
    assert rows and answer in rows[0] and sum(answer in row for row in rows)==1
    payload=json.dumps({"source":"offline-check","content":answer})
    await request(55485,"retain",bank+"-meta",payload)
    hits=await request(55485,"recall",bank+"-meta",q)
    assert hits and json.loads(hits[0])["content"]==answer
    linked=expand(55485,bank,[answer])
    with db.closing(db.connect(db.APP,port=55485)) as c,c.cursor() as cur:
        cur.execute("""SELECT count(*) FROM memory_links WHERE bank_id=%s""",(bank,))
        links=cur.fetchone()[0]
    assert links>0 and other in linked and all(item in (answer,other) for item in linked)
    assert not expand(55485,bank+"-meta",[answer])
    return dict(matches=len(rows),dimension=len(v[0]),ranking=True,metadata=True,
                links=links,expanded=len(linked))


if __name__=="__main__":
    try:
        if sys.argv[1]=="verify":
            db.ROOT=db.ROOT/"recovery"/"rehearsal"/"destination"
            sys.addaudithook(guard)
            result=asyncio.run(verify())
        else:
            sys.addaudithook(guard)
            data=json.loads(sys.stdin.buffer.read(65536))
            if sys.argv[1]=="rehearsal":
                db.ROOT=db.ROOT/"recovery"/"rehearsal"/"destination"
                if not data["bank"].startswith("offline-"):
                    raise PermissionError
                result=asyncio.run(request(55485,**data))
            elif sys.argv[1]=="local":
                result=asyncio.run(request(db.PORT,**data))
            else:
                raise ValueError
        print(json.dumps(result))
    except Exception as e:
        print(type(e).__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(e.__traceback__)[-6:]], file=sys.stderr)
        raise SystemExit(1) from None
