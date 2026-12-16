from eli_saas_core import workspace_root
from eli_saas_core import scope, prefix

"""Explicit separate-process cloud outbox. No import from the audio server."""

import argparse, os, uuid, json, hashlib, sqlite3, re
from pathlib import Path
from core.disk_store import atomic, encode

ROOT = workspace_root()


SERVICES = ["s3", "batch", "events", "dynamo", "lambda", "mediaconvert"]
# Keep in step with the import bridge (eli_github_bridge.py) so imported audio is archived.
ARCHIVED = {".json", ".wav", ".flac", ".mp3", ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".edl"}
OUTBOX = ROOT / "outbox"
WORKING = OUTBOX / "working"
FAILED = OUTBOX / "failed"


def s3_strings(value):
    """Every string inside a MediaConvert settings document that names a location."""
    if isinstance(value, dict):
        for v in value.values():
            yield from s3_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from s3_strings(v)
    elif isinstance(value, str) and "://" in value:
        yield value


def check_scope(job, bucket=None):
    """Reject Batch sources and MediaConvert inputs/outputs outside this project.

    With a known bucket the location must sit under s3://BUCKET/tenants/T/projects/P/.
    When queueing without ELI_BUCKET set, any bucket is allowed but the project
    prefix is still required; the worker repeats the check with the real bucket.
    """
    base = prefix(job["tenant_id"], job["project_id"])
    bucket_part = re.escape(bucket) if bucket else "[a-z0-9.-]{3,63}"
    pattern = re.compile("s3://" + bucket_part + "/" + re.escape(base) + r"[^\s]*")

    def inside(uri):
        return (
            isinstance(uri, str)
            and pattern.fullmatch(uri) is not None
            and "/../" not in uri
            and "/./" not in uri
        )

    if job["service"] == "batch" and not inside(job.get("source")):
        raise ValueError("Batch source outside project")
    if job["service"] == "mediaconvert":
        settings = job.get("settings")
        if not isinstance(settings, dict):
            raise ValueError("MediaConvert settings must be a JSON object")
        locations = list(s3_strings(settings))
        if not locations:
            raise ValueError("MediaConvert settings name no S3 input or output")
        for uri in locations:
            if not inside(uri):
                raise ValueError("MediaConvert location outside project: " + uri)


def enqueue(name, service="s3", source=None, settings=None):
    if (
        not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name)
        or not (ROOT / name / "project.json").is_file()
    ):
        raise ValueError("Save project first")
    if service not in SERVICES:
        raise ValueError("Unknown target")
    tenant, project = scope(ROOT / name)
    job = uuid.uuid4().hex
    record = dict(
        name=name, service=service, id=job, tenant_id=tenant, project_id=project
    )
    if service == "batch":
        record["source"] = source
    if service == "mediaconvert":
        record["settings"] = settings
    bucket = os.getenv("ELI_BUCKET")
    check_scope(record, bucket)
    # One atomic write: a worker never sees a job without its source or settings.
    atomic(OUTBOX / (job + ".json"), encode(record))
    return job


def archive(s3, bucket, root, prefix):
    entries = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if (
            p.is_symlink()
            or not p.is_file()
            or p.suffix.lower()
            not in ARCHIVED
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


def claim(path):
    """Atomically move a job into working/. Only one worker can win the rename."""
    WORKING.mkdir(parents=True, exist_ok=True)
    target = WORKING / path.name
    try:
        os.rename(path, target)
    except FileNotFoundError:
        return None
    return target


def dispatch(j, client, bucket):
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", j.get("name", "")) or not re.fullmatch(
        "[a-f0-9]{32}", j.get("id", "")
    ):
        raise ValueError("Bad job")
    tenant, project = scope(ROOT / j["name"])
    if tenant == "local" or (j["tenant_id"], j["project_id"]) != (tenant, project):
        raise ValueError("Outbox tenant or project mismatch")
    if j["service"] not in SERVICES:
        raise ValueError("Unknown service")
    check_scope(j, bucket)
    base = prefix(tenant, project)
    key = base + "archives/" + j["id"] + "/"
    s = j["service"]
    j["uri"] = "s3://" + bucket + "/" + key
    if s == "s3":
        archive(client("s3"), bucket, ROOT / j["name"], key)
    elif s == "batch":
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
            Item={k: {"S": v} for k, v in j.items() if isinstance(v, str)},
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
    return j


def run(client=None):
    return process(client)[0]


def process(client=None):
    """Return (summary, failed_count)."""
    if os.getenv("ELI_AWS") != "1":
        return "Local only • queue unchanged", 0
    if client is None:
        import boto3
        from botocore.config import Config

        cfg = Config(connect_timeout=4, read_timeout=60, retries={"max_attempts": 2})
        client = lambda service: boto3.client(service, config=cfg)
    bucket = os.environ["ELI_BUCKET"]
    done, failed = 0, 0
    stuck = sorted(WORKING.glob("*.json")) if WORKING.is_dir() else []
    for path in sorted(OUTBOX.glob("*.json")):
        working = claim(path)
        if working is None:
            continue  # another worker claimed it
        try:
            j = dispatch(json.loads(working.read_bytes()), client, bucket)
        except Exception as e:
            failed += 1
            try:
                record = json.loads(working.read_bytes())
            except Exception:
                record = {"raw": working.read_bytes().decode("utf-8", "replace")}
            record["error"] = type(e).__name__ + ": " + str(e)
            atomic(FAILED / working.name, encode(record))
            working.unlink()
            continue
        atomic(ROOT / "receipts" / working.name, encode(j))
        working.unlink()
        done += 1
    summary = f"Outbox processed • {done} sent • {failed} failed"
    if failed:
        summary += " • see outbox/failed"
    if stuck:
        summary += (
            f" • {len(stuck)} in outbox/working (another worker or an interrupted run); check AWS before"
            " moving them back to outbox"
        )
    return summary, failed


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["run"]:
        result, failures = process()
        print(result)
        sys.exit(1 if failures else 0)
    elif len(sys.argv) > 2 and sys.argv[1] == "queue":
        name = sys.argv[2]
        service = sys.argv[3] if len(sys.argv) > 3 else "s3"
        args = {}
        if service in ("batch", "mediaconvert") and len(sys.argv) < 5:
            sys.exit(service + " needs an argument")
        if service == "batch":
            args["source"] = sys.argv[4]
        if service == "mediaconvert":
            args["settings"] = json.loads(Path(sys.argv[4]).read_bytes())
        print(enqueue(name, service, **args))
    else:
        print(
            "queue PROJECT [s3|batch URI|events|dynamo|lambda|mediaconvert SETTINGS.json] or run"
        )
