const fs = require("fs"),
  assert = require("assert");
global.sampleRate = 48000;
let frames = 0,
  hits = [];
global.AudioWorkletProcessor = class {
  constructor() {
    this.port = { postMessage: (e) => hits.push(frames + idx) };
  }
};
global.registerProcessor = (_, klass) => (global.Pulse = klass);
require("../engine/v53.js");
let proc = new Pulse(),
  idx = 0;
let send = (data) => proc.port.onmessage({ data });
send({
  config: {
    bpm: 120,
    total: 1920,
    pads: [],
    events: Array.from({ length: 16 }, (_, i) => ({
      t: 120 * i + (i % 2) * 20,
      i: -1,
    })),
  },
});
send({ start: true });
let output = [[new Float32Array(1), new Float32Array(1)]];
for (; frames < 96000 * 6; frames++) proc.process([], output);
assert.equal(hits.length, 96);
hits.forEach((f, i) => assert.equal(f, i * 6000 + (i % 2) * 1000));
console.log(
  "96 events • exact 48 kHz offsets at 120 BPM, 6 bars, swung offbeats",
);
