// Count samples actually written. No access to the worklet's phase accumulator.
const assert = require("node:assert/strict");
const fs = require("node:fs");
global.AudioWorkletProcessor = class {
  constructor() {
    this.port = {};
  }
};
global.registerProcessor = (_, cls) => (global.Pulse = cls);
require("../engine/v53.js");

function rig(rate) {
  global.sampleRate = rate;
  let frame = 0;
  const p = new Pulse(),
    events = [],
    hits = [];
  p.port.postMessage = (e) => events.push([frame, e.i, e.s]);
  const trigger = p.trigger.bind(p);
  p.trigger = (i, v) => {
    hits.push([frame, i, v]);
    trigger(i, v);
  };
  const send = (data) => p.port.onmessage({ data });
  const output = new Map();
  function render(n, block = 128) {
    while (n > 0) {
      const size = Math.min(n, block);
      if (!output.has(size)) {
        const L = Array(size);
        for (let i = 0; i < size; i++)
          Object.defineProperty(L, i, {
            set() {
              frame++;
            },
          });
        output.set(size, [[L, new Float32Array(size)]]);
      }
      p.process([], output.get(size));
      n -= size;
    }
  }
  return { p, events, hits, send, render };
}

// Run the actual browser's compiler without DOM, clock or timers.
const html = fs.readFileSync(__dirname + "/../ELI.html", "utf8");
const compiler = html.slice(
  html.indexOf("function syncEngine("),
  html.indexOf("function arrange("),
);
function compile(bpm, swing, bars, song, extras = {}) {
  const state = {
    banks: [],
    lanes: [],
    songOn: true,
    song,
    bpm,
    swing,
    bars,
    mode: 0,
    master: 0,
    engine: null,
    sendNotes: false,
    raw: [],
    quant: 0,
    clamp: (x, a, b) => Math.min(b, Math.max(a, x)),
    ...extras,
  };
  let cfg;
  const node = { port: { postMessage: ({ config }) => (cfg = config) } };
  Function(...Object.keys(state), compiler + ";syncEngine(this,[]);").call(
    node,
    ...Object.values(state),
  );
  return cfg;
}
for (const [rate, bpm, swing, bars, chain, seconds] of [
  [44100, 137, 63, 8, [7, 3, 0, 7], 610],
  [48000, 40, 50, 2, [0, 1], 30],
  [96000, 240, 75, 1, [1], 3],
  [48000, 125, 55, 3, [5, 4], 14],
]) {
  const r = rig(rate);
  r.send({ config: compile(bpm, swing, bars, chain), start: true });
  r.render(rate * seconds);
  const expected = [];
  for (let s = 0; ; s++) {
    const ticks = 120 * s + (s % 2 ? 5 * Math.round(48 * (swing / 100 - 0.5)) : 0);
    const frame = Math.ceil((ticks * rate) / (bpm * 8));
    if (frame >= rate * seconds) break;
    expected.push([frame, -1, s % (bars * 16)]);
  }
  assert.deepEqual(r.events, expected);
  console.log(
    rate,
    bpm,
    swing,
    bars,
    chain.length,
    seconds + "s:",
    expected.length,
    "events, 0 samples drift",
  );
}

{
  const r = rig(48000);
  const cfg = compile(120, 50, 1, [0]);
  r.send({ config: cfg, start: true });
  r.render(3000, 127);
  r.send({ config: { ...cfg, bpm: 240 } });
  r.render(4501, 256);
  assert.deepEqual(
    r.events.map((x) => x[0]),
    [0, 4500, 7500],
  );
  r.send({ stop: true });
  r.send({ start: true });
  r.render(1);
  assert.equal(r.events.at(-1)[0], 7501);
}

{
  const r = rig(48000);
  const pad = {
    id: 0,
    rate: 48000,
    group: 0,
    tune: 0,
    gain: 85,
    cut: 18000,
    start: 0.25,
    end: 0.75,
    attack: 2,
    fade: 5,
    pan: 0,
  };
  const pads = Array.from({ length: 1024 }, (_, i) => ({ ...pad, group: 8 * (i >> 4) + 1 }));
  const events = Array.from({ length: 64 }, (_, b) => ({ t: 0, i: b * 16 + 15, v: 127 }));
  r.send({ id: 0, buf: [new Float32Array(48000).fill(1)] });
  r.send({ config: { bpm: 120, pads, total: 1920, events }, start: true });
  for (const frame of [129, 127, 128]) r.send({ hit: [0, 100], frame });
  assert.equal(r.hits.length, 0);
  r.render(1);
  assert.equal(
    r.p.voices.filter((v) => v.live && v.begin === 12000 && v.size === 24000).length,
    64,
  );
  r.render(130, 127);
  assert.deepEqual(
    r.hits.slice(64).map((x) => x[0]),
    [127, 128, 129],
  );
  r.send({ hit: [1, 100], frame: 1 }); // late hit uses earliest available sample
  r.render(1);
  assert.equal(r.hits.at(-1)[0], 131);
}

{
  const r = rig(48000);
  const cfg = compile(120, 75, 1, [0], {
    mode: 1,
    lanes: [
      [
        [
          [0, 100, 90, ...Array(12).fill(0), 85],
          [...Array(15).fill(0), 90],
        ],
      ],
    ],
    raw: [
      { b: 0, k: 0, i: 0, s: 1, offset: 90 },
      { b: 0, k: 0, i: 0, s: 2, offset: -90 },
      { b: 0, k: 0, i: 0, s: 15, offset: 90 },
      { b: 0, k: 0, i: 1, s: 15, offset: 70 },
    ],
  });
  r.send({ config: cfg, start: true });
  r.render(96000);
  assert.deepEqual(
    r.hits.map((x) => x[0]),
    [150 * 50, 270 * 50, 1919 * 50, 1919 * 50],
  );
  assert.deepEqual(
    r.hits.slice(-2).map((x) => x[1]),
    [0, 1],
  );
  assert.deepEqual(
    r.events.filter((e) => e[1] === -2).map((e) => e[0]),
    Array.from({ length: 96 }, (_, i) => i * 1000),
  );
}
console.log(
  "Tempo change, restart, 64 tracks, slices, sample scheduling, crossings and MIDI clock OK",
);
