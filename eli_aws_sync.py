from eli_saas_core import workspace_root
from eli_saas_core import scope, prefix

"""Explicit separate-process cloud outbox. No import from the audio server."""

import argparse, os, uuid, json, hashlib, sqlite3, re
from pathlib import Path
from core.disk_store import atomic, encode

ROOT = workspace_root()


def enqueue(name, service="s3"):
    if (
        not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name)
        or not (ROOT / name / "project.json").is_file()
    ):
        raise ValueError("Save project first")
    if service not in ["s3", "batch", "events", "dynamo", "lambda", "mediaconvert"]:
        raise ValueError("Unknown target")
    job = uuid.uuid4().hex
    atomic(
        ROOT / "outbox" / (job + ".json"),
        encode(
            dict(
                name=name,
                service=service,
                id=job,
                tenant_id=scope(ROOT / name)[0],
                project_id=scope(ROOT / name)[1],
            )
        ),
    )
    return job


def archive(s3, bucket, root, prefix):
    entries = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if (
            p.is_symlink()
            or not p.is_file()
            or p.suffix.lower()
            not in {".json", ".wav", ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".edl"}
        ):
            continue
        if not p.resolve().is_relative_to(root.resolve()):
            raise ValueError("External path")
        with p.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            f.seek(0)
            s3.upload_fileobj(f, bucket, prefix + rel)
        entries.append({"path": rel, "sha256": digest})
    s3.put_object(Bucket=bucket, Key=prefix + "manifest.json", Body=encode(entries))


def run():
    if os.getenv("ELI_AWS") != "1":
        return "Local only • queue unchanged"
    import boto3
    from botocore.config import Config

    cfg = Config(connect_timeout=4, read_timeout=60, retries={"max_attempts": 2})
    client = lambda service: boto3.client(service, config=cfg)
    bucket = os.environ["ELI_BUCKET"]
    for path in sorted((ROOT / "outbox").glob("*.json")):
        j = json.loads(path.read_bytes())
        tenant, project = scope(ROOT / j["name"])
        if tenant == "local" or (j["tenant_id"], j["project_id"]) != (tenant, project):
            raise ValueError("Outbox tenant or project mismatch")
        base = prefix(tenant, project)
        key = base + "archives/" + j["id"] + "/"
        s = j["service"]
        if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", j["name"]) or not re.fullmatch(
            "[a-f0-9]{32}", j["id"]
        ):
            raise ValueError("Bad job")
        j["uri"] = "s3://" + bucket + "/" + key
        if s == "s3":
            archive(client("s3"), bucket, ROOT / j["name"], key)
        elif s == "batch":
            if not j["source"].startswith("s3://" + bucket + "/" + base):
                raise ValueError("Batch source outside project")
            j["remote"] = client("batch").submit_job(
                jobName="ELI-" + j["id"],
                jobQueue=os.environ["ELI_QUEUE"],
                jobDefinition=os.environ["ELI_JOB"],
                parameters={"project": j["source"]},
            )["jobId"]
        elif s == "events":
            if client("events").put_events(
                Entries=[
                    dict(
                        Source="eli.studio",
                        DetailType="ELI Project",
                        Detail=json.dumps(j),
                    )
                ]
            )["FailedEntryCount"]:
                raise RuntimeError("Event rejected")
        elif s == "dynamo":
            client("dynamodb").put_item(
                TableName=os.environ["ELI_TABLE"],
                Item={k: {"S": v} for k, v in j.items()},
            )
        elif s == "lambda":
            client("lambda").invoke(
                FunctionName=os.environ["ELI_FUNCTION"],
                InvocationType="Event",
                Payload=encode(j),
            )
        elif s == "mediaconvert":
            j["remote"] = client("mediaconvert").create_job(
                Role=os.environ["ELI_ROLE"],
                UserMetadata={"tenant_id": tenant, "project_id": project},
                Settings=j["settings"],
                ClientRequestToken=j["id"],
            )["Job"]["Id"]
        else:
            raise ValueError("Unknown service")
        atomic(ROOT / "receipts" / path.name, encode(j))
        path.unlink()
    return "Outbox processed"


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["run"]:
        print(run())
    elif len(sys.argv) > 2 and sys.argv[1] == "queue":
        name = sys.argv[2]
        service = sys.argv[3] if len(sys.argv) > 3 else "s3"
        args = {}
        if service == "batch":
            args["source"] = sys.argv[4]
        if service == "mediaconvert":
            args["settings"] = json.loads(Path(sys.argv[4]).read_bytes())
        jid = enqueue(name, service)
        p = ROOT / "outbox" / (jid + ".json")
        if args:
            atomic(p, encode({**json.loads(p.read_bytes()), **args}))
        print(jid)
    else:
        print(
            "queue PROJECT [s3|batch URI|events|dynamo|lambda|mediaconvert SETTINGS.json] or run"
        )
