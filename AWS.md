# Optional AWS bridge

The workstation does not start a cloud worker. Disk → Queue S3 backup adds a local request. Only an explicit worker run with ELI_AWS=1 processes the outbox. Running jobs can incur charges and transmit private media. Inspect pending JSON files under ELI_HOME/outbox before enabling. Close the project or use a stable copy for a consistent archive. The queue reads current files at processing time.

Use Python 3.11+, install boto3 in an isolated environment, configure a named AWS profile, region and an existing private bucket with least-privilege access. Keep secrets outside the repository. ELI_HOME must match the server. For a POSIX shell, after reviewing the pending work, run

```sh
export AWS_PROFILE=your-profile AWS_DEFAULT_REGION=your-region
export ELI_BUCKET=your-private-bucket
ELI_AWS=1 python3 eli_aws_sync.py run
```

The worker uploads selected project assets under eli/JOB_ID/ and writes a SHA-256 manifest last. Receipts go to receipts/. Failed jobs remain queued. Inspect remote status before retrying because an interrupted submission may have succeeded. This is one-way archive upload. Download the prefix to a fresh folder and check hashes before opening a restored project.

Queue extra jobs with `python3 eli_aws_sync.py queue Session SERVICE [ARGUMENT]`. These adapters require your existing infrastructure and have not been exercised against live AWS.

| Service | Configuration |
| --- | --- |
| s3 | ELI_BUCKET, default service |
| batch | ELI_QUEUE and ELI_JOB, pass the uploaded S3 URI as argument. Job definition consumes the project parameter. |
| mediaconvert | ELI_ROLE and path to a reviewed MediaConvert settings JSON as argument |
| events | Default EventBridge bus |
| dynamo | ELI_TABLE with string primary key id |
| lambda | ELI_FUNCTION, asynchronous event |

Configure ELI_BUCKET for the worker even for non-S3 jobs. Queueing sends no requests. The worker runs independently of playback. It does not provision AWS resources, manage Cognito users, supply a GPU container or track remote jobs through completion.
