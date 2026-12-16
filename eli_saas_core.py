"""Local revision ledger and replayable, tenant-scoped snapshot outbox."""

import hashlib, json, os, re, sqlite3, time
from pathlib import Path
from core.disk_store import encode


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
    db.executescript("""
    CREATE TABLE IF NOT EXISTS history(tenant TEXT, project TEXT, rev INTEGER, previous TEXT, hash TEXT UNIQUE, record BLOB, PRIMARY KEY(tenant,project,rev));
    CREATE TABLE IF NOT EXISTS pending(id TEXT PRIMARY KEY, tenant TEXT,project TEXT,folder TEXT,revision INTEGER,ref TEXT,status TEXT,attempts INTEGER DEFAULT 0,error TEXT);
    """)
    return db


def latest(db, key):
    return db.execute(
        "SELECT rev,hash FROM history WHERE tenant=? AND project=? ORDER BY rev DESC LIMIT 1",
        key,
    ).fetchone() or (0, "GENESIS")


def revision(folder):
    with db_for(folder) as db:
        return latest(db, scope(folder))[0]


def transition(folder, expected, action, writer):
    key = scope(folder)
    with db_for(folder) as db:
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
    with db_for(folder) as db:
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


def drain(folder, s3, bucket):
    tenant, project = scope(folder)
    if tenant == "local":
        raise ValueError("Set ELI_TENANT before cloud use")
    verify_chain(folder)
    base = prefix(tenant, project)
    with db_for(folder) as db:
        rows = db.execute(
            "SELECT id,revision,ref FROM pending WHERE tenant=? AND project=? AND status='pending' ORDER BY revision",
            (tenant, project),
        ).fetchall()
    for op, rev, ref in rows:
        try:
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
            with db_for(folder) as db:
                db.execute(
                    "UPDATE pending SET status='synced',error=NULL WHERE id=?", (op,)
                )
        except Exception as e:
            with db_for(folder) as db:
                db.execute(
                    "UPDATE pending SET attempts=attempts+1,error=? WHERE id=?",
                    (str(e)[:300], op),
                )
            raise
    return len(rows)


if __name__ == "__main__":
    import sys

    folder = workspace_root() / sys.argv[1]
    print("Verified revisions", verify_chain(folder))
    if sys.argv[2:] == ["sync"] and os.getenv("ELI_AWS") == "1":
        import boto3

        print("Synced", drain(folder, boto3.client("s3"), os.environ["ELI_BUCKET"]))
