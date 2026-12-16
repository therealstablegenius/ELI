# Optional AWS bridge

The workstation does not start a cloud worker. Disk → Queue S3 backup adds a local request. Only an explicit worker run with ELI_AWS=1 processes the outbox. Running jobs can incur charges and transmit private media. Inspect pending JSON files under ELI_HOME/outbox before enabling. Close the project or use a stable copy for a consistent archive. The queue reads current files at processing time.

Set ELI_TENANT to a stable workspace ID before starting ELI or its workers. Named tenants store files under ELI_HOME/tenants/TENANT. The default local workspace disables upload. The tenant is trusted local configuration. Only run this server on loopback. Enforce per-tenant permissions with separate AWS roles and bucket policies. No public sign-in endpoint is deployed.

Every manual save checks the last observed revision, creates an immutable manifest and appends a SHA-256 linked SQLite record and pending operation. Run `python3 eli_saas_core.py Session` to verify the chain. Append `sync` with ELI_AWS=1 and ELI_BUCKET configured to upload only the referenced hashed media and snapshot manifests, skipping assets with matching metadata. Interrupted jobs remain pending. Each revision publishes its manifest last. The disk manifest and database are separate writes. Recover from version files after a crash between them. Autosave and navigation through history do not increment the revision counter. A second browser must recall before overwriting a newer save.

Use Python 3.11+, install boto3 in an isolated environment, configure a named AWS profile, region and an existing private bucket with least-privilege access. Keep secrets outside the repository. ELI_HOME must match the server. For a POSIX shell, after reviewing the pending work, run

```sh
export AWS_PROFILE=your-profile AWS_DEFAULT_REGION=your-region
export ELI_BUCKET=your-private-bucket
ELI_AWS=1 python3 eli_aws_sync.py run
```

The worker uploads selected project assets (JSON, WAV, FLAC, MP3, video and EDL files) under tenants/TENANT/projects/PROJECT/archives/JOB_ID/ and writes a SHA-256 manifest last. Receipts go to receipts/. Each job is claimed by moving it to outbox/working/, so two workers never send the same job. A failed job moves to outbox/failed/ with its error and the run continues with the next job; the command exits with status 1 when any job failed. Move a file back to outbox/ to retry it. A file left in outbox/working/ means a run was interrupted or another worker is busy. Inspect remote status before moving it back because an interrupted submission may have succeeded. This is one-way archive upload. Download the prefix to a fresh folder and check hashes before opening a restored project.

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
