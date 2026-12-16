// node tests/clicks.cjs, or ELI_TEST_WAV=/path/to/ELI-94.wav node tests/clicks.cjs
// Synthetic trigger/seam regression, not an acoustic measurement on physical I/O.
const assert = require("node:assert/strict");
const fs = require("node:fs");
global.AudioWorkletProcessor = class {
  constructor() {
    this.port = { postMessage() {} };
  }
};
global.registerProcessor = (_, cls) => (global.Pulse = cls);
require("../engine/v53.js");

// PCM/float RIFF little endian; use the file's native rate for the seam oracle.
function wav(path) {
  const bytes = fs.readFileSync(path);
  assert.equal(bytes.toString("ascii", 0, 4), "RIFF");
  assert.equal(bytes.toString("ascii", 8, 12), "WAVE");
  let fmt, data;
  for (let i = 12; i + 8 <= bytes.length;) {
    const tag = bytes.toString("ascii", i, i + 4),
      size = bytes.readUInt32LE(i + 4);
    assert.ok(i + 8 + size <= bytes.length, "incomplete WAV chunk");
    if (tag === "fmt ") fmt = bytes.subarray(i + 8, i + 8 + size);
    if (tag === "data") data = bytes.subarray(i + 8, i + 8 + size);
    i += 8 + size + (size & 1);
  }
  assert.ok(fmt && data, "expected fmt and data chunks");
  const format = fmt.readUInt16LE(0) === 65534 ? fmt.readUInt16LE(24) : fmt.readUInt16LE(0);
  const rate = fmt.readUInt32LE(4),
    channels = fmt.readUInt16LE(2),
    width = fmt.readUInt16LE(14) / 8;
  assert.ok(channels === 1 || channels === 2);
  assert.ok((format === 1 && [2, 3, 4].includes(width)) || (format === 3 && width === 4));
  const length = data.length / (channels * width);
  assert.ok(Number.isInteger(length) && length >= 16 && rate >= 8000 && rate <= 192000);
  const buf = Array.from({ length: channels }, (_, c) =>
    Float32Array.from({ length }, (_, i) => {
      const k = (channels * i + c) * width;
      return format === 3 ? data.readFloatLE(k) : data.readIntLE(k, width) / 2 ** (8 * width - 1);
    }),
  );
  return { rate, buf };
}
function synthetic(rate = 48000) {
  const beat = 60 / 94,
    pi2 = 2 * Math.PI;
  const a = new Float32Array(Math.round(16 * beat * rate));
  for (let i = 0; i < a.length; i++) {
    const t = i / rate,
      b = t % beat;
    const drum =
      0.41 * Math.sin(pi2 * (56 * b + 0.9 * (1 - Math.exp(-60 * b)))) * Math.exp(-20 * b);
    const hat = 0.09 * Math.sin(pi2 * 1600 * b) * Math.exp(-120 * b);
    const bass = 0.17 * Math.sin(pi2 * 51 * t) * Math.exp(-4 * b);
    // Non-integral cycles and a fixed phase force non-zero chop starts.
    a[i] = drum + hat + bass + 0.13 * Math.cos(pi2 * 117.4 * t + 0.1);
  }
  return { rate, buf: [a] };
}
function pad(i, rate) {
  return {
    id: 0,
    rate,
    group: 1,
    tune: 0,
    gain: 100,
    cut: 20000,
    start: i / 16,
    end: (i + 1) / 16,
    attack: 0,
    fade: 0,
    pan: 0,
  };
}
function rig(rate, buf, pads) {
  global.sampleRate = rate;
  const p = new Pulse(),
    send = (data) => p.port.onmessage({ data });
  send({ id: 0, buf });
  return { p, send, cfg: { bpm: 94, total: 1920 * 2, events: [], pads } };
}

// Run the editor's real transient detector; keep a second equally-divided
// map for the fixed 16-pad test even if a quiet WAV has fewer transients.
function autoSlices({ rate, buf }) {
  const html = fs.readFileSync(__dirname + "/../ELI.html", "utf8");
  let cuts;
  if (fs.existsSync(__dirname + "/../engine/sound.js")) {
    cuts = require("../engine/sound.js").chopBuffer(buf, rate, { sensitivity: 25, gap: 100 }).cuts;
  } else {
    const source = html.slice(html.indexOf("function mark("), html.indexOf("function mapCuts("));
    const b = { getChannelData: (i) => buf[i], sampleRate: rate, duration: buf[0].length / rate };
    cuts = Function(
      "pool",
      `let source=0,cuts=[],sensitivity=25,gap=100;
    function wave(){} function say(){} ${source}; autoCut(); return cuts;`,
    )([b]);
  }
  const points = [0, ...cuts, 1];
  assert.ok(cuts.length <= 15);
  assert.ok(points.every((x, i) => !i || x > points[i - 1]));
  return points.slice(1).map((end, i) => ({ ...pad(i, rate), start: points[i], end }));
}

function seams({ rate, buf }, pads, grid, swing) {
  const { p, send, cfg } = rig(rate, buf, pads),
    velocity = 112;
  const change = Math.floor(1.36 * rate),
    secondBpm = 121;
  const expected = [],
    observed = [];
  cfg.offbeats = [];
  cfg.swing = swing;
  cfg.bars = 2;
  for (let s = 0; s < 32; s++) {
    // nudge by a single tick of the input lattice to exercise both resolutions.
    const straight = s * (grid / 4) + (s % 3 === 2 ? 1 : 0);
    const swing96 = s % 2 ? Math.round(48 * (swing / 100 - 0.5)) : 0;
    const ticks = straight + swing96 * (grid / 96);
    const i = (s * 7) % pads.length;
    const units = ticks * rate * 60;
    const frame =
      units <= change * 94 * grid
        ? Math.ceil(units / (94 * grid))
        : change + Math.ceil((units - change * 94 * grid) / (secondBpm * grid));
    expected.push({ frame, i });
    (s % 2 ? cfg.offbeats : cfg.events).push({
      t: straight * (480 / grid),
      i,
      v: velocity,
      order: s,
    });
  }
  send({ config: cfg, start: true });
  // Observe the count of output samples already written at trigger time;
  // never consult the worklet's own accumulator to derive ground truth.
  let frame = 0;
  const trigger = p.trigger.bind(p);
  p.trigger = (i, v) => {
    observed.push({ frame, i });
    trigger(i, v);
  };
  const length = expected.at(-1).frame + Math.ceil(0.02 * rate);
  const left = new Float32Array(length),
    right = new Float32Array(length);
  const outputs = new Map();
  while (frame < length) {
    if (frame === change) send({ config: { ...cfg, bpm: secondBpm } });
    const n = Math.min(128, length - frame, frame < change ? change - frame : Infinity);
    if (!outputs.has(n)) {
      const l = Array(n);
      for (let i = 0; i < n; i++)
        Object.defineProperty(l, i, {
          set(v) {
            left[frame++] = v;
          },
        });
      outputs.set(n, [[l, new Float32Array(n)]]);
    }
    const out = outputs.get(n),
      start = frame;
    p.process([], out);
    right.set(out[0][1], start);
  }
  assert.deepEqual(observed, expected, "late/early trigger");
  let maxStep = 0;
  // Same-rate playback, unity pan, no resampling. Bound each output step by
  // the source-local step of both overlapping chops (including the filter's
  // exponentially decaying memory), plus the raised-cosine slope bound.
  // tanh is 1-Lipschitz. A constant source is therefore a sensitive control.
  for (let channel = 0; channel < buf.length; channel++) {
    const a = buf[channel],
      render = channel ? right : left;
    const allowance = new Float32Array(length);
    const gain = (100 * velocity) / 30000;
    const guard = Math.ceil(rate * 0.002),
      low = 1 - Math.exp((-6.283185 * 20000) / rate);
    for (let j = 0; j < expected.length; j++) {
      const { frame: start, i } = expected[j],
        slice = pads[i];
      const first = Math.floor(slice.start * a.length);
      const size = Math.max(1, Math.floor((slice.end - slice.start) * a.length));
      const end = Math.min(length - 1, start + size, (expected[j + 1]?.frame ?? length) + guard);
      let peak = 0,
        step = 0,
        prev = 0;
      for (let t = start; t <= end; t++) {
        const x = a[first + Math.min(size - 1, t - start)] ?? 0;
        peak = Math.max(peak, Math.abs(x));
        step = step * (1 - low) + low * Math.abs(x - prev);
        prev = x;
        // Start first derivative is zero; don't assign an artificial source
        // jump to the first sample of a non-zero slice.
        const bound = t === start ? 0 : step + (peak * Math.PI) / guard;
        allowance[t] += gain * bound;
      }
    }
    for (let i = 0; i < length; i++) {
      const step = Math.abs(render[i] - (render[i - 1] ?? 0));
      if (!(step <= allowance[i] + 1e-5))
        assert.fail(`click: channel ${channel}, sample ${i}, step ${step}, bound ${allowance[i]}`);
      maxStep = Math.max(maxStep, step);
    }
  }
  return maxStep;
}

function burst() {
  // All 16 pads every 1/96 beat for a minute. Reassign groups deterministically
  // each tick, including ungrouped voices, to force steals and chokes.
  const rate = 48000,
    pads = Array.from({ length: 16 }, (_, i) => pad(i, rate));
  const { p, send, cfg } = rig(rate, [new Float32Array(rate * 4).fill(0.25)], pads);
  send({ config: cfg });
  let seed = 7,
    hits = 0,
    frame = 0;
  const output = new Map();
  function render(n) {
    if (!output.has(n)) output.set(n, [[new Float32Array(n), new Float32Array(n)]]);
    const out = output.get(n);
    p.process([], out);
    for (const channel of out[0])
      for (let i = 0; i < n; i++) if (!Number.isFinite(channel[i])) assert.fail("nonfinite output");
    frame += n;
  }
  for (let tick = 0; tick < 94 * 96; tick++) {
    for (let i = 0; i < 16; i++) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      pads[i].group = (seed >>> 27) % 12;
      if (pads[i].group > 8) pads[i].group = 0;
      send({ hit: [i, 100], frame });
      hits++;
    }
    const next = Math.ceil(((tick + 1) * rate * 60) / (94 * 96));
    while (frame < next) render(Math.min(128, next - frame));
    let groups = 0;
    for (const v of p.voices)
      if (v.live && v.group) {
        const bit = 1 << v.group;
        assert.equal(groups & bit, 0, "overlapping live choke group");
        groups |= bit;
      }
  }
  assert.equal(frame, rate * 60);
  render(rate);
  assert.equal(p.voices.filter((v) => v.live).length, 0);
  assert.equal(p.pending, 0);
  assert.ok(p.fadeL.every((x) => x === 0) && p.fadeR.every((x) => x === 0));
  console.log("60s choke/steal stress:", hits, "hits, finite output, no orphan voices");
}
const loops = [synthetic()];
if (process.env.ELI_TEST_WAV) loops.push(wav(process.env.ELI_TEST_WAV));
for (const loop of loops) {
  const equal = Array.from({ length: 16 }, (_, i) => pad(i, loop.rate));
  const auto = autoSlices(loop);
  let max = 0;
  for (const grid of [96, 480])
    for (const swing of [50, 58, 63, 66, 75])
      for (const pads of [equal, auto]) max = Math.max(max, seams(loop, pads, grid, swing));
  console.log(
    loop.rate,
    "Hz / 94 BPM: 16 equal +",
    auto.length,
    "auto slices, 640 exact 16th triggers; max step",
    max,
  );
}
burst();
