# Optional AWS bridge

The workstation does not start a cloud worker. Disk → Queue S3 backup adds a local request. Only an explicit worker run with ELI_AWS=1 processes the outbox. Running jobs can incur charges and transmit private media. Inspect pending JSON files under your workspace's outbox/ before enabling. Close the project or use a stable copy for a consistent archive. The queue reads current files at processing time, including on retries.

Set ELI_TENANT to a stable workspace ID before starting ELI or its workers. Named tenants store files under ELI_HOME/tenants/TENANT. The default local workspace disables upload. The tenant is trusted local configuration. Only run this server on loopback. Enforce per-tenant permissions with separate AWS roles and bucket policies. No public sign-in endpoint is deployed.

Every manual save checks the last observed revision, creates an immutable manifest and appends a SHA-256 linked SQLite record and pending operation. Run `python3 eli_saas_core.py Session` to verify the chain. Append `sync` with ELI_AWS=1 and ELI_BUCKET configured to upload only referenced hashed media and snapshot manifests, skipping assets with matching metadata. Interrupted jobs remain pending. Each revision publishes its manifest last. SQLite uses WAL and a 10-second busy timeout. Sync never holds a database transaction during network I/O. Autosave and navigation through history do not increment the revision counter. A second browser must recall before overwriting a newer save.

Revision sync is separate from the archive outbox. It checks the chain and drains pending revisions in order. A failed upload records attempts, error and next_attempt in ledger.sqlite's pending table and exits with an error. Run sync again when due. A delayed or failed revision stops later revisions for that project. After fixing a permanent or exhausted failure, run `python3 eli_saas_core.py Session retry 3` (replace 3 with the failed revision number), then run sync again. The retry command itself is local.

Use Python 3.11+, install boto3 in an isolated environment, configure a named AWS profile, region and an existing private bucket with least-privilege access. Keep secrets outside the repository. ELI_HOME must match the server. For a POSIX shell, after reviewing the pending work, run

```sh
export AWS_PROFILE=your-profile AWS_DEFAULT_REGION=your-region
export ELI_BUCKET=your-private-bucket
ELI_AWS=1 python3 eli_aws_sync.py run
```

The S3 worker uploads selected project assets (JSON, WAV, FLAC, MP3, video and EDL files) under tenants/TENANT/projects/PROJECT/archives/JOB_ID/ and writes a SHA-256 manifest last. Receipts go to receipts/. This is one-way archive upload. Download the prefix to a fresh folder and check hashes before opening a restored project.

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

Configure ELI_BUCKET for the worker even for non-S3 jobs. Queueing sends no requests. The worker runs independently of playback. It does not provision AWS resources, manage Cognito users, supply a GPU container or track remote jobs through completion.
