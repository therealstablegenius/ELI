# ELI V53 Workstation
[ELI Studio](https://eliworkstation.com) · [Cloudflare setup](cloudflare/START-HERE.md) · [Release checks](tests/README.md)

The hosted edition opens on the Kansas City cover. Choose **Open studio** to play the 16 pads. Adjust **Hit** for touch velocity or **Master** for output level. Use **Kits** to load your own audio, **Chop** for automatic or live slicing, **MIDI** to connect a controller, and **Hardware** to inspect available devices.

There is no user-account screen: projects save on the device, in this browser, or as a portable copy from Project. The free edition has 16 tracks. Studio is $19.99/month or $199/year (Founder lifetime $499 once, limited opening offer) and adds 64-track access, per-track mixer controls, and the Studio sound pack and plugins. Checkout requires a configured Stripe account, prices and signed webhook. The production deploy configuration preserves the existing private R2 binding.


[Team server and billing setup](TEAMS.md) • Browser edition supports device-local saves and WebM export. Use the desktop server for FFmpeg MP4 rendering.

**ELI** is a unified, local-first audio production and music-video workstation anchored in the timing discipline of the **NEC V53** (MPC3000) and the sampling/chopping workflows of the **Roland MV-8000/8800**. Built to run natively offline on local storage with zero cloud dependency, ELI supports 16-pad triggering, sample auto-chop, beat sequencing, vocal recording, timeline video editing, and **Waveshare** touch control—augmented by **Ollama** assistance, **Axiom0** invariant validation and state logging, cross-project/GitHub asset pulling, and an optional **AWS** backend for cloud sync and heavy batch compute.

**Howard Rice Media · Embedded Logic & Instrument · pilot 0.2**

ELI runs as a local Python service and a touch-first browser interface. V53 describes its timing inspiration. It uses original synthesized sounds and a Web Audio engine. It contains no NEC CPU emulator, Akai or Roland firmware, or commercial sample collections.

## Start offline

Use Python 3.11+, a current Chromium browser, and FFmpeg with ffprobe, libx264 and AAC on your PATH for video. The local core needs no pip packages. `main.py` is the single entry point for all run modes (`--mode local|hosted|waveshare|studio`, default `local`):

```sh
python3 main.py                       # local offline workstation on 127.0.0.1:8753
python3 main.py --mode waveshare      # Raspberry Pi / Waveshare kiosk flow
python3 main.py --mode studio         # local workstation + loopback Blueback demo
python3 main.py --mode hosted         # optional multi-user team server on 127.0.0.1:8754
python3 main.py --check               # validate config and adapter status without starting
python3 main.py --version
```

On Windows use `py -3 main.py`. Open http://127.0.0.1:8753/ on the same device if the browser does not open. Keep the terminal open. Stop with Ctrl+C after saving. Pass `--no-browser`, `--port`, or `--host` as needed; non-loopback binds are refused unless `--allow-non-loopback` is passed explicitly. For a Raspberry Pi desktop with a Waveshare touchscreen, use landscape orientation and run `python3 main.py --mode waveshare` (respects `CHROME` or `CHROMIUM`; the older two-terminal flow `python3 main.py --no-browser` plus `chromium --kiosk http://127.0.0.1:8753/` remains supported). Use a wired audio interface and headphones.

Optional dependency bundles are hash-pinned and installed with one command each in a virtual environment (the local core needs none of them):

```sh
python3 -m pip install --require-hashes --no-deps -r requirements-hosted.lock.txt  # team server (Flask, waitress, stripe)
python3 -m pip install --require-hashes --no-deps -r requirements-aws.lock.txt     # optional AWS sync worker (boto3)
python3 -m pip install --require-hashes --no-deps -r requirements-test.lock.txt    # browser smoke tests (playwright)
```

Opening ELI.html directly provides a portable sampler with file downloads. Use the local server for the complete disk, video and assistant controls. The desktop build targets Chromium. Other browsers, including mobile browsers, may restrict local files, microphones, MIDI, fullscreen or AudioWorklet.

## Blueback monitor

Tap Monitor or Blueback. Cue a local file or allow camera access, then press Cut to put preview on the local program monitor. Record PGM captures a silent clip in compatible Chromium builds. End the take before switching. Clear releases devices. Cut list exports a JSON log with the current beat position. These controls are local. No video is transmitted.

For the private companion, run `python3 install_blueback.py` with authorized Git access or use the combined package. With Node 20+ installed, start `python3 main.py --mode studio` (the older `python3 launch_studio.py` wrapper remains supported) for a loopback demo. Use Open Blueback Studio to access the separate multiview and production console. The companion retains its own authentication, pairing, preflight and recording rules. Never use demo tokens on a real show.

For a running local headend, set ELI_BLUEBACK_TOKEN in the server environment and use Link headend for read-only program/preview IDs, source tally and state. The server reads localhost port 8787 every three seconds. Unlink stops polling. The monitors show local media, not decoded remote WHEP streams. The private Studio handles external sources. Use main.py alone when no companion is installed.

## Make a beat and video

1. Transport is MPC3000-style: RTZ, bar locate (◀◀ ▶▶), Stop (press again to return to zero), Play (continue from here), Play Start (from the top), Rec and Overdub, with a bar:beat:step LCD. Click toggles the metronome (accented downbeat, never printed to exports) and Count-in gives one bar of clicks before Rec / Play Start. Press Play Start to hear pattern 1. Tap pads or use Z X C V, A S D F, Q W E R and 1 2 3 4 from the bottom row up. Overdub captures into the selected lane. A lit step triggers a note. Edit up to eight bars in each of eight patterns. The bar count is shared.
2. Use Tracks to choose 16 tracks or expand to 64. Use Mix to set choke groups, mute pads, change attack, release, low-pass, level and pan. Set a chain such as `1 1 2 3`. Quantize blends recorded offsets toward the grid. Sound lab designs synthetic hits. Kits loads up to 16 numbered audio files into the active bank.
3. Select a pad, then Sample. Import a short loop or record a take. Adjust start, end, pitch and fades. A high layer plays above velocity 100. Loop repeats four times. Stretch is a basic overlap-add effect. Pad WAV exports the main trimmed layer.
4. In Chop, choose Auto, equal divisions, or tap Lazy chop once to play and again at each desired boundary. Tap the waveform for a manual cut. Map replaces pads from 1 upward. Slice sequence also inserts sequential triggers into the current bar. Save before replacing pads.
5. In Vocals, choose an input and record with transport. Use headphones before enabling monitoring. The Vocal effects section (Dry / Booth / Plate / Echo / Doubler presets plus reverb, echo, doubler, compression and tone) prints on Listen mix, WAV and video exports and take preview; stems stay dry, and settings save with the project. Mic level and auto-level help phone takes: capture is mono-friendly at 48 kHz ideal with browser voice processing off unless enabled, iPhone uses the play-and-record audio session while the mic is open, quiet takes are lifted to -1 dB peak (max +12 dB) and clipped takes are reported. End take, adjust offsets and levels, then Listen mix. Export individual dry stems or the WAV mix. The beat loops under longer takes. Browser capture can introduce latency and resampling.
6. In Video, add local footage. Choose a clip, scrub its silent proxy and set in/out. Snap rounds the clip duration to a beat where source length permits. Repeat, remove or move clips earlier. MP4 mix writes a 720p30 H.264/AAC hard-cut sequence to the project's exports folder. It replaces camera audio with the ELI mix. Blueback EDL downloads a 30 fps cut list using hashed media names.
7. MIDI accepts MIDI note-on velocity from a selected input starting at note 36 by default. CC 16–31 adjusts lane levels. Choose internal, send or follow clock. Use a compatible virtual or hardware MIDI port. Export standard MIDI or WAV for DAW exchange. MIDI export uses the swung grid, configurable note lengths and per-track channels.

## Storage and recovery

Project is MV-8800-style: New project starts empty, Clear demo empties the demo sequence (pads/kit/vocals stay, undo restores), Demo song reloads it, and saved projects list with Load / Duplicate / Delete for fast switching (unsaved work prompts to save first). Save As and Rename are there too. In desktop mode Save writes to ~/ELIProjects/Session by default. Set ELI_HOME to an absolute directory on a mounted drive before launching to change the root. Use Project → Recall to open a named folder. Previous and Next step through saved revisions. Idle autosave is separate and runs on a 30-second check when changed and stopped. End takes and save explicitly before closing.

The manifest project.json points to content-addressed samples, patterns, chop_maps and versions. Vocals are WAV assets. Atomic file replacement protects the previous manifest. Missing hashed assets can be resolved from ELI_HOME/Library. Keep the entire project folder together, including media. Portable .pulse files embed audio and reference video by key. Back up video separately. Changing folder names does not copy footage. The SQLite decisions log is at the project root's parent. Save requests are limited to 200 MiB including base64. Keep mixes under 15 minutes and use short samples on constrained hardware. Audio conversion uses memory on the UI thread.

## Integrations

- Project → Ask Ollama requests a chop threshold (5–85%) and gap (40–600 ms). Set ELI_MODEL (default llama3.2) and ELI_OLLAMA_HOST (default http://127.0.0.1:11434). Only loopback is allowed unless you explicitly set ELI_OLLAMA_ALLOW_REMOTE=1. The request sends a fixed prompt, never project data. A busy, unavailable, slow or invalid model returns local defaults (15%, 80 ms) with fallback=true. Apply revalidates both before creating markers. Manual controls work offline. Validation needs only Python; Pydantic 2 adds a second check if installed. core/axiom0_kernel.py implements local invariants and logs server decisions without a separate Axiom0 installation. Individual pad hits and unsaved edits are not ledger transactions.
- eli_sources.json records the original Blueback references. ELI generates 30 fps cut lists locally. Add a local directory or Git checkout under roots, for example `{"band":"/home/music/band"}`. Run `python3 eli_github_bridge.py Session band loops/kick.wav FULL_40_CHARACTER_COMMIT` using the actual commit ID, or omit the commit for local files. The file must exist in the checkout. Choose the copied file in Sample or Video. The importer checks paths, extensions and duration and records provenance. Only import trusted media. It never executes repository scripts.
- Cloud is opt-in. See [AWS setup](AWS.md). Local use does not require credentials.

## Engineering and test scope

The worklet in engine/v53.js is embedded in ELI.html for standalone use. Keep both synchronized when editing. It uses 64 voices, a 480 PPQN sample clock and 96 PPQN swing rounding. Browser sample rate and buffer size are device-dependent. MIDI and capture use browser callbacks. Compatibility playback without the worklet and external clock follow have reduced sequencing and mixer features. Full MIDI automation, native DAW plugins, wireless camera control, cloud identity and cross-device conflict merging are outside this build.

Run `node tests/clock.cjs` to check six bars of timing and `PYTHONPATH=. python3 -m unittest tests/test_ledger.py tests/test_aws_sync.py` for the ledger and cloud outbox. GitHub Actions runs these on every push. Run `bash tests/smoke.sh` on Linux with FFmpeg, Python Playwright and CHROME set to your Chromium executable. Use an unused port 8753. This creates temporary synthetic footage and simulated input. Physical Waveshare, Pi latency, real MIDI, Apple, Android, Ollama and live AWS remain unverified.

## Topics

`nec-v53` `mpc3000` `mv8800` `music-production` `video-editing` `waveshare` `ollama` `axiom0` `local-first` `aws`
