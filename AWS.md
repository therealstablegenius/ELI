# Optional AWS bridge

The workstation does not start a cloud worker. Disk → Queue S3 backup adds a local request. Only an explicit worker run with ELI_AWS=1 processes the outbox. Running jobs can incur charges and transmit private media. Inspect pending JSON files under your workspace's outbox/ before enabling. Close the project or use a stable copy for a consistent archive. The queue reads current files at processing time, including on retries.

Set ELI_TENANT to a stable workspace ID before starting ELI or its workers. Named tenants store files under ELI_HOME/tenants/TENANT. The default local workspace disables upload. The tenant is trusted local configuration. Only run this server on loopback. Enforce per-tenant permissions with separate AWS roles and bucket policies. Hosted team folders under ELI_TEAM_HOME (default ~/ELITeams) cannot use these desktop workers. Keep the two roots separate.

Every manual save checks the last observed revision, creates an immutable manifest and appends a SHA-256 linked SQLite record and pending operation. Run `python3 eli_saas_core.py Session` to verify the chain. Append `sync` with ELI_AWS=1 and ELI_BUCKET configured to upload only referenced hashed media and snapshot manifests, skipping assets with matching metadata. Interrupted jobs remain pending. Each revision publishes its manifest last. SQLite uses WAL and a 10-second busy timeout. Sync never holds a database transaction during network I/O. Autosave and navigation through history do not increment the revision counter. A second browser must recall before overwriting a newer save.

The SQLite pending table is the transactional revision outbox. The history insert and pending insert commit or roll back together. The op_id is the ledger hash (pending.id), exposed under both names in status. Replaying a successful operation acknowledges the same head without creating another revision. The file-based queue is separate and only for explicitly requested archives or compute jobs. Its op_id is the job UUID, unchanged across retries. No save depends on a file queue or calls AWS. Runtime integrations can request `eli_saas_core.submit_sync(runtime, project, fork=False)` to submit an explicit sync to the desktop background pool. This requires cloud opt-in and an existing named workspace, and does not enable scheduled uploads.

Set `ELI_LOG=info` to emit compact JSON diagnostics to stderr, including ledger_commit, sync_success, sync_failure, sync_conflict, job_success, job_failure and job_outbox. Logs include tenant, project ID, revision, op_id, duration_ms and queue depth where applicable. Revision depth during a run refers to the verified work batch, not concurrent new saves. Errors report exception types rather than payloads. Logging is quiet by default.

Revision sync is separate from the archive outbox. It checks the chain and drains pending revisions in order. A failed upload records attempts, error and next_attempt in ledger.sqlite's pending table and exits with an error. Run sync again when due. A delayed or failed revision stops later revisions for that project. After fixing a permanent or exhausted failure, run `python3 eli_saas_core.py Session retry 3` (replace 3 with the failed revision number), then run sync again. The retry command itself is local.

## Revision publication contract

Run `python3 eli_saas_core.py Session status` (or omit status) to verify and print the local head, pending and failed rows, and conflicts. This reads only local data, including the remote revision and hash observed at the time of a conflict. To publish, run `ELI_AWS=1 python3 eli_saas_core.py Session sync` with the profile, region, tenant and bucket configured. No background sync is started.

The main-line prefix is `tenants/TENANT/projects/PROJECT/`. PROJECT is the first 32 lowercase hex characters of SHA-256 over the UTF-8 project folder name. The following paths are relative to the prefix:

1. Each save inserts a history record and pending row together. Newly encoded records have schema_version 1, tenant_id, project_id, revision, base_revision, previous, action, ref and time_ns. The revision is a positive integer, base_revision is revision minus one, previous is the prior ledger hash or GENESIS, and ref identifies the immutable version manifest. The ledger hash is SHA-256 over the exact stored record bytes, not the manifest. Old records without schema_version or base_revision verify as version 1 with an inferred base. Opening the database backfills pending.base_revision without rewriting historical bytes. Unknown explicit versions fail verification.
2. Read `head.json` with its ETag. A head contains schema_version 1, tenant_id, project_id, revision and hash. A missing key represents revision 0 and GENESIS. A permission error is not a missing key. An exact match of the proposed revision and hash acknowledges a prior success with no upload. Otherwise both the remote revision and hash must equal the local base_revision and previous. A missing head for an already-synced legacy base also fails this test. Never infer authority from object listings.
3. For a matching base, verify the referenced hashes and upload assets under their content-addressed paths. Skip assets with matching sha256 metadata. Store exact ledger bytes at `records/HASH.json`, then write the version manifest at `revisions/REVISION/HASH.json` last among snapshot objects. None of these objects alone publishes a revision.
4. Publish by replacing `head.json` with a conditional PutObject: If-None-Match: * for genesis, otherwise If-Match with the exact ETag read above. Readers follow the head, never the largest key. Require a recent boto3/botocore and a backend that enforces conditional puts. A missing ETag or rejected conditional parameter stops publication; there is no unconditional fallback. A backend that silently ignores conditions is unsupported. A crash before publication can leave unreferenced immutable objects; retrying is safe. On a 409/412 race, reread the winner. An identical revision and hash is success, an unchanged base is retryable, and a different line is a conflict.
5. A conflict records local revision, base_revision, remote_revision and remote_hash in pending with status conflict. Sync exits 2, leaving local work intact and later revisions paused only for this project. Neither normal retry nor subsequent saves overwrite that head. There is no automatic merge.

To preserve a separate cloud copy explicitly, run `ELI_AWS=1 python3 eli_saas_core.py Session sync --fork`. This exports the entire verified local history to `forks/LOCAL_TIP_HASH/` under the main prefix using the same publication rules. The main head and all main-line pending states, including the conflict, stay unchanged. This is a manual export, not a second scheduled queue. Rerun after interruption to resume at the matching fork head. A new local tip selects a new fork. Legacy uploads without a head can be preserved via this path rather than silently declaring them current.

The desktop page can poll `POST /sync_status` with `{"name":"Session"}` under the normal local origin rules. This is a read-only SQLite snapshot, not a live AWS probe or full chain verification. State is empty, pending, failed, synced or conflict_fork_required. The response includes local_tip, the remote_head observed at conflict (otherwise null), the number of pending rows excluding conflicts and failures, and the earliest conflicting operation. Keep local requires no action. To export a fork, review the suggested shell command and run it explicitly using the same tenant, workspace and AWS configuration. Status polling never starts jobs.

## Archive and compute jobs

Use Python 3.11+, install boto3 in an isolated environment, configure a named AWS profile, region and an existing private bucket with least-privilege access. Keep secrets outside the repository. ELI_HOME must match the server. For a POSIX shell, after reviewing the pending work, run

```sh
export AWS_PROFILE=your-profile AWS_DEFAULT_REGION=your-region
export ELI_BUCKET=your-private-bucket
ELI_AWS=1 python3 eli_aws_sync.py run
```

The S3 worker uploads selected project assets (JSON, WAV, FLAC, MP3, video and EDL files) under tenants/TENANT/projects/PROJECT/archives/JOB_ID/ and writes a SHA-256 manifest last. Its op_id metadata prevents replay from modifying a completed archive whose local receipt was lost. Receipts go to receipts/. This is one-way archive upload. New archives store lossless WAV and FLAC under masters/, MP3 and marked previews or proxies under previews/, and everything else under project/. To restore into a fresh folder, read manifest.json, download each entry's object relative to the archive prefix (use path for older entries without object), restore to its original relative path, and check sha256 before opening. The separate revision protocol preserves content-addressed samples/ masters and media/ originals without including generated .proxy.mp4 caches.

Both workers hash assets before upload, verify content-addressed names, request SHA-256 transfer checksums, and compare SHA-256 metadata and available object length via HeadObject after upload. This compares metadata, not an independent download. Use a profile with permission to read metadata and distinguish missing keys. Transfers of at least 8 MiB use boto3 managed multipart uploads with an 8 MiB threshold and chunk size and two transfer threads. A failed upload restarts from byte zero on retry; completed matching assets are skipped. The publication marker is written only after all assets verify. Configure a bucket lifecycle rule to abort incomplete multipart uploads left by hard process exits.

## Retry and recovery

Both workers retry network failures, timeouts, throttling, server errors and missing SDK or credentials. Delays start at 30 seconds and double with 0–25% random jitter, capped at one hour. The eighth unsuccessful attempt is terminal. Invalid jobs, scope violations and access denials fail immediately. A timeout can occur after AWS accepts work: design consumers to deduplicate using the job ID. Do not assume exactly-once delivery.

- `python3 eli_aws_sync.py status` reports local queue counts, next retry times (Unix seconds by job ID), and stale working IDs. No AWS connection is needed.
- `ELI_AWS=1 python3 eli_aws_sync.py run` claims each due job by rename into outbox/working/. A workspace lock prevents another dispatcher or manual retry from racing a live worker. Queuing new jobs does not take this lock. Retryable failures return to outbox/ with attempts, next_attempt and last_error. Terminal failures move to outbox/failed/. Other jobs continue. A single pass exits 1 if any attempt failed, including deferred retries. Append `--watch 15` to repeat 15 seconds after each pass until stopped.
- `python3 eli_aws_sync.py retry JOB_ID` resets a failed job and queues it locally. Fix the cause first. Check AWS before resubmitting any job that could already have run.
- A working file at least 30 seconds old is reported as stale, even if a long upload is still running. Only a worker that acquires the lock can recover it. A matching receipt suppresses resubmission. S3 archives resume at the same keys. MediaConvert reuses the job ID as ClientRequestToken only when the recorded first submission is less than 55 seconds old. An expired token on a scheduled retry fails for manual review.
- `python3 eli_aws_sync.py requeue JOB_ID` resets a stale working job after you check AWS and confirm a resend is appropriate. Interrupted Batch, Lambda, EventBridge, DynamoDB and MediaConvert outside the recorded token window are never automatically requeued from working/. Use the ID without the .json suffix. This command does not contact AWS.

Queue extra jobs with `python3 eli_aws_sync.py queue Session SERVICE [ARGUMENT]`. These adapters require your existing infrastructure and have not been exercised against live AWS.

| Service | Configuration |
| --- | --- |
| s3 | ELI_BUCKET, default service |
| batch | ELI_QUEUE and ELI_JOB, pass the uploaded S3 URI under the project prefix as argument. Job definition consumes the project parameter. |
| mediaconvert | ELI_ROLE and path to a reviewed MediaConvert settings JSON as argument. Every s3:// input and destination must sit under the project prefix. |
| events | Default EventBridge bus |
| dynamo | ELI_TABLE with string primary key id |
| lambda | ELI_FUNCTION, asynchronous event |
| transcribe | S3 URI argument under the project prefix; ELI_LANGUAGE (default en-US). Transcript lands in the archive prefix. |
| polly | Settings JSON argument {"text": "...", "voice": "Joanna"}; MP3 written to the archive prefix. |
| bedrock | ELI_MODEL plus settings JSON argument (the model request body). |
| rekognition | S3 video URI argument under the project prefix; label detection job. |
| comprehend | Settings JSON argument {"text": "..."}; sentiment. |
| translate | Settings JSON argument {"text": "...", "from": "auto", "to": "en"}. |
| textract | S3 document URI argument under the project prefix; text detection job. |
| sqs | ELI_QUEUE_URL; project event message. |
| sns | ELI_TOPIC; project event notification. |
| stepfunctions | ELI_STATE_MACHINE; execution named after the job. |

Configure ELI_BUCKET for the worker even for non-S3 jobs. Queueing sends no requests. The worker runs independently of playback. It does not provision AWS resources, manage Cognito users, supply a GPU container or track remote jobs through completion.
