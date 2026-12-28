"""Operator-only PostgreSQL management. Never print connection parameters."""
import os
import sys
import secrets
import subprocess
import socket
from pathlib import Path
from contextlib import closing

import win32crypt
import win32file
import win32pipe
import win32security
import pywintypes
import psycopg2 as pg
from psycopg2.extensions import encrypt_password

ROOT = Path(os.environ["LOCALAPPDATA"]) / "WorkspaceAI/postgres"
BIN = ROOT.parents[1] / "Programs/WorkspaceAI/PostgreSQL/17/bin"
DATA = ROOT / "cluster"
ADMIN, OWNER, APP = "wai_admin", "wai_migrate", "wai_runtime"
DB = "hindsight"
HOST = "127.0.0.1"
PORT = 55483
BASE = {k: os.environ[k] for k in ("SystemRoot","TEMP","TMP","USERPROFILE","LOCALAPPDATA","APPDATA") if k in os.environ}
BASE["PATH"] = str(BIN) + ";" + os.environ["SystemRoot"] + r"\System32"


def key(role):
    if role not in (ADMIN, OWNER, APP):
        raise ValueError("Invalid identity")
    return ROOT / "secrets" / (role + ".dpapi")


def password(role):
    return win32crypt.CryptUnprotectData(key(role).read_bytes(), None, None, None, 1)[1].decode()


def generate():
    for role in (ADMIN, OWNER, APP):
        file = key(role)
        if not file.exists():
            data = win32crypt.CryptProtectData(secrets.token_urlsafe(40).encode(), None, None, None, None, 1)
            with file.open("xb") as stream:
                stream.write(data)
    if len({password(r) for r in (ADMIN, OWNER, APP)}) != 3:
        raise RuntimeError("Key validation failed")


def command(tool, *args, env=BASE, timeout=120):
    result = subprocess.run([BIN / (tool+".exe"), *args], env=env, cwd=ROOT,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL if tool=='pg_ctl' else subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        # Never forward native output or connection strings to diagnostics.
        print(tool, "exit", result.returncode)
        raise RuntimeError("Database utility failed")
    return result.stdout


def init(data, fixture=False):
    if data.exists():
        raise FileExistsError("Existing cluster")
    name = r"\\.\pipe\wai-" + secrets.token_hex(24)
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(A;;GA;;;OW)(A;;GA;;;SY)",1)
    pipe = win32pipe.CreateNamedPipe(name, win32pipe.PIPE_ACCESS_OUTBOUND | 0x80000,
        win32pipe.PIPE_TYPE_BYTE | 0x8 | win32pipe.PIPE_NOWAIT,
        1,4096,4096,0,sa)
    try:
        import time
        args = [BIN/"initdb.exe","-D",data,"-U",ADMIN,"--encoding=UTF8","--locale=C",
                "--auth=scram-sha-256","--pwfile",name]
        with subprocess.Popen(args, env=BASE, cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL) as child:
            deadline = time.monotonic()+20
            while child.poll() is None:
                try:
                    win32pipe.ConnectNamedPipe(pipe,None)
                    break
                except pywintypes.error as exc:
                    if exc.winerror == 535:
                        break
                    if exc.winerror != 536 or time.monotonic()>deadline:
                        child.kill()
                        raise
                    time.sleep(.02)
            if child.poll() is None:
                value = secrets.token_urlsafe(40) if fixture else password(ADMIN)
                win32file.WriteFile(pipe,(value+"\n").encode())
                win32file.FlushFileBuffers(pipe)
                pipe.Close()
                pipe=None
            out = child.communicate(timeout=120)[0]
            if child.returncode:
                if fixture:
                    print(out.decode(errors="replace")[-550:])
                raise RuntimeError("initdb rejected pipe")
    finally:
        if pipe is not None:
            pipe.Close()


def configure(data, port):
    lines = [f"host {db} {role} 127.0.0.1/32 scram-sha-256"
             for db, role in [("postgres",ADMIN),(DB,ADMIN),(DB,OWNER),(DB,APP)]]
    lines += ["host all all 0.0.0.0/0 reject","host all all ::/0 reject"]
    (data/"pg_hba.conf").write_text("\n".join(lines)+"\n",encoding="ascii")
    with (data/"postgresql.conf").open("a",encoding="ascii") as f:
        f.write(f"""
listen_addresses = '127.0.0.1'
port = {port}
password_encryption = 'scram-sha-256'
shared_buffers = '64MB'
max_connections = 32
log_statement = 'none'
log_min_error_statement = 'panic'
log_parameter_max_length = 0
log_parameter_max_length_on_error = 0
log_connections = off
log_disconnections = off
""")


def connect(role, db=DB, port=PORT, invalid=False):
    c=pg.connect(host=HOST,port=port,dbname=db,user=role,connect_timeout=5,
                 password=secrets.token_urlsafe() if invalid else password(role))
    c.autocommit=True
    return c


def ctl(data, action):
    args=["-D",data,"-w","-t","45"]
    if action=="start":
        args += ["-l",data.parent/(data.name+".log")]
    command("pg_ctl",*args,action)


def setup(port):
    with closing(connect(ADMIN,"postgres",port)) as c, c.cursor() as cur:
        for role in (OWNER,APP):
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s",(role,))
            if not cur.fetchone():
                digest=encrypt_password(password(role),role,c,algorithm="scram-sha-256")
                cur.execute(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %s",(digest,))
        cur.execute("CREATE DATABASE hindsight")
    with closing(connect(ADMIN,DB,port)) as c,c.cursor() as cur:
        cur.execute("REVOKE ALL ON DATABASE hindsight FROM PUBLIC")
        cur.execute("GRANT CONNECT ON DATABASE hindsight TO wai_migrate, wai_runtime")
        cur.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        cur.execute("GRANT CREATE, USAGE ON SCHEMA public TO wai_migrate")
        cur.execute("GRANT USAGE ON SCHEMA public TO wai_runtime")
        for ext in ("vector","pg_trgm","btree_gin","pgcrypto","uuid-ossp"):
            cur.execute(f'CREATE EXTENSION IF NOT EXISTS "{ext}"')

def migrate(port):
    import logging
    import io
    from contextlib import redirect_stderr, redirect_stdout
    os.environ.update(HINDSIGHT_API_MIGRATION_ISOLATION="false",
                      HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      HINDSIGHT_API_VECTOR_EXTENSION="pgvector")
    logging.disable(logging.CRITICAL)
    try:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            from hindsight_api.migrations import run_migrations
            url=f"postgresql://{OWNER}:{password(OWNER)}@{HOST}:{port}/{DB}"
            run_migrations(url)
    except Exception as e:
        import traceback
        print(type(e).__name__,[(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(e.__traceback__)[-6:]])
        print("code",getattr(getattr(e,'orig',None),'pgcode',None))
        raise SystemExit(2) from None
    finally:
        logging.disable(logging.NOTSET)


def grant(port):
    with closing(connect(ADMIN, DB, port)) as c,c.cursor() as cur:
        cur.execute("""SELECT tablename FROM pg_tables WHERE schemaname='public'
                       AND tableowner='wai_migrate' AND tablename <> 'alembic_version'""")
        from psycopg2 import sql
        for (table,) in cur.fetchall():
            cur.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON public.{} TO wai_runtime")
                        .format(sql.Identifier(table)))
        cur.execute("GRANT SELECT ON alembic_version TO wai_runtime")
        cur.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO wai_runtime")


def check(port):
    with closing(connect(ADMIN,DB,port)) as c,c.cursor() as q:
        q.execute("SHOW listen_addresses")
        assert q.fetchone()==(HOST,)
        q.execute("SELECT auth_method,error FROM pg_hba_file_rules")
        assert all(x in ('scram-sha-256','reject') and e is None for x,e in q.fetchall())
        q.execute("""SELECT count(*) FROM pg_authid WHERE rolname IN ('wai_runtime','wai_admin','wai_migrate')
                     AND rolpassword LIKE 'SCRAM-SHA-256$%%'""")
        assert q.fetchone()==(3,)
        q.execute("select count(*) from pg_roles where rolname in ('wai_runtime','wai_migrate') and not (rolsuper or rolcreatedb or rolcreaterole or rolbypassrls or rolreplication)")
        assert q.fetchone()==(2,)
    try:
        connect(APP,DB,port,True).close()
    except pg.OperationalError as e:
        assert 'password authentication failed' in str(e)
    else:
        raise RuntimeError("Invalid login accepted")
    with closing(connect(APP, DB,port)) as c,c.cursor() as q:
        for sql in ("CREATE TABLE denied(i int)","SELECT rolpassword FROM pg_authid",
                    "UPDATE alembic_version SET version_num=version_num WHERE false"):
            try:
                q.execute(sql)
            except pg.errors.InsufficientPrivilege:
                continue
            raise RuntimeError("Unexpected privilege")
        q.execute("select version_num from alembic_version")
        rev=q.fetchone()[0]
        q.execute("select count(*) from pg_tables where schemaname='public'")
        count=q.fetchone()[0]
        q.execute("select count(*) from pg_constraint where connamespace='public'::regnamespace")
        constraints=q.fetchone()[0]
        q.execute("select count(*) from pg_indexes where schemaname='public'")
        indexes=q.fetchone()[0]
        q.execute("select extversion from pg_extension where extname='vector'")
        vector=q.fetchone()[0]
        q.execute("select '[1,2]'::vector <-> '[4,6]'::vector")
        assert q.fetchone()==(5.0,)
        print("SCRAM, loopback, wrong password, DDL denial OK",rev,count,constraints,indexes,vector,flush=True)
        return rev,count,constraints,indexes,vector


def transfer(port, path, restore=False):
    # Only the short-lived trusted libpq utility receives the environment secret.
    # pg_dump excludes roles and ACLs. Extension setup belongs to the target.
    args=["-h",HOST,"-p",str(port),"-U",OWNER,"-d",DB,"-w","--no-owner","--no-acl"]
    env=dict(BASE,PGPASSWORD=password(OWNER),PGSSLMODE="disable")
    if not restore:
        with path.open("xb") as stream:
            stream.write(command("pg_dump",*args,"--schema=public","-Fc",env=env))
    else:
        toc=command("pg_restore","--list",str(path))
        listing=path.with_suffix(".list")
        with listing.open("xb") as stream:
            for line in toc.splitlines():
                if b" SCHEMA - public " not in line and b" COMMENT - SCHEMA public " not in line:
                    stream.write(line+b"\n")
        command("pg_restore",*args,"--single-transaction","--exit-on-error","-L",listing,path,env=env)


def fixture(port, create=False):
    with closing(connect(APP,DB,port)) as c,c.cursor() as q:
        if create:
            c.autocommit=False
            q.execute("insert into banks(bank_id) values('restore-check')")
            q.execute("""insert into memory_units(bank_id,text,embedding)
                      values('restore-check','fixture',array_fill(0.1::real,ARRAY[384])::vector)""")
            c.commit()
        q.execute("""select text,vector_dims(embedding) from memory_units
                     where bank_id='restore-check'""")
        assert q.fetchall()==[('fixture',384)]
        print("Offline Hindsight storage fixture OK")


def audit_files():
    keys=[password(role).encode() for role in (OWNER,APP,ADMIN)]
    for p in ROOT.rglob("*"):
        if p.is_file() and p.suffix in (".log",".conf",".dump",".list",".dpapi"):
            if any(k in p.read_bytes() for k in keys):
                raise RuntimeError("Secret leakage check failed")
    print("Selected logs, configs, exports and protected blob scan OK")


def accept():
    from contextlib import contextmanager
    import uuid
    global ROOT
    original=ROOT
    work=ROOT/"recovery"/uuid.uuid4().hex
    work.mkdir()

    @contextmanager
    def running(data):
        ctl(data,"start")
        try:
            yield
        finally:
            ctl(data,"stop")

    def fresh(label,port):
        global ROOT
        ROOT=work/label
        (ROOT/"secrets").mkdir(parents=True)
        data=ROOT/"cluster"
        with socket.socket() as sock:
            sock.bind((HOST,port))
        generate()
        init(data)
        configure(data,port)
        return data

    with running(DATA):
        grant(PORT)
        shape=check(PORT)
        transfer(PORT,work/"empty.dump")
    try:
        data=fresh("source",55484)
        with running(data):
            setup(55484)
            transfer(55484,work/"empty.dump",True)
            grant(55484)
            assert check(55484)==shape
            fixture(55484,True)
        with running(data):
            fixture(55484)
            transfer(55484,work/"data.dump")
        audit_files()
        data=fresh("destination",55485)
        with running(data):
            setup(55485)
            transfer(55485,work/"data.dump",True)
            migrate(55485)
            grant(55485)
            assert check(55485)==shape
            fixture(55485)
        audit_files()
    finally:
        ROOT=original
    with running(DATA):
        assert check(PORT)==shape
        with closing(connect(APP)) as c,c.cursor() as q:
            q.execute("select count(*) from banks")
            assert q.fetchone()==(0,)
    audit_files()
    print("Restore rehearsal passed with independent credentials",work.name)


def restore(name,digest):
    import hashlib
    with socket.socket() as sock: sock.bind((HOST,PORT))
    archive=ROOT/"backups"/name
    if (not name.endswith(".dump") or not name[:-5].isalnum()
        or archive.is_symlink() or DATA.exists()):
        raise ValueError("Invalid restore target")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=digest.lower():
            raise ValueError("Archive digest mismatch")
    generate()
    init(DATA)
    configure(DATA,PORT)
    ctl(DATA,"start")
    try:
        setup(PORT)
        transfer(PORT,archive,True)
        migrate(PORT)
        grant(PORT)
        check(PORT)
    finally:
        ctl(DATA,"stop")

if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Optimized mode is not supported")
    try:
        op=sys.argv[1]
        if op.startswith("qualification-"):
            op=op.removeprefix("qualification-")
            if op not in ("start","stop","check","health"):
                raise ValueError("Invalid rehearsal command")
            ROOT=ROOT/"recovery"/"rehearsal"/"destination"
            DATA=ROOT/"cluster"
            PORT=55485
            if ROOT.resolve()!=ROOT or not DATA.is_dir() or DATA.resolve()!=DATA:
                raise PermissionError("Invalid recovery path")
            if op=="check":
                audit_files()
        if op=="accept":
            accept()
        elif op=="bootstrap":
            if DATA.exists():
                raise FileExistsError
            generate()
            init(DATA)
            configure(DATA,PORT)
            ctl(DATA,"start")
            try:
                setup(PORT)
                migrate(PORT)
                grant(PORT)
            finally:
                ctl(DATA,"stop")
        elif op=="restore":
            restore(sys.argv[2],sys.argv[3])
        elif op=="health":
            with closing(connect(APP,port=PORT)) as conn,conn.cursor() as cur:
                cur.execute("""SELECT current_user,current_setting('listen_addresses'),
                    host(inet_server_addr()),inet_server_port(),version_num,
                    (SELECT extversion FROM pg_extension WHERE extname='vector') FROM alembic_version""")
                observed=cur.fetchall()
                if observed!=[(APP,HOST,HOST,PORT,"987888d4c7fa","1.0.0")]:
                    raise RuntimeError("Check local database version and binding")
            print("Runtime role, loopback, Hindsight schema and pgvector verified",flush=True)
        elif op=="check":
            check(PORT)
        elif op in ("start","stop"):
            ctl(DATA,op)
        elif op=="backup":
            import uuid
            target=ROOT/"backups"/(uuid.uuid4().hex+".dump")
            transfer(PORT,target)
            print(target.name)
        else:
            raise ValueError("Unknown operation")
    except Exception as e:
        import traceback
        print(type(e).__name__,getattr(e,"pgcode",None),
              [(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(e.__traceback__)[-5:]])
        raise SystemExit(1) from None
