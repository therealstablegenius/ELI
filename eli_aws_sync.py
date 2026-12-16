"""Explicit separate-process cloud outbox."""

import argparse, os, uuid, json, random, re, time
from contextlib import contextmanager
from eli_saas_core import (
    workspace_root, scope, cloud_scope, prefix, aws_client, transient, retry_time, MAX_ATTEMPTS,
    upload_asset, metric, digest,
)
from pathlib import Path
from core.disk_store import atomic, encode

ROOT = workspace_root()


SERVICES = ["s3", "batch", "events", "dynamo", "lambda", "mediaconvert",
            "transcribe", "polly", "bedrock", "rekognition", "comprehend",
            "translate", "textract", "sqs", "sns", "stepfunctions"]
# Services whose job carries an S3 source URI that must stay inside the project prefix.
SOURCE_SERVICES = {"batch", "transcribe", "rekognition", "textract"}
# Services whose job carries a settings JSON document (text/model parameters).
SETTINGS_SERVICES = {"mediaconvert", "polly", "bedrock", "comprehend", "translate"}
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

    if job["service"] in SOURCE_SERVICES and not inside(job.get("source")):
        raise ValueError(job["service"] + " source outside project")
    if job["service"] in SETTINGS_SERVICES - {"mediaconvert"} and not isinstance(job.get("settings"), dict):
        raise ValueError(job["service"] + " settings must be a JSON object")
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
        name=name, service=service, id=job, op_id=job, tenant_id=tenant, project_id=project
    )
    if service in SOURCE_SERVICES:
        record["source"] = source
    if service in SETTINGS_SERVICES:
        record["settings"] = settings
    bucket = os.getenv("ELI_BUCKET")
    check_scope(record, bucket)
    # One atomic write: a worker never sees a job without its source or settings.
    atomic(OUTBOX / (job + ".json"), encode(record))
    return job


def archive(s3, bucket, root, prefix, op_id):
    # A lost receipt must not mutate an already complete backup on replay.
    try:
        head = s3.head_object(Bucket=bucket, Key=prefix + "manifest.json")
        if head.get("Metadata", {}).get("op_id") == op_id:
            return
    except Exception as exc:
        if getattr(exc, "response", {}).get("Error", {}).get("Code") not in {
            "404", "NoSuchKey", "NotFound"
        }:
            raise
    if not (root / "project.json").is_file():
        raise ValueError("Missing project")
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
        groups = {part.lower() for part in p.relative_to(root).parts[:-1]}
        if (groups & {"proxy", "proxies", "preview", "previews"}
                or ".proxy." in p.name.lower() or ".preview." in p.name.lower()
                or p.suffix.lower() == ".mp3"):
            target = "previews/" + rel
        elif p.suffix.lower() in {".wav", ".flac"}:
            target = "masters/" + rel
        else:
            target = "project/" + rel
        expected = p.stem if re.fullmatch("[a-f0-9]{64}", p.stem) else None
        checksum = upload_asset(s3, bucket, prefix + target, p, expected)
        entries.append({"path": rel, "object": target, "sha256": checksum})
    manifest = encode(entries)
    s3.put_object(Bucket=bucket, Key=prefix + "manifest.json", Body=manifest,
                  Metadata={"op_id": op_id, "sha256": digest(manifest)})


def claim(path, clock=time.time):
    """Atomically move a job into working/. Only one worker can win the rename."""
    WORKING.mkdir(parents=True, exist_ok=True)
    target = WORKING / path.name
    if target.exists():
        return None
    try:
        os.rename(path, target)
        now = clock()
        os.utime(target, (now, now))
    except FileNotFoundError:
        return None
    return target


def dispatch(j, client, bucket):
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", j.get("name", "")) or not re.fullmatch(
        "[a-f0-9]{32}", j.get("id", "")
    ):
        raise ValueError("Bad job")
    tenant, project = cloud_scope(ROOT / j["name"])
    if (j["tenant_id"], j["project_id"]) != (tenant, project):
        raise ValueError("Outbox tenant or project mismatch")
    if j["service"] not in SERVICES:
        raise ValueError("Unknown service")
    check_scope(j, bucket)
    if not bucket:
        raise OSError("Set ELI_BUCKET")
    base = prefix(tenant, project)
    key = base + "archives/" + j["id"] + "/"
    s = j["service"]
    j["uri"] = "s3://" + bucket + "/" + key
    if s == "s3":
        archive(client("s3"), bucket, ROOT / j["name"], key, j["id"])
    elif s == "batch":
        j["remote"] = client("batch").submit_job(
            jobName="ELI-" + j["id"],
            jobQueue=os.environ["ELI_QUEUE"],
            jobDefinition=os.environ["ELI_JOB"],
            parameters={"project": j["source"]},
        )["jobId"]
    elif s == "events":
        response = client("events").put_events(
            Entries=[
                dict(
                    Source="eli.studio",
                    DetailType="ELI Project",
                    Detail=json.dumps(j),
                )
            ]
        )
        if response["FailedEntryCount"]:
            code = response.get("Entries", [{}])[0].get("ErrorCode")
            if code in ("InternalFailure", "ThrottlingException"):
                raise OSError(code)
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
    elif s == "transcribe":
        j["remote"] = client("transcribe").start_transcription_job(
            TranscriptionJobName="ELI-" + j["id"],
            LanguageCode=os.getenv("ELI_LANGUAGE", "en-US"),
            Media={"MediaFileUri": j["source"]},
            OutputBucketName=bucket, OutputKey=key + "transcript.json",
        )["TranscriptionJob"]["TranscriptionJobName"]
    elif s == "polly":
        j["remote"] = client("polly").start_speech_synthesis_task(
            Text=j["settings"].get("text", ""), VoiceId=j["settings"].get("voice", "Joanna"),
            OutputFormat="mp3", OutputS3BucketName=bucket, OutputS3KeyPrefix=key,
        )["SynthesisTask"]["TaskId"]
    elif s == "bedrock":
        response = client("bedrock-runtime").invoke_model(
            modelId=os.environ["ELI_MODEL"], body=encode(j["settings"]),
            contentType="application/json", accept="application/json")
        j["remote"] = response.get("ResponseMetadata", {}).get("RequestId", "bedrock")
    elif s == "rekognition":
        obj = j["source"].split("/", 3)
        j["remote"] = client("rekognition").start_label_detection(
            Video={"S3Object": {"Bucket": obj[2], "Name": obj[3]}},
            JobTag="ELI-" + j["id"])["JobId"]
    elif s == "comprehend":
        j["remote"] = client("comprehend").detect_sentiment(
            Text=j["settings"].get("text", ""), LanguageCode=os.getenv("ELI_LANGUAGE", "en")[:2]
        )["Sentiment"]
    elif s == "translate":
        j["remote"] = client("translate").translate_text(
            Text=j["settings"].get("text", ""),
            SourceLanguageCode=j["settings"].get("from", "auto"),
            TargetLanguageCode=j["settings"].get("to", "en"))["TranslatedText"][:200]
    elif s == "textract":
        obj = j["source"].split("/", 3)
        j["remote"] = client("textract").start_document_text_detection(
            DocumentLocation={"S3Object": {"Bucket": obj[2], "Name": obj[3]}},
            JobTag="ELI-" + j["id"])["JobId"]
    elif s == "sqs":
        j["remote"] = client("sqs").send_message(
            QueueUrl=os.environ["ELI_QUEUE_URL"], MessageBody=json.dumps(j))["MessageId"]
    elif s == "sns":
        j["remote"] = client("sns").publish(
            TopicArn=os.environ["ELI_TOPIC"], Subject="ELI Studio project",
            Message=json.dumps(j))["MessageId"]
    elif s == "stepfunctions":
        j["remote"] = client("stepfunctions").start_execution(
            stateMachineArn=os.environ["ELI_STATE_MACHINE"], name="ELI-" + j["id"],
            input=json.dumps(j))["executionArn"]
    return j


STALE_SECONDS = 30
TOKEN_WINDOW = 55


@contextmanager
def worker_lock():
    """One dispatcher per workspace. OS releases the lock on exit or crash."""
    OUTBOX.mkdir(parents=True, exist_ok=True)
    with (OUTBOX / ".worker.lock").open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        except PermissionError:
            if os.name != "nt":
                raise
            yield False
        else:
            yield True


def read_job(path):
    raw = path.read_bytes()
    try:
        job = json.loads(raw)
        if isinstance(job, dict):
            encode(job)
            return job
    except (ValueError, RecursionError):
        pass
    return {"raw": raw.decode("utf-8", "replace")}


def move(path, dest, job):
    """Rewrite in place, then atomically publish to the destination queue."""
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / path.name
    if target.exists():
        raise FileExistsError(target)
    atomic(path, encode(job))
    path.rename(target)


def stale(path, now):
    return now - path.stat().st_mtime >= STALE_SECONDS


def status(clock=time.time):
    result = dict(queued=0, working=0, failed=0, stale=[], next_attempt={})
    for folder, key in ((OUTBOX, "queued"), (WORKING, "working"), (FAILED, "failed")):
        for path in sorted(folder.glob("*.json")):
            try:
                if folder == WORKING and stale(path, clock()):
                    result["stale"].append(path.stem)
                if folder == OUTBOX:
                    due = read_job(path).get("next_attempt")
                    if due:
                        result["next_attempt"][path.stem] = due
                result[key] += 1
            except FileNotFoundError:
                continue
    return result


def retry(job_id, *, working=False, clock=time.time):
    if not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("Bad job ID")
    with worker_lock() as acquired:
        if not acquired:
            raise ValueError("Worker busy")
        path = (WORKING if working else FAILED) / (job_id + ".json")
        if working and not stale(path, clock()):
            raise ValueError("Job is not stale")
        if (ROOT / "receipts" / path.name).exists():
            raise ValueError("Job already has a receipt")
        job = read_job(path)
        job.setdefault("op_id", job.get("id"))
        for key in ("attempts", "next_attempt", "error", "last_error", "started"):
            job.pop(key, None)
        move(path, OUTBOX, job)


def recover(clock):
    recovered = 0
    for path in sorted(WORKING.glob("*.json")):
        now = clock()
        if not stale(path, now):
            continue
        if (ROOT / "receipts" / path.name).exists():
            path.unlink()
            continue
        job = read_job(path)
        if "error" in job:
            move(path, FAILED, job)
            continue
        # MediaConvert only de-duplicates tokens for one minute.
        started = job.get("started")
        token_valid = (job.get("service") == "mediaconvert"
                       and type(started) in (float, int)
                       and 0 <= now - started < TOKEN_WINDOW)
        if job.get("service") == "s3" or token_valid:
            move(path, OUTBOX, job)
            recovered += 1
    return recovered


def run(client=None):
    return process(client)[0]


def process(client=None, *, clock=time.time, jitter=random.random):
    """Return (summary, failed_count), including attempts scheduled for retry."""
    if os.getenv("ELI_AWS") != "1":
        return "Local only • queue unchanged", 0
    with worker_lock() as acquired:
        if not acquired:
            return "Worker busy • queue unchanged", 0
        return _process(client or aws_client, clock, jitter)


def _process(client, clock, jitter):
    bucket = os.environ.get("ELI_BUCKET")
    done = failed = delayed = 0
    recovered = recover(clock)
    for path in sorted(OUTBOX.glob("*.json")):
        job = read_job(path)
        due = job.get("next_attempt", 0)
        attempts = job.get("attempts", 0)
        valid = (type(due) in (float, int) and due >= 0
                 and type(attempts) is int and 0 <= attempts < MAX_ATTEMPTS
                 and job.get("id") == path.stem and job.get("op_id", path.stem) == path.stem)
        if valid and due > clock():
            continue
        working = claim(path, clock)
        if working is None:
            continue
        started_at = time.monotonic()
        job.setdefault("op_id", path.stem)
        key = job.get("tenant_id"), job.get("project_id")
        try:
            if not valid:
                attempts = 0
                raise ValueError("Bad job metadata")
            def prepare(service):
                # Keep SDK startup (including a missing SDK) outside the token window.
                provider = client(service)
                if service != "mediaconvert":
                    return provider
                started = job.setdefault("started", clock())
                if not 0 <= clock() - started < TOKEN_WINDOW:
                    raise ValueError("Token window expired; check AWS before retry")
                atomic(working, encode(job))
                now = clock()
                os.utime(working, (now, now))
                return provider

            payload = {k: v for k, v in job.items() if k not in
                       {"attempts", "next_attempt", "last_error", "error", "started"}}
            receipt = dispatch(payload, prepare, bucket)
        except Exception as exc:
            metric("job_failure", key, None, path.stem, error_type=type(exc).__name__,
                   latency_ms=round(1000 * (time.monotonic() - started_at)))
            failed += 1
            job["attempts"] = attempts + 1
            job["last_error"] = (type(exc).__name__ + ": " + str(exc))[:500]
            if transient(exc) and job["attempts"] < MAX_ATTEMPTS:
                job["next_attempt"] = retry_time(job["attempts"], clock, jitter)
                move(working, OUTBOX, job)
                delayed += 1
            else:
                job.pop("next_attempt", None)
                job["error"] = job["last_error"]
                move(working, FAILED, job)
            continue
        atomic(ROOT / "receipts" / working.name, encode(receipt))
        working.unlink()
        done += 1
        metric("job_success", key, None, path.stem,
               latency_ms=round(1000 * (time.monotonic() - started_at)))
    summary = f"Outbox processed • {done} sent • {failed} failed • {delayed} scheduled for retry"
    if failed > delayed:
        summary += " • see outbox/failed"
    if recovered:
        summary += f" • {recovered} stale recovered"
    remaining = status(clock)
    metric("job_outbox", (os.getenv("ELI_TENANT", "local"), None), None, None,
           outbox_depth=remaining["queued"], working=remaining["working"], failed=remaining["failed"])
    if remaining["working"]:
        summary += f' • {remaining["working"]} in outbox/working; check AWS before requeue'
    if remaining["stale"]:
        summary += " • stale: " + ", ".join(remaining["stale"])
    return summary, failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    for cmd in ("retry", "requeue"):
        commands.add_parser(cmd).add_argument("job_id")
    commands.add_parser("run").add_argument("--watch", type=int, metavar="SECONDS")
    queue = commands.add_parser("queue")
    queue.add_argument("name")
    queue.add_argument("service", nargs="?", choices=SERVICES, default="s3")
    queue.add_argument("argument", nargs="?")
    args = parser.parse_args(argv)
    if args.command == "status":
        print(json.dumps(status(), indent=2))
    elif args.command in ("retry", "requeue"):
        try:
            retry(args.job_id, working=args.command == "requeue")
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print("Queued", args.job_id)
    elif args.command == "queue":
        if args.service in SOURCE_SERVICES | SETTINGS_SERVICES and not args.argument:
            parser.error(args.service + " needs an argument")
        settings = json.loads(Path(args.argument).read_bytes()) if args.service in SETTINGS_SERVICES else None
        source = args.argument if args.service in SOURCE_SERVICES else None
        print(enqueue(args.name, args.service, source, settings))
    else:
        if args.watch is not None and args.watch < 1:
            parser.error("--watch requires a positive number of seconds")
        while True:
            result, failures = process()
            print(result, flush=True)
            if not args.watch:
                return int(bool(failures))
            time.sleep(args.watch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
