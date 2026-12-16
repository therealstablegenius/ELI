# ELI scorecard: owner checklist (50 points) and pristine-sound brief (5 processes)

Independent review of `integration` at `66f576d`, judged on the code rather than on what the peers said about it. The reviewer ran every suite on a clean worktree of that commit on 2026-12-15:

| Gate | Result |
|---|---|
| `bash tests/fast.sh` | FAST GATE PASSED: 144 Python tests, every `tests/*.cjs` and `tests/*.test.mjs` suite, Worker `npm test` (billing, projects, build, domain) and the Wrangler dry run |
| `bash tests/release.sh` (Chromium 1259, FFmpeg 8.0.1) | RELEASE GATE PASSED: desktop smoke with video render, 64-track upgrade, `team_smoke.py`, `billing_ui.py`, `plugins_ui.py`, `cloud_ui.py`, `sound_quality.py`, `audio_session.py` |
| `tests/ui_touch.py` | PASS: 390x844, 1024x600, 1366x768 and 1920x1080 |
| Live check of https://eliworkstation.com | Enforced CSP, HSTS, nosniff, `X-Frame-Options: DENY`, Permissions-Policy. `/api/pack` returns 403 and `/api/projects` 401 when signed out; `/assets/plugins/studio.json` and `/studio-pack.json` return 404 |

Status key: **met** means it is implemented and a test I ran exercises it. **partly** means it is implemented, but a gap is named. **not met** means it is absent.

## A. Pristine sound (5 processes)

| # | Process | Status | Evidence | Gap |
|---|---|---|---|---|
| A1 | Master sample clock, lock-free real-time thread | met | `engine/v53.js` `Pulse.process` (line 322): one worklet clock drives the sequencer, pads and voices, with integer tick units per frame. `engine/capture.js` uses a preallocated block pool and transfers blocks without allocating. Tested by `tests/realtime.cjs` and `tests/clock*.cjs` | `postMessage(e)` for MIDI-out events allocates on the audio thread, but only when `c.send` is on |
| A2 | 32-bit float, gain staging, TPDF dither only on export | partly | Float32 voices. Dither is seeded, applied only when quantizing to 16- or 24-bit, and never stacked; 32-bit export writes IEEE float (`ELI.html` `wav()` lines 1929-2024). Pre-fader and bus peak meters exist (`v53.js` 900-905) | The master bus is always `Math.tanh(l*boost)` (`v53.js` 898), including the offline export render (`ELI.html` 3097). At -6 dBFS that adds a third harmonic 34 dB down and 0.5 dB of compression. It is not linear below the ceiling |
| A3 | Zero-crossing and micro-fade slicing | met | `ELISound.snapZero/snapCut` (`ELI.html` ~1819, `engine/sound.js` 97-160); worklet guard fade ring `fadeL/fadeR` covers release, choke and steal (`v53.js` 131, 219-231). Tested by `tests/sound_math.cjs` and `sound_quality.py` | none |
| A4 | Sample-accurate video and vocal alignment with latency compensation | met | `core/timebase.py` `ticks_to_samples` and rational fps; `eli_workspace.ts` `tickToSampleOffset` (line 120); vectors shared by `tests/conformance.cjs` and `test_conformance.py`. `latencyFrames()` plus `calibrateLatency()` cross-correlation (`ELI.html` 2157-2210) applied to vocal takes (2994) | Calibration is manual, per device |
| A5 | Lossless masters, SHA-256 content addressing | met | `core/disk_store.py` `stage/commit/atomic` (fsync, rename, directory fsync) and `put()` naming files by SHA-256; checksum verified on read (`_reader` line 348). S3 `upload_asset` checks SHA256 (`eli_saas_core.py` 67-91); R2 put with `sha256` (`cloudflare/projects.mjs`). Proxies are kept separate and pruned (`prune_proxies` line 147) | none |

## B. The 50-point checklist

### I. Timing

| # | Point | Status | Evidence | Gap |
|---|---|---|---|---|
| 1 | Master sample clock | met | `v53.js` `process()` (line 322), using `currentFrame` | none |
| 2 | Exact integer PPQN math | met | 480 PPQN with a 96 PPQN swing lattice (`v53.js` 1-8, 38). `units += bpm*(ppqn/60)` integer numerator (383). Tested by `tests/clock.cjs`, `clock_extended.cjs` | none |
| 3 | Deterministic swing shaper | met | `v53.js` 346-348 (rounded to the lattice, 50-75%); swing vectors in `tests/conformance/vectors/timing.json` | none |
| 4 | Explicit transport state machine | met | `v53.js` 45-52 (STOPPED, ARMED, PLAYING, RECORDING, SCRUBBING); `tests/contracts.cjs` | none |
| 5 | Sample-accurate event scheduling | met | Per-sample deadline loop and frame-stamped hit queue (`v53.js` 354-381) | none |
| 6 | Zero-jitter clock isolation | met | Rendering happens only in `requestAnimationFrame` (`ELI.html` 1195); the worklet posts stats only. Tested by `tests/realtime.cjs` | Legacy no-worklet fallback uses a 20 ms timer |
| 7 | Bounded lookahead scheduling | met | Lookahead is one render quantum inside the worklet, and the queue is bounded (`v53.js` 205) | none |
| 8 | Micro-fade boundary guard | met | `fadeL/fadeR` guard ring (`v53.js` 131, 222-227); `realtime.cjs` | none |
| 9 | Choke groups, no stuck voices | met | Choke and steal tails on the worklet clock (`v53.js` 245-281, commit 024027a); `tests/conformance/vectors/choke.json` | none |
| 10 | Latency-compensated punch-in | partly | Vocal takes shift by `latencyFrames` (`ELI.html` 2994) | No latency shift found for live pad hits captured in RECORDING (`latencyFrames` used only for vocal takes) |

### II. Axiom0

| # | Point | Status | Evidence | Gap |
|---|---|---|---|---|
| 11 | Pre-commit invariant gate | met | `disk_store.prepare()` calls `validate()` inside `ledger.transition` before `publish` (`core/commands.py` `execute`); `test_persistence.test_invalid_save_writes_nothing` | none |
| 12 | Pure validators over immutable snapshots | met | `core/axiom0_kernel.py` `verify/validate` (132, 302) take a dict and frames and have no I/O; `test_kernel` | none |
| 13 | Hash-chained ledger | met | `eli_saas_core.transition` (170) records `previous` and hash | none |
| 14 | Chain verifier | met | `verify_chain` (212); UI badge "Axiom0 • verified" (`ELI.html` 3537) | none |
| 15 | Monotonic revisions | met | `rev+1` under `BEGIN IMMEDIATE`, stale `expected` rejected; `test_ledger` | none |
| 16 | Canonical JSON | met | `disk_store.encode` uses sorted keys, `allow_nan=False` and compact separators (194); `vectors/canonical.json` | none |
| 17 | Typed, versioned command envelopes with preconditions | met | `core/commands.py` `Command` and `envelope` (64, 105) with `base_revision`; `test_commands`, `test_replay.test_envelope_round_trips` | none |
| 18 | Rollback-safe staging | met | `stage/commit` plus `reconcile` (399); `test_persistence.test_failure_at_every_replace_and_fsync`, `test_crash_after_commit_before_manifest_rolls_forward` | none |
| 19 | Bounded AI proposal sandboxing | met | `axiom0_kernel.proposal` (118) shares the gate with manual edits. Ollama is loopback-only unless `ELI_OLLAMA_ALLOW_REMOTE=1`, with bounded size and timeouts (`ai/ollama_bridge.py` 34-81); `test_kernel.test_proposal_and_manual_edit_share_one_gate`, `test_ollama` | none |
| 20 | Deterministic replay harness | met | `tests/test_replay.py` `test_replay_is_byte_identical` | none |

### III. Persistence

| # | Point | Status | Evidence | Gap |
|---|---|---|---|---|
| 21 | temp + fsync + rename saves | met | `disk_store.stage/commit/_sync_dir` (43-104); `test_persistence` | none |
| 22 | SHA-256 content-addressed media | met | `prepare.add`, `put`, and `REF` regex with checksum on read | none |
| 23 | Self-contained project directories | partly | `samples/`, `patterns/`, `chop_maps/` and `versions/` sit in the project folder | `_reader` falls back to the shared `../Library/` (`disk_store.py` 354), so a copied folder can miss assets |
| 24 | Transactional SQLite outbox in the commit transaction | met | `INSERT INTO pending` in the same transaction as the history insert (`eli_saas_core.py` 199); `test_ledger.test_crash_between_inserts_and_after_commit` | none |
| 25 | Idempotent op_id | met | Outbox `op_id` is the record hash (355, 375); cloud projects `X-Op-Id` replay (`projects.mjs`); `test-projects.mjs` | Desktop and hosted HTTP saves carry no client op_id; a stale revision rejects a replayed save instead |
| 26 | base_revision conflict forks | met | `Conflict` and `drain(fork=)` (252, 348); UI `conflict_fork_required` (`ELI.html` 3516); `test_ledger.test_remote_ahead_and_explicit_fork`; cloud 409 choices in `cloud_ui.py` | none |
| 27 | Backoff with jitter | met | `retry_time` (19), at most 8 attempts; `test_ledger.test_bounded_jitter` | none |
| 28 | Graceful degradation without Ollama, AWS or network | met | Ollama falls back to defaults; `core/adapters.py` `guard_adapter`; `billing_ui` "unconfigured / offline" | none |
| 29 | Chunked or multipart large transfers | met | `transfer_config` multipart (60); `test_ledger.test_managed_multipart_restart_and_post_upload_check`; Range proxy `test_proxy_range` | Cloud projects use a single put (50 MB cap) |
| 30 | Disk space and cache guardrails | met | `commands.require_space` (128), `prune_proxies` and `cache_budget`; upload limited to 8 GiB; hosted `ELI_TEAM_QUOTA_BYTES`; R2 quota | none |

### IV. UI and media

| # | Point | Status | Evidence | Gap |
|---|---|---|---|---|
| 31 | Single state store | partly | `snapshot()` and `openProject()` are the one serialization path, and `eliHost` is the module interface | Runtime state is still about 40 globals in `ELI.html` |
| 32 | Responsive form factors | met | `ui_touch.py` PASS at four sizes | none |
| 33 | Thumb-friendly touch | met | `touch-action` and 44 px targets (commit a8ca04f); `ui_touch.py` | none |
| 34 | UI rendering decoupled from the clock | met | `ELI.html` 1195: drawing happens only in rAF | none |
| 35 | Lazy loading | met | fflate, skins, `cloud.js` and `plugins.js` load on demand; hashed assets from `cloudflare/build.mjs`; `billing_ui` "lazy fflate and skins" | none |
| 36 | Unified audio, vocal and video timebase | met | `core/timebase.py`, `eli_video_timeline.py`, `tickToSampleOffset`; `test_video_timeline`, `conformance.cjs` | none |
| 37 | Proxy-first scrubbing | met | `GET /proxy/<project>/<key>` with Range (`main.py` 27); `test_proxy_range` | none |
| 38 | Keyboard, touch and controller parity | partly | `onkeydown` (`ELI.html` 1367), touch, Web MIDI in (2398) | No Gamepad API; parity is not tested |
| 39 | Honest status badges | met | `setBadge` for Axiom0, Ollama and AWS states, including `conflict_fork_required` (`ELI.html` 3516-3554); PVW • LOCAL | none |
| 40 | Strict tenant isolation | met | Hosted `team()` membership check (`hosted.py` 433) and `TestRouteAccessMatrix`. R2 `u/<customer>/p/` with strict regex; each beta claim gets its own tenant; `test-projects.mjs`, `cloud_ui.py` | none |

### V. Hygiene

| # | Point | Status | Evidence | Gap |
|---|---|---|---|---|
| 41 | One repo and build pipeline | met | `tests/fast.sh`, `tests/release.sh`, `.github/workflows/deploy.yml` and `release-check.yml`; `cloudflare/build.mjs` | none |
| 42 | Unified runtime factory | met | `core/startup.py` `create_eli_runtime` (426) and `run` (862); `test_entrypoint` | none |
| 43 | Adapter interfaces | met | `core/adapters.py` protocols, fakes and registry; `test_adapters_runtime` | none |
| 44 | Config and secrets from the environment only | met | Wrangler secrets via `setup.mjs` (never argv); hosted settings from env; `startup` checks | none |
| 45 | Edge caching and security headers | met | `build.mjs` `_headers` (enforced CSP, immutable hashed assets); live headers checked | none |
| 46 | Structured error boundaries with context | partly | Desktop `fail()` sends `X-ELI-Error`, project and revision (`main.py` 213); hosted `_error_response` (188); cloud context with `op_id` | Desktop and hosted errors carry no op_id |
| 47 | Deterministic unit tests for math and invariants | met | `conformance.cjs`, `sound_math.cjs`, `test_kernel`, `test_conformance` | none |
| 48 | Integration and smoke gates | met | Release gate passed as described above | none |
| 49 | Observability without noise | met | `core/log.py` `log_event` with levels and sanitizing; `test_log`; sync metrics | none |
| 50 | Ruthless scope discipline | partly | Each feature is gated and tested | The surface keeps growing (100 plugins, beta, cloud, hosted teams). It needs a written freeze list |

## Section C follow-ups

- One contract across Python and JS/TS: **met**. Shared vectors in `tests/conformance/vectors/*.json` run against `engine/v53.js`, `eli_workspace.ts` and the Python kernel, ledger and timebase.
- Multi-tenant operational weight: **met** for auth, access checks, per-tenant quotas and concurrency (`ELI_TEAM_*`, `ELI_GLOBAL_MAX_INFLIGHT`) and the conflict UI.
- Low-power hardware: **partly**. Touch layouts are tested, but nothing measures CPU or latency on a Waveshare-class device.

## Open items

There is nothing that must be fixed before merging. To claim pristine sound:
1. A2, master bus saturation (owner: sound_quality_engineer). Make the bus linear below a ceiling, with a soft knee or lookahead limiter only near 0 dBFS, in both live and offline render. Add a THD test at -6 dBFS.

Should fix:
2. #23: write the `Library` assets into the project, or export them with it.
3. #10: latency-compensate pad hits recorded during RECORDING, or show that no shift is needed.
4. #25/#46: accept an `X-Op-Id` on desktop and hosted saves and echo it in errors.
