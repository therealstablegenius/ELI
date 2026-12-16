const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const { snapshot, valid } = require("./conformance/schema.cjs");
const { limits: L } = require("../schema/eli.schema.json");
const vectors = (name) => require("./conformance/vectors/" + name + ".json");
const read = (file) =>
  fs.readFileSync(path.resolve(__dirname, "..", file), "utf8");
const page = read("ELI.html");
assert.equal(
  page.match(/id=processor>\n([\s\S]*?)<\/script>/)[1],
  read("engine/v53.js"),
);
const { tickToSampleOffset } = require("../eli_workspace.ts");

global.AudioWorkletProcessor = class {
  constructor() {
    this.port = {};
  }
};
global.registerProcessor = (_, Processor) => (global.Pulse = Processor);
require("../engine/v53.js");

// Count actual rendered samples, not worklet phase or requested event timestamps.
function schedule({ rate, ppqn, tempos, ticks, steps, bars, swing }) {
  global.sampleRate = rate;
  const p = new Pulse(),
    seenTicks = [],
    seenSteps = [];
  let frame = 0;
  p.port.postMessage = (e) => (e.i === -2 ? seenTicks : seenSteps).push(frame);
  const config = {
    bars,
    swing,
    pads: [],
    events: [],
    offbeats: [],
    total: 4 * bars * L.ppqn,
  };
  for (let t = 0; t < ticks.length; t++) {
    const at = (t * L.ppqn) / ppqn;
    config.events.push({ t: at, i: -2 });
    if (t % (ppqn / 4) === 0) {
      const s = (t * 4) / ppqn;
      (s % 2 ? config.offbeats : config.events).push({ t: at, i: -1, s });
    }
    if (tempos.length === 1) {
      const expected = t % (ppqn / 4) === 0 ? steps[(t * 4) / ppqn] : ticks[t];
      assert.equal(
        tickToSampleOffset(t, rate, tempos[0][1], ppqn, swing),
        expected,
        "TS tick " + t,
      );
    }
  }
  const left = Array(128);
  for (let i = 0; i < 128; i++)
    Object.defineProperty(left, i, {
      set() {
        frame++;
      },
      configurable: true,
    });
  const right = new Float32Array(128);
  for (const [index, [at, bpm]] of tempos.entries()) {
    assert.equal(frame, at);
    p.port.onmessage({
      data: { config: { ...config, bpm }, start: index === 0 },
    });
    const end = tempos[index + 1]?.[0] ?? ticks.at(-1) + 1;
    while (frame < end) {
      const n = Math.min(128, end - frame);
      const channel =
        n === 128 ? left : Object.create(left, { length: { value: n } });
      p.process([], [[channel, right]]);
    }
  }
  assert.deepEqual(seenTicks, ticks);
  assert.deepEqual(seenSteps, steps);
}
vectors("timing").forEach(schedule);

const { state } = vectors("project");
const { groups, hits } = vectors("choke");
global.sampleRate = 48000;
const p = new Pulse(),
  pads = [],
  buffers = [];
const send = (data) => p.port.onmessage({ data });
p.port.postMessage = () => {};
for (const [slot, group] of Object.entries(groups)) {
  const id = Number(slot);
  pads[id] = {
    ...state.banks[0][0],
    id,
    rate: sampleRate,
    group: group && group + Math.floor(id / L.pads) * L.chokeGroups,
  };
  buffers[id] = [new Float32Array(48000).fill(0.25)];
  send({ id, buf: buffers[id] });
}
send({ config: { events: [], pads, total: L.ppqn * 4, bpm: 120 } });
for (const [slot, expected] of hits) {
  send({ hit: [slot, 127] });
  // Observe after the anti-click release, while every non-choked voice is still long-lived.
  p.process([], [[new Float32Array(512), new Float32Array(512)]]);
  const live = p.voices
    .filter((v) => v.live)
    .map((v) => buffers.indexOf(v.b))
    .sort((a, b) => a - b);
  assert.deepEqual(live, expected, "after slot " + slot);
}

const typed = [];
for (const { rule, set, drop = [], reject, semantic } of vectors(
  "invariants",
)) {
  const value = structuredClone(state);
  for (const key of [...Object.keys(set), ...drop]) {
    const parts = key.split("."),
      last = parts.pop();
    const parent = parts.reduce((obj, k) => obj[k], value);
    if (drop.includes(key)) delete parent[last];
    else parent[last] = set[key];
  }
  assert.equal(snapshot(value), !reject || !!semantic, rule);
  if (rule === "short reverse") {
    const tiny = new Pulse();
    const post = (data) => tiny.port.onmessage({ data });
    post({ id: 0, buf: [new Float32Array(100)] });
    post({
      config: {
        events: [],
        pads: [{ ...value.banks[0][0], rate: 48000 }],
        total: 1920,
        bpm: 120,
      },
    });
    tiny.trigger(0, 127);
    assert.equal(tiny.voices.find((v) => v.live)?.x, 0, rule);
  }
  if (!reject) typed.push(value);
}
for (const { canonical, sha256 } of vectors("canonical"))
  assert.equal(createHash("sha256").update(canonical).digest("hex"), sha256);
for (const { record, hash } of vectors("ledger").rows) {
  assert.equal(createHash("sha256").update(record).digest("hex"), hash);
  const row = JSON.parse(record);
  assert.ok(valid(row));
  assert.ok(!valid({ ...row, schema_version: 99 }));
}

// Compile actual fixture literals, not type assertions or widened JSON imports.
function typecheck() {
  const dir = fs.mkdtempSync(
    path.join(require("node:os").tmpdir(), "eli-contract-"),
  );
  try {
    fs.copyFileSync(
      path.resolve(__dirname, "../eli_workspace.ts"),
      path.join(dir, "eli_workspace.ts"),
    );
    const lines = [
      'import type { EliClientState, PatternHit, ChokeGroup, PadIndex, SnapshotRecord } from "./eli_workspace";',
    ];
    for (const {
      bpm,
      ppqn,
      bars,
      song,
      cuts,
      clips,
      swing,
      mixer,
      raw,
      banks,
    } of typed) {
      const client = {
        bpm,
        ppqn,
        bars,
        song,
        cuts,
        clips,
        swingPct: swing,
        trackCount: mixer.limit,
      };
      lines.push(
        JSON.stringify(client) +
          ' satisfies Pick<EliClientState,"bpm"|"ppqn"|"bars"|"song"|"cuts"|"clips"|"swingPct"|"trackCount">;',
      );
      lines.push(JSON.stringify(raw) + " satisfies PatternHit[];");
      lines.push(
        JSON.stringify(banks[0].map((p) => p.group)) +
          " satisfies ChokeGroup[];",
      );
    }
    for (const { record } of vectors("ledger").rows)
      lines.push(
        record.replace(/"time_ns":(\d+)/, '"time_ns":$1n') +
          " satisfies SnapshotRecord;",
      );
    for (const [type, n] of [
      ["PadIndex", L.pads],
      ["ChokeGroup", L.chokeGroups + 1],
    ])
      lines.push(
        "// @ts-expect-error outside schema range",
        n + " satisfies " + type + ";",
      );
    const file = path.join(dir, "fixtures.ts");
    fs.writeFileSync(
      file,
      lines
        .map((s) =>
          s.startsWith("{")
            ? s.replace(/^(.*) satisfies /, "($1) satisfies ")
            : s,
        )
        .join("\n"),
    );
    const check = spawnSync(
      "npx",
      [
        "--offline",
        "-y",
        "-p",
        "typescript@5",
        "tsc",
        "--strict",
        "--noEmit",
        "--target",
        "ES2020",
        file,
      ],
      { encoding: "utf8", timeout: 15000, cwd: dir },
    );
    if (
      check.error?.code === "ENOENT" ||
      /ENOTCACHED|cache mode is 'only-if-cached'/.test(check.stderr)
    )
      console.warn(
        "SKIP strict fixture types: offline; prime with npx -y -p typescript@5 tsc --version",
      );
    else
      assert.equal(
        check.status,
        0,
        [check.error, check.stdout, check.stderr].join("\n"),
      );
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
typecheck();
console.log(
  "Shared vectors: exact worklet ticks, swung steps, choke, schema and digests OK",
);
