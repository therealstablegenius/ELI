"""Local revision ledger and replayable, tenant-scoped snapshot outbox."""

import hashlib, json, os, random, re, sqlite3, time
from contextlib import closing
from pathlib import Path
from core.disk_store import encode

MAX_ATTEMPTS = 8


def retry_time(attempts, clock, jitter):
    return clock() + min(3600, 30 * 2 ** (attempts - 1) * (1 + jitter() / 4))


def transient(exc):
    """Classify boto errors without importing the optional SDK."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        response = {}
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
    status = int(status) if str(status).isdigit() else 0
    if code in {"AccessDenied", "AccessDeniedException", "ValidationException"}:
        return False
    if status in (408, 429) or 500 <= status < 600 or re.fullmatch("5[0-9]{2}", code) or code in {
        "408", "429", "SlowDown", "RequestTimeout",
        "RequestTimeoutException", "TooManyRequestsException", "ServiceUnavailable",
        "ProvisionedThroughputExceededException", "InternalFailure", "ExpiredToken",
        "LimitExceededException", "RequestLimitExceeded",
    } or code.startswith("Throttl"):
        return True
    if status or code:
        return False
    if isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError)):
        return False
    return isinstance(exc, (OSError, ImportError)) or type(exc).__name__ in {
        "NoCredentialsError", "PartialCredentialsError", "CredentialRetrievalError",
        "EndpointConnectionError", "ConnectionClosedError", "ReadTimeoutError",
        "ConnectTimeoutError", "ProxyConnectionError", "HTTPClientError",
        "ProfileNotFound", "NoRegionError",
    }


def aws_client(service):
    import boto3
    from botocore.config import Config

    cfg = Config(connect_timeout=4, read_timeout=60, retries={"max_attempts": 0})
    return boto3.client(service, config=cfg)


def ident(s):
    if not isinstance(s, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,80}", s):
        raise ValueError("Bad workspace ID")
    return s


def digest(b):
    return hashlib.sha256(b).hexdigest()


def workspace_root():
    root = Path(os.getenv("ELI_HOME", str(Path.home() / "ELIProjects")))
    tenant = ident(os.getenv("ELI_TENANT", "local"))
    return root if tenant == "local" else root / "tenants" / tenant


def scope(folder):
    return ident(os.getenv("ELI_TENANT", "local")), digest(folder.name.encode())[:32]


def prefix(tenant, project):
    return f"tenants/{ident(tenant)}/projects/{ident(project)}/"


def db_for(folder):
    db = sqlite3.connect(folder.parent / "ledger.sqlite", timeout=10)
    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS history(tenant TEXT, project TEXT, rev INTEGER, previous TEXT, hash TEXT UNIQUE, record BLOB, PRIMARY KEY(tenant,project,rev));
    CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, tenant TEXT,project TEXT,folder TEXT,revision INTEGER,ref TEXT,status TEXT,attempts INTEGER DEFAULT 0,error TEXT,next_attempt REAL DEFAULT 0);
    """)
    if "next_attempt" not in {row[1] for row in db.execute("PRAGMA table_info(pending)")}:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "next_attempt" not in {row[1] for row in db.execute("PRAGMA table_info(pending)")}:
                db.execute("ALTER TABLE pending ADD COLUMN next_attempt REAL DEFAULT 0")
    return db


def latest(db, key):
    return db.execute(
        "SELECT rev,hash FROM history WHERE tenant=? AND project=? ORDER BY rev DESC LIMIT 1",
        key,
    ).fetchone() or (0, "GENESIS")


def revision(folder):
    with closing(db_for(folder)) as db, db:
        return latest(db, scope(folder))[0]


def transition(folder, expected, action, writer):
    key = scope(folder)
    with closing(db_for(folder)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        rev, prev = latest(db, key)
        if expected != rev:
            raise ValueError(
                "Stale revision. Recall the latest save or use a new folder."
            )
        ref = writer()
        record = encode(
            dict(
                tenant_id=key[0],
                project_id=key[1],
                revision=rev + 1,
                previous=prev,
                action=action,
                ref=ref,
                time_ns=time.time_ns(),
            )
        )
        h = digest(record)
        db.execute(
            "INSERT INTO history VALUES(?,?,?,?,?,?)", (*key, rev + 1, prev, h, record)
        )
        db.execute(
            "INSERT INTO pending(id,tenant,project,folder,revision,ref,status) VALUES(?,?,?,?,?,?,'pending')",
            (h, *key, folder.name, rev + 1, ref),
        )
        return rev + 1, h


def verify_chain(folder):
    key = scope(folder)
    prev = "GENESIS"
    count = 0
    with closing(db_for(folder)) as db:
        for rev, parent, h, record in db.execute(
            "SELECT rev,previous,hash,record FROM history WHERE tenant=? AND project=? ORDER BY rev",
            key,
        ):
            count += 1
            m = json.loads(record)
            if (
                rev != count
                or parent != prev
                or digest(record) != h
                or m["previous"] != prev
                or (m["tenant_id"], m["project_id"]) != key
                or m["revision"] != rev
            ):
                raise ValueError("Ledger integrity failure")
            prev = h
    return count


def retry_revision(folder, revision_number):
    with closing(db_for(folder)) as db, db:
        changed = db.execute(
            """UPDATE pending SET status='pending',attempts=0,error=NULL,next_attempt=0
               WHERE tenant=? AND project=? AND revision=? AND status='failed'""",
            (*scope(folder), revision_number),
        ).rowcount
        if changed != 1:
            raise ValueError("Expected one failed revision")


def drain(folder, s3, bucket, *, clock=time.time, jitter=random.random):
    tenant, project = scope(folder)
    if tenant == "local":
        raise ValueError("Set ELI_TENANT before cloud use")
    verified = verify_chain(folder)
    base = prefix(tenant, project)
    with closing(db_for(folder)) as db:
        rows = db.execute(
            """SELECT p.id,p.revision,p.ref,p.attempts,p.next_attempt,p.status,h.record
               FROM pending p LEFT JOIN history h ON h.hash=p.id
               WHERE p.tenant=? AND p.project=? AND p.status!='synced'
               AND p.revision<=? ORDER BY p.revision""",
            (tenant, project, verified),
        ).fetchall()
    sent = 0
    for op, rev, ref, attempts, due, status, record in rows:
        if status == "failed":
            raise ValueError(f"Revision {rev} failed; inspect pending.error before retry")
        if due > clock():
            break
        try:
            entry = json.loads(record) if record else {}
            if (not record or digest(record) != op or entry["ref"] != ref
                    or entry["revision"] != rev or entry["tenant_id"] != tenant
                    or entry["project_id"] != project):
                raise ValueError("Revision does not match history")
            if not re.fullmatch("versions/[a-f0-9]{64}\\.json", ref):
                raise ValueError("Bad revision")
            data = (folder / ref).read_bytes()
            if digest(data) != Path(ref).stem:
                raise ValueError("Manifest checksum failed")
            d = json.loads(data)
            paths = set(
                d["samples"]
                + [d["lanes"], d["cuts"], ref]
                + ["media/" + c["key"] for c in d.get("clips", [])]
            )
            for rel in sorted(paths):
                if not re.fullmatch(
                    r"(samples|versions|patterns|chop_maps|media)/[0-9a-f]{64}\.[a-z0-9]+",
                    rel,
                ):
                    raise ValueError("Bad path")
                p = folder / rel
                if not p.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("Asset outside project")
                with p.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != p.stem:
                        raise ValueError("Asset checksum failed")
                    f.seek(0)
                    if s3 is None:
                        s3 = aws_client("s3")
                    try:
                        head = s3.head_object(Bucket=bucket, Key=base + rel)
                        if head.get("Metadata", {}).get("sha256") == p.stem:
                            continue
                    except Exception as e:
                        if getattr(e, "response", {}).get("Error", {}).get(
                            "Code"
                        ) not in ["404", "NoSuchKey", "NotFound"]:
                            raise
                    s3.upload_fileobj(
                        f,
                        bucket,
                        base + rel,
                        ExtraArgs={"Metadata": {"sha256": p.stem}},
                    )
            s3.put_object(
                Bucket=bucket, Key=base + f"revisions/{rev}/{op}.json", Body=data
            )
        except Exception as e:
            attempts += 1
            retry = transient(e) and attempts < MAX_ATTEMPTS
            due = retry_time(attempts, clock, jitter) if retry else 0
            with closing(db_for(folder)) as db, db:
                db.execute(
                    """UPDATE pending SET attempts=?,error=?,next_attempt=?,status=?
                       WHERE id=? AND status='pending' AND attempts=?""",
                    (attempts, str(e)[:300], due, "pending" if retry else "failed",
                     op, attempts - 1),
                )
            raise
        with closing(db_for(folder)) as db, db:
            db.execute(
                "UPDATE pending SET status='synced',error=NULL,next_attempt=0 WHERE id=?", (op,)
            )
        sent += 1
    return sent


if __name__ == "__main__":
    import sys

    folder = workspace_root() / sys.argv[1]
    print("Verified revisions", verify_chain(folder))
    if sys.argv[2:] == ["sync"] and os.getenv("ELI_AWS") == "1":
        print("Synced", drain(folder, None, os.environ["ELI_BUCKET"]))
    elif sys.argv[2:3] == ["retry"] and len(sys.argv) == 4:
        retry_revision(folder, int(sys.argv[3]))
        print("Pending revision", sys.argv[3])
