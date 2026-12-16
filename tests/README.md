# ELI conformance gate

Install the hosted test dependencies with `python -m pip install -r requirements-hosted.txt`. Run `bash tests/fast.sh` from the repository root with Node 24 and Python 3.11+.
To run only the shared checks:

```sh
node tests/conformance.cjs
PYTHONPATH=.:tests python3 -m unittest test_conformance test_e2e_pipeline
```

- **Node:** counts rendered frames at every tick and swung sixteenth in the real
  embedded worklet, including live BPM changes. Checks voice membership after
  choke tails, the TypeScript clock, schema constraints, and SHA-256 over raw
  canonical and ledger bytes. Never round-trip ledger nanoseconds via JS Number.
- **Types:** the Node runner generates TS fixture literals in a temporary directory
  and runs strict no-emit checks with the cached TypeScript 5 compiler. Prime once
  online with `npx -y -p typescript@5 tsc --version`. Missing offline cache prints
  SKIP; bad types fail. Runtime TS checks still run natively on Node 24.
- **Python:** checks schema/kernel limits, immutable pre-commit validation,
  canonical bytes, exact revision chains, fractional timebases and clip positions.
- **Pipeline:** exercises real save commands, staging failure, SQLite and the
  outbox, then a conditional in-memory S3 head. Checks backoff, lost acknowledgments,
  divergent edits, explicit forks, and SHA-256 through a simulated managed
  multipart transfer. It does not contact AWS, decode video or test power loss.

## Change a vector first

Every behavior change starts with a failing vector. Edit the plain JSON under
`tests/conformance/vectors/` for a choke sequence or an invariant. Each invariant
patches a fresh `project.json` fixture with dotted `set` or `drop` paths. A
`reject` pattern names the kernel failure; `semantic: true` means the shape is
valid but the kernel must reject a relationship or decoded sample boundary.
Choke hits pair a slot with the sorted multiset of surviving slots.

For generated cases edit `tests/conformance/generate.py`, run it with Python,
and review the JSON diff. It uses rational arithmetic, explicit wire strings
and SHA-256, never production code. The tests consume committed JSON without
regenerating it. Timing arrays are zero-based absolute sample deadlines; the
end of a loop is exclusive. Compute video frames directly from ticks, not from
an already rounded sample. Update implementations only after reviewing the
expected behavior, then run the full gate.

## Hosted release check

After building in the cloudflare directory, run `CHROME=/path/to/chromium python tests/launch_cloud.py` at the repository root. It starts an isolated local Worker and R2 store, tests touch playback and a second browser restoring a beat, then removes the test store. Do not provide production credentials to this test.
