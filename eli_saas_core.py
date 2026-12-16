"""Local revision ledger and replayable, tenant-scoped snapshot outbox."""

import argparse, hashlib, json, os, random, re, shlex, sqlite3, time
from contextlib import closing
from pathlib import Path
from core.disk_store import encode
from core.log import current_level, log_event

MAX_ATTEMPTS = 8
MULTIPART_BYTES = 8 * 1024**2


def metric(event, key, revision, op_id, *, latency_ms=None, **values):
    level = "error" if event.endswith(("failure", "conflict")) else "info"
    log_event(event, level=level, tenant=key[0], project=key[1], revision=revision,
              op_id=op_id, duration_ms=latency_ms, **values)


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


def transfer_config():
    from boto3.s3.transfer import TransferConfig

    return TransferConfig(multipart_threshold=MULTIPART_BYTES, multipart_chunksize=MULTIPART_BYTES,
                          max_concurrency=2, use_threads=True)


def upload_asset(s3, bucket, key, path, expected=None):
    """A failed managed transfer restarts with the same key, never appending."""
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected is not None and checksum != expected:
            raise ValueError("Asset checksum failed")

        def matches():
            head = s3.head_object(Bucket=bucket, Key=key)
            return (head.get("Metadata", {}).get("sha256") == checksum
                    and head.get("ContentLength", size) == size)

        try:
            if matches():
                return checksum
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") not in {
                "404", "NoSuchKey", "NotFound"
            }:
                raise
        stream.seek(0)
        options = {"Config": transfer_config()} if size >= MULTIPART_BYTES else {}
        s3.upload_fileobj(stream, bucket, key, ExtraArgs={
            "Metadata": {"sha256": checksum}, "ChecksumAlgorithm": "SHA256"
        }, **options)
        if not matches():
            raise OSError("Uploaded asset metadata or size mismatch")
        return checksum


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


def cloud_scope(folder):
    # Hosted projects use one ledger per team, not a desktop sync namespace.
    teams = Path(os.getenv("ELI_TEAM_HOME", str(Path.home() / "ELITeams")))
    if folder.resolve().is_relative_to(teams.resolve()):
        raise ValueError("Hosted team projects cannot use desktop AWS sync")
    key = scope(folder)
    if key[0] == "local":
        raise ValueError("Set ELI_TENANT before cloud use")
    return key


def prefix(tenant, project):
    return f"tenants/{ident(tenant)}/projects/{ident(project)}/"


def db_for(folder):
    db = sqlite3.connect(folder.parent / "ledger.sqlite", timeout=10)
    if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS history(tenant TEXT, project TEXT, rev INTEGER, previous TEXT, hash TEXT UNIQUE, record BLOB, PRIMARY KEY(tenant,project,rev));
    CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, tenant TEXT,project TEXT,folder TEXT,revision INTEGER,ref TEXT,status TEXT,attempts INTEGER DEFAULT 0,error TEXT,next_attempt REAL DEFAULT 0,base_revision INTEGER,remote_revision INTEGER,remote_hash TEXT);
    """)
    additions = {
        "next_attempt": "REAL DEFAULT 0",
        "base_revision": "INTEGER",
        "remote_revision": "INTEGER",
        "remote_hash": "TEXT",
    }
    if additions.keys() - {row[1] for row in db.execute("PRAGMA table_info(pending)")}:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(pending)")}
            for name, kind in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE pending ADD COLUMN {name} {kind}")
            db.execute("UPDATE pending SET base_revision=revision-1 WHERE base_revision IS NULL")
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
    depth = None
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
                schema_version=1,
                tenant_id=key[0],
                project_id=key[1],
                revision=rev + 1,
                base_revision=rev,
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
            """INSERT INTO pending(id,tenant,project,folder,revision,ref,status,base_revision)
               VALUES(?,?,?,?,?,?,'pending',?)""",
            (h, *key, folder.name, rev + 1, ref, rev),
        )
        if current_level() in ("debug", "info"):
            depth = db.execute(
                "SELECT count(*) FROM pending WHERE tenant=? AND project=? AND status!='synced'", key
            ).fetchone()[0]
    if depth is not None:
        metric("ledger_commit", key, rev + 1, h, outbox_depth=depth)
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
                or type(m.get("schema_version", 1)) is not int
                or m.get("schema_version", 1) != 1
                or type(m.get("base_revision", rev - 1)) is not int
                or m.get("base_revision", rev - 1) != rev - 1
                or type(m["revision"]) is not int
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


class Conflict(ValueError):
    def __init__(self, remote):
        self.remote = remote
        super().__init__(f"Remote revision {remote[0]} conflicts with this line; use sync --fork")


def remote_head(s3, bucket, base, key):
    """Read revision and opaque ETag together. Missing key alone means genesis."""
    try:
        obj = s3.get_object(Bucket=bucket, Key=base + "head.json")
    except Exception as exc:
        if getattr(exc, "response", {}).get("Error", {}).get("Code") in {
            "404", "NoSuchKey", "NotFound"
        }:
            return 0, "GENESIS", None
        raise
    with closing(obj["Body"]) as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("Oversized remote head")
    head = json.loads(raw)
    if (type(head.get("schema_version")) is not int or head["schema_version"] != 1
            or (head["tenant_id"], head["project_id"]) != key
            or type(head["revision"]) is not int or head["revision"] < 1
            or not re.fullmatch("[0-9a-f]{64}", head["hash"])
            or not obj.get("ETag")):
        raise ValueError("Invalid remote head or missing conditional write support")
    return head["revision"], head["hash"], obj["ETag"]


def upload_snapshot(folder, s3, bucket, base, row):
    ref = row["ref"]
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
        upload_asset(s3, bucket, base + rel, p, p.stem)
    s3.put_object(Bucket=bucket, Key=base + f'records/{row["id"]}.json', Body=row["record"])
    s3.put_object(Bucket=bucket, Key=base + f'revisions/{row["revision"]}/{row["id"]}.json',
                  Body=data)


def publish(folder, s3, bucket, base, key, row):
    rev, op = row["revision"], row["id"]
    remote = remote_head(s3, bucket, base, key)
    if remote[:2] == (rev, op):
        return False  # Lost acknowledgement after a successful write.
    if remote[:2] != (row["base_revision"], row["previous"]):
        raise Conflict(remote)
    upload_snapshot(folder, s3, bucket, base, row)
    body = encode(dict(schema_version=1, tenant_id=key[0], project_id=key[1],
                       revision=rev, hash=op))
    condition = {"IfMatch": remote[2]} if remote[2] else {"IfNoneMatch": "*"}
    try:
        # Never emulate CAS with an unconditional write, even on older SDKs.
        s3.put_object(Bucket=bucket, Key=base + "head.json", Body=body, **condition)
    except Exception as exc:
        response = getattr(exc, "response", {})
        if (response.get("Error", {}).get("Code") not in {
            "409", "412", "ConditionalRequestConflict", "PreconditionFailed"
        } and response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in (409, 412)):
            raise
        winner = remote_head(s3, bucket, base, key)
        if winner[:2] == (rev, op):
            return False
        if winner[:2] == remote[:2]:
            raise ConnectionError("Concurrent head update; retry later") from exc
        raise Conflict(winner) from exc
    return True


def validate_pending(row, key):
    record = row["record"]
    entry = json.loads(record) if record else {}
    if (not record or digest(record) != row["id"] or entry["ref"] != row["ref"]
            or entry["revision"] != row["revision"] or entry["tenant_id"] != key[0]
            or entry["project_id"] != key[1] or entry["previous"] != row["previous"]
            or row["base_revision"] != row["revision"] - 1
            or not re.fullmatch(r"versions/[a-f0-9]{64}\.json", row["ref"])):
        raise ValueError("Revision does not match history")


def drain(folder, s3, bucket, *, clock=time.time, jitter=random.random, fork=False):
    key = cloud_scope(folder)
    verified = verify_chain(folder)
    base = prefix(*key)
    with closing(db_for(folder)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT p.*,p.id AS op_id,h.record,h.previous FROM pending p LEFT JOIN history h ON h.hash=p.id
               WHERE p.tenant=? AND p.project=? AND (p.status!='synced' OR ?)
               AND p.revision<=? ORDER BY p.revision""",
            (*key, fork, verified),
        ).fetchall()
    sent = 0
    if fork and rows:
        # Forks are explicit exports. Never mutate the main line's outbox state.
        if len(rows) != verified or any(r["revision"] != n for n, r in enumerate(rows, 1)):
            raise ValueError("Incomplete fork history")
        for row in rows:
            validate_pending(row, key)
        base += f'forks/{rows[-1]["id"]}/'
        if s3 is None:
            s3 = aws_client("s3")
        remote = remote_head(s3, bucket, base, key)
        if remote[0] and (remote[0] > verified or rows[remote[0] - 1]["id"] != remote[1]):
            raise Conflict(remote)
        rows = rows[remote[0]:]
    for index, row in enumerate(rows):
        op, rev, attempts = row["op_id"], row["revision"], row["attempts"]
        if not fork:
            if row["status"] == "conflict":
                raise Conflict((row["remote_revision"], row["remote_hash"]))
            if row["status"] == "failed":
                raise ValueError(f"Revision {rev} failed; inspect pending.error before retry")
            if row["next_attempt"] > clock():
                break
        started = time.monotonic()
        depth = len(rows) - index
        try:
            validate_pending(row, key)
            if s3 is None:
                s3 = aws_client("s3")
            sent += int(publish(folder, s3, bucket, base, key, row))
        except Conflict as exc:
            metric("sync_conflict", key, rev, op, remote_revision=exc.remote[0], fork=fork,
                   outbox_depth=depth, latency_ms=round(1000 * (time.monotonic() - started)))
            if not fork:
                with closing(db_for(folder)) as db, db:
                    db.execute(
                        """UPDATE pending SET status='conflict',remote_revision=?,remote_hash=?,
                           next_attempt=0,error=? WHERE id=? AND status='pending'""",
                        (*exc.remote[:2], str(exc), op),
                    )
            raise
        except Exception as exc:
            metric("sync_failure", key, rev, op, error_type=type(exc).__name__, fork=fork,
                   outbox_depth=depth, latency_ms=round(1000 * (time.monotonic() - started)))
            if fork:
                raise
            attempts += 1
            retry = transient(exc) and attempts < MAX_ATTEMPTS
            due = retry_time(attempts, clock, jitter) if retry else 0
            with closing(db_for(folder)) as db, db:
                db.execute(
                    """UPDATE pending SET attempts=?,error=?,next_attempt=?,status=?
                       WHERE id=? AND status='pending' AND attempts=?""",
                    (attempts, str(exc)[:300], due, "pending" if retry else "failed",
                     op, attempts - 1),
                )
            raise
        if not fork:
            with closing(db_for(folder)) as db, db:
                db.execute(
                    "UPDATE pending SET status='synced',error=NULL,next_attempt=0 WHERE id=?", (op,)
                )
        metric("sync_success", key, rev, op, fork=fork, outbox_depth=depth - 1,
               latency_ms=round(1000 * (time.monotonic() - started)))
    return sent


def status(folder):
    key = scope(folder)
    with closing(db_for(folder)) as db:
        rev, op = latest(db, key)
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT revision,base_revision,id,id AS op_id,status,attempts,next_attempt,error,
                      remote_revision,remote_hash FROM pending
               WHERE tenant=? AND project=? AND status!='synced' ORDER BY revision""",
            key,
        ).fetchall()
    return dict(tenant_id=key[0], project_id=key[1], head=dict(revision=rev, hash=op),
                pending=[dict(row) for row in rows if row["status"] != "conflict"],
                conflicts=[dict(row) for row in rows if row["status"] == "conflict"])


def sync_status(folder):
    """Read a single local snapshot, without DDL, an audit insert or cloud calls."""
    key = scope(folder)
    command = "python3 eli_saas_core.py " + ("-- " if folder.name.startswith("-") else "")
    command += shlex.quote(folder.name)
    result = dict(state="empty", local_tip=dict(revision=0, hash="GENESIS"),
                  remote_head=None, pending_count=0, conflict=None, choices=[],
                  commands=dict(status=command + " status", fork=None))
    path = folder.parent / "ledger.sqlite"
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "history" not in tables:
            return result  # audit-only workspace
        revision_number, op = latest(db, key)
        if not revision_number:
            return result
        result["local_tip"] = dict(revision=revision_number, hash=op)
        if "pending" not in tables:
            result["state"] = "failed"
            return result
        counts = dict(db.execute(
            """SELECT status,count(*) FROM pending
               WHERE tenant=? AND project=? GROUP BY status""", key))
        result["pending_count"] = counts.get("pending", 0)
        if counts.get("conflict"):
            rev, base, op, remote, remote_hash = db.execute(
                """SELECT revision,base_revision,id,remote_revision,remote_hash FROM pending
                   WHERE tenant=? AND project=? AND status='conflict' ORDER BY revision LIMIT 1""",
                key,
            ).fetchone()
            result.update(state="conflict_fork_required",
                          conflict=dict(revision=rev, base_revision=base, op_id=op),
                          remote_head=dict(revision=remote, hash=remote_hash),
                          choices=["keep_local", "export_fork"])
            result["commands"]["fork"] = "ELI_AWS=1 " + command + " sync --fork"
        elif counts.get("failed") or sum(counts.values()) != revision_number:
            result["state"] = "failed"
        elif result["pending_count"]:
            result["state"] = "pending"
        else:
            result["state"] = "synced"
    return result


def submit_sync(runtime, project, *, fork=False):
    """Explicit desktop integration; no background sync is triggered by a save."""
    if runtime.profile == "hosted" or os.getenv("ELI_AWS") != "1":
        raise ValueError("Desktop AWS sync is disabled")
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", project) or not project.strip():
        raise ValueError("Invalid project")
    folder = runtime.workspace_root / project
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Invalid project folder")
    cloud_scope(folder)
    bucket = os.getenv("ELI_BUCKET")
    if not bucket:
        raise ValueError("Set ELI_BUCKET")
    return runtime.submit("revision_sync", drain, folder, None, bucket, fork=fork)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("status")
    commands.add_parser("retry").add_argument("revision", type=int)
    commands.add_parser("sync").add_argument("--fork", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", args.project) or not args.project.strip():
        parser.error("Invalid project")
    folder = workspace_root() / args.project
    print("Verified revisions", verify_chain(folder))
    if args.command == "sync":
        if os.getenv("ELI_AWS") != "1":
            print("Local only • queue unchanged")
            return 0
        try:
            sent = drain(folder, None, os.environ["ELI_BUCKET"], fork=args.fork)
        except Conflict as exc:
            print(exc)
            print(json.dumps(status(folder), indent=2))
            return 2
        print("Fork revisions published" if args.fork else "Synced", sent)
    elif args.command == "retry":
        retry_revision(folder, args.revision)
        print("Pending revision", args.revision)
    else:
        print(json.dumps(status(folder), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
