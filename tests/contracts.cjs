const assert = require("node:assert/strict");
const fs = require("node:fs");
const read = (name) => fs.readFileSync(__dirname + "/../" + name, "utf8");
const { limits, schema_version, $defs } = JSON.parse(read("schema/eli.schema.json"));
const source = read("engine/v53.js"),
  ts = read("eli_workspace.ts"),
  html = read("ELI.html");
assert.equal(Number(ts.match(/const SCHEMA_VERSION = (\d+)/)[1]), schema_version);
for (const key of ["head", "record"]) {
  const fields = $defs[key].properties;
  assert.equal(fields.schema_version.const, schema_version);
  for (const field of ["tenant_id", "project_id", "revision"]) assert.ok(fields[field]);
}
assert.ok($defs.record.properties.base_revision && $defs.record.properties.time_ns);
const manifest = $defs.manifest.properties;
assert.equal(manifest.ppqn.const, limits.ppqn);
assert.equal(manifest.banks.items.anyOf[1].maxItems, limits.pads);
assert.deepEqual(manifest.mixer.properties.limit.enum, limits.trackCounts);
assert.equal(manifest.pattern.maximum, limits.patterns - 1);
assert.equal(manifest.song.maxItems, limits.maxChain);
assert.equal(manifest.bars.maximum, limits.maxBars);
assert.equal(manifest.clips.maxItems, limits.maxClips);
assert.equal($defs.clip.properties.duration.minimum, limits.minDuration);
assert.equal($defs.clip.properties.duration.maximum, limits.maxDuration);
assert.equal($defs.raw.properties.s.maximum, limits.maxBars * limits.stepsPerBar - 1);
assert.equal($defs.pad.properties.group.maximum, limits.chokeGroups);
assert.equal($defs.cuts.maxItems, limits.maxCuts);
for (const file of [source, ts]) {
  const mirror = file.match(/const LIMITS = (\{[\s\S]*?\n\})/)[1];
  assert.deepEqual(JSON.parse(mirror), limits);
}
assert.equal(html.match(/id=processor>\n([\s\S]*?)<\/script>/)[1], source);
assert.doesNotMatch(source, /\b(document|window|fetch|setTimeout|setInterval|indexedDB)\b/);
for (const [name, count] of [
  ["PadIndex", limits.pads],
  ["ChokeGroup", limits.chokeGroups + 1],
  ["PatternIndex", limits.patterns],
]) {
  const type = ts.match(new RegExp("type " + name + " = ([^;]+)"))[1];
  assert.deepEqual(
    type.split("|").map(Number),
    Array.from({ length: count }, (_, i) => i),
  );
}

global.sampleRate = 48000;
global.AudioWorkletProcessor = class {
  constructor() {
    this.port = { postMessage() {} };
  }
};
global.registerProcessor = (_, cls) => (global.Pulse = cls);
require("../engine/v53.js");
const p = new Pulse(),
  slots = limits.pads * Math.max(...limits.trackCounts);
const send = (data) => p.port.onmessage({ data });
const cfg = { events: [], pads: [], total: 1920, bpm: 120 };
send({ config: cfg });
for (const invalid of [
  null,
  0,
  { hit: {} },
  { hit: [1, NaN] },
  { buf: [null] },
  { config: {} },
  { config: { ...cfg, total: 0 } },
  { config: { ...cfg, bpm: Infinity } },
  { config: { ...cfg, swing: limits.maxSwing + 1 } },
  { config: { ...cfg, pads: Array(slots + 1) } },
])
  send(invalid);
assert.equal(p.c, cfg);
assert.equal(p.voices.length, limits.voices);
const hits = [],
  notes = [];
p.port.postMessage = (e) => notes.push(e);
p.trigger = (i, v) => hits.push([i, v]);
send({
  config: {
    ...cfg,
    events: [
      null,
      { t: -1, i: 0, v: 1 },
      { t: 0, i: 0, v: 128 },
      { t: 0, i: -1, k: limits.patterns },
      { t: 0, i: -1, s: limits.stepsPerBar },
      { t: 1, i: slots, v: 1 },
      { t: 10, i: slots - 1, v: 127 },
      { t: 20, i: 0, v: 1 },
      { t: NaN, i: 0, v: 127 },
      { t: 1920, i: 0, v: 1 },
    ],
  },
});
send({ start: true });
for (const hit of [
  [-1, 127],
  [slots, 127],
  [0.5, 127],
  [0, 0],
  [0, 128],
  [0, 1.2],
])
  send({ hit });
p.process([], [[new Float32Array(96000), new Float32Array(96000)]]);
assert.deepEqual(hits, [
  [slots - 1, 127],
  [0, 1],
]);
assert.deepEqual(notes, []);

// Test the actual editor function. Count data reads rather than asserting wall time.
const preview = html.slice(html.indexOf("const waveformPeaks"), html.indexOf("function wave()"));
const peaksFor = Function(preview + ";return peaksFor")();
const data = new Float32Array(48000 * 60);
data.fill(-0.375);
let reads = 0;
const buf = {
  getChannelData() {
    reads++;
    return data;
  },
};
const peaks = peaksFor(buf);
assert.ok(peaks.length === 800 && peaks.every((x) => x === 0.375));
for (let i = 0; i < 100; i++) assert.equal(peaksFor(buf), peaks);
assert.equal(reads, 1);
assert.notEqual(peaksFor({ ...buf }), peaks);
console.log("Contracts, byte-identical processor, message bounds, cached editor peaks OK");
