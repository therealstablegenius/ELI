// Real-time contract. Only test instrumentation allocates while rendering.
// This models sample delivery, not ADC/DAC, OS scheduling or MIDI hardware.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const html = fs.readFileSync(__dirname + "/../ELI.html", "utf8");
const source = fs.readFileSync(__dirname + "/../engine/v53.js", "utf8");
global.AudioWorkletProcessor = class {
  constructor() {
    this.port = { postMessage() {} };
  }
};
global.registerProcessor = (_, cls) => (global.Pulse = cls);
require("../engine/v53.js");

// The only clock in the default playing path is the worklet render quantum.
// Legacy no-worklet playback still schedules Web Audio nodes from a 20 ms
// timer. MIDI-in follow explicitly delegates timing to the external device.
const start = html.slice(html.indexOf("async function start("), html.indexOf("function stop()"));
assert.match(
  start,
  /if \(mode === 2\)[^]*?return;[^]*?if \(engine\)[^]*?start: true[^]*?return;[^]*?setInterval\(schedule, 20\)/,
);
assert.doesNotMatch(
  source,
  /\b(Date|performance|fetch|XMLHttpRequest|indexedDB|setInterval|setTimeout|requestAnimationFrame|Atomics|navigator|document|window|WebSocket)\b/,
);
const callback = source.slice(source.indexOf("  release(v)"));
assert.doesNotMatch(
  callback,
  /\bnew\s|=>|\bfunction\s|\.push\(|\.map\(|\.sort\(|\.splice\(|postMessage\(\{|=\s*\[\]|=\s*\{\}/,
);
assert.doesNotMatch(
  source.slice(source.indexOf("this.port.onmessage"), source.indexOf("  release(v)")),
  /this\.trigger\(|\bsample\(/,
);

function rig(rate = 48000, extra = {}) {
  global.sampleRate = rate;
  const p = new Pulse(),
    messages = [];
  p.port.postMessage = (e) => messages.push(structuredClone(e));
  const send = (data) => p.port.onmessage({ data });
  const pad = {
    id: 0,
    rate,
    group: 0,
    tune: 0,
    gain: 100,
    cut: 20000,
    start: 0,
    end: 1,
    attack: 0,
    fade: 0,
    pan: 0,
    ...extra,
  };
  const cfg = { pads: [pad], events: [], bpm: 120, total: 1920 };
  send({ id: 0, buf: [new Float32Array(rate).fill(1)], config: cfg });
  function render(n = 128) {
    const l = new Float32Array(n);
    p.process([], [[l, new Float32Array(n)]]);
    return l;
  }
  return { p, send, render, cfg, messages };
}

{
  const { p, send, render, messages } = rig();
  assert.equal(p.state, "STOPPED");
  send({ scrub: true });
  send({ start: true });
  assert.equal(p.state, "SCRUBBING");
  send({ stop: true });
  send({ arm: true });
  assert.equal(p.state, "ARMED");
  render(17);
  send({ start: true, notifyStart: true });
  assert.equal(p.state, "RECORDING");
  render(31);
  assert.deepEqual(messages, [{ started: 17 }]);
  const phase = p.phase;
  send({ start: true });
  send({ scrub: true });
  assert.equal(p.phase, phase, "invalid transitions cannot rewind the clock");
  send({ arm: false });
  assert.equal(p.state, "PLAYING");
  send({ arm: true });
  send({ stop: true });
  assert.equal(p.state, "ARMED");
  send({ arm: false });
  assert.equal(p.state, "STOPPED");
  render();
  assert.equal(p.phase, phase);
}
{
  const { p, send, render } = rig();
  const slots = new Set(p.queue);
  const order = [];
  p.trigger = (i, v) => order.push(v);
  send({ frame: 48001, hit: [0, 1] }); // horizon: one second for live commands
  assert.equal(p.pending, 0);
  for (let n = 0; n < 130; n++) send({ frame: n % 2 ? 17 : 41, hit: [0, (n % 127) + 1] });
  assert.equal(p.pending, 128);
  render();
  assert.deepEqual(
    order,
    Array.from({ length: 128 }, (_, i) => i)
      .sort((a, b) => (b % 2) - (a % 2))
      .map((n) => (n % 127) + 1),
  );
  assert.deepEqual(new Set(p.queue), slots);
  assert.ok(
    p.queue.every((x) => slots.has(x)),
    "all command slots reused",
  );
}
{
  // A hit arriving just after the previous quantum must wait at most one
  // modeled quantum, then one sample at zero gain. Not a real-time SLA.
  const { send, render } = rig();
  let worst = 0;
  for (let offset = 0; offset < 128; offset++) {
    const request = offset * 384 + offset;
    render();
    send({ frame: request, hit: [0, 110] });
    const first = render().findIndex((x) => x !== 0);
    assert.equal(first, 1);
    worst = Math.max(worst, 128 - offset + first);
    send({ stop: true });
    render();
  }
  assert.equal(worst, 129);
  console.log(
    "128-frame delivery model: worst command to first nonzero sample",
    worst,
    "frames at 48 kHz",
  );
}
{
  // The velocity curve is linear into the existing tanh bus. Layer switch is
  // strictly >100. A one-shot plays its full slice; MIDI gate is external only.
  const { p, send, render } = rig(48000, { layer: 1, layerRate: 48000 });
  send({ id: 1, buf: [new Float32Array(48000).fill(-1)] });
  for (const velocity of [1, 50, 100, 101, 127]) {
    send({ hit: [0, velocity] });
    const out = render(256);
    const gain = (100 * velocity) / 30000;
    const v = p.voices.find((v) => v.live);
    assert.equal(v.g, gain);
    assert.ok(Math.abs(out[255] - Math.tanh(velocity > 100 ? -gain : gain)) < 1e-6);
    assert.equal(v.left, 48000 - 256);
    send({ stop: true });
    render();
  }
}
{
  // Exercise the browser's actual MIDI function with deterministic time.
  const midi = html.slice(html.indexOf("function midiSend("), html.indexOf("function allOff()"));
  for (const bpm of [40, 94, 240])
    for (const gate of [1, 120, 480]) {
      const messages = [];
      const state = {
        bpm,
        sendNotes: true,
        output: { send: (...args) => messages.push(args) },
        audible: () => true,
        banks: [[{ mute: false }]],
        strips: [{ channel: 4, transpose: 2, gate }],
        notes: [36],
        clamp: (n, a, b) => Math.min(b, Math.max(a, n)),
        performance: { now: () => 1400 },
      };
      Function(...Object.keys(state), midi + ";midiSend(0,0,101)")(...Object.values(state));
      assert.deepEqual(messages, [
        [[147, 38, 101]],
        [[131, 38, 0], 1400 + (gate * 60000) / (480 * bpm)],
      ]);
    }
}
{
  const { p, send, render, cfg, messages } = rig();
  send({ config: { ...cfg, stats: true, boost: 2 } });
  for (let i = 0; i < 4; i++) send({ hit: [0, 120] });
  for (let i = 0; i < 375; i++) render();
  assert.equal(messages.length, 7); // capped below 8 Hz
  assert.ok(messages[0].prePeak > 1 && messages[0].busPeak === 2 * messages[0].prePeak);
  assert.ok(messages[0].peak < 1);
  assert.equal(p.stats.count, 4);
}
{
  const { p, send, render } = rig(48000, { start: 0.001, end: 0.006, rev: true });
  send({ id: 0, buf: [new Float32Array(100)], hit: [0, 100] });
  render();
  assert.equal(p.voices.find((v) => v.b).begin, 0, "sub-frame reverse start");
}
for (const rate of [44100, 48000, 96000]) {
  // Constant positive material exposes any unguarded edge, including a
  // reversed loop and a stolen voice under 64-way occupancy.
  const { p, send, render } = rig(rate, { end: 0.01, loop: true, rev: true });
  send({ hit: [0, 127] });
  const out = render(Math.ceil(rate * 0.05));
  const bound = ((127 / 300) * Math.PI) / (2 * p.guard) + 1e-6;
  for (let i = 1; i < out.length; i++) assert.ok(Math.abs(out[i] - out[i - 1]) <= bound);
  assert.equal(out.at(-1), 0);
  const steal = rig(rate, { gain: 1 });
  for (let i = 0; i < 64; i++) steal.send({ hit: [0, 120] });
  const previous = steal.render(512).at(-1);
  steal.send({ hit: [0, 120] });
  const after = steal.render(512);
  assert.ok(Math.abs(after[0] - previous) < 1e-6);
  steal.send({ stop: true });
  const stop = steal.render(512);
  assert.ok(Math.abs(stop[0] - after.at(-1)) < 1e-6);
  assert.equal(stop.at(-1), 0);
}
console.log(
  "Clock isolation, transport, command bounds, velocity, MIDI gate, meter, voice and loop fades OK",
);
