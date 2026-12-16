// 480 PPQN. Swing positions are rounded to a 96 PPQN lattice.
// Standalone mirror of schema/eli.schema.json (tests/contracts.cjs).
// prettier-ignore
const LIMITS = {
  "ppqn": 480,
  "swingPPQN": 96,
  "minSwing": 50,
  "maxSwing": 75,
  "minBpm": 40,
  "maxBpm": 240,
  "pads": 16,
  "trackCounts": [
    16,
    64
  ],
  "voices": 64,
  "chokeGroups": 8,
  "minVelocity": 1,
  "maxVelocity": 127,
  "stepsPerBar": 16,
  "minBars": 1,
  "maxBars": 8,
  "patterns": 8,
  "maxChain": 32,
  "maxOffset": 90,
  "maxCuts": 15,
  "sliceMin": 0,
  "sliceMax": 1,
  "fps": 30,
  "maxClips": 64,
  "maxSource": 86400,
  "minSource": 0.01,
  "minDuration": 0.033,
  "maxDuration": 7200,
  "sourceTolerance": 0.04
};
const SLOTS = LIMITS.pads * LIMITS.trackCounts[1];
const BAR = 4 * LIMITS.ppqn;
const inRange = (n, lo, hi) => Number.isFinite(n) && n >= lo && n <= hi;
const indexOfSlot = (i) => Number.isInteger(i) && i >= 0 && i < SLOTS;
const validHit = (i, v) =>
  indexOfSlot(i) && Number.isInteger(v) && inRange(v, LIMITS.minVelocity, LIMITS.maxVelocity);
const bufferId = (id) => Number.isSafeInteger(id) && id >= 0;

// Pad overdub transport. Audio capture and video scrubbing have separate
// devices; the worklet never implicitly starts either. Invalid edges are no-ops.
const transitions = {
  STOPPED: { arm: "ARMED", start: "PLAYING", scrub: "SCRUBBING" },
  ARMED: { disarm: "STOPPED", start: "RECORDING" },
  PLAYING: { arm: "RECORDING", stop: "STOPPED" },
  RECORDING: { disarm: "PLAYING", stop: "ARMED" },
  SCRUBBING: { stop: "STOPPED" },
};
function transport(state, command) {
  return transitions[state][command] ?? state;
}

// Shape every voice once, outside the callback. A stolen slot keeps no
// reference to its previous playback state after its tail has been mixed.
function voice() {
  return {
    live: false,
    group: 0,
    b: null,
    x: 0,
    dx: 0,
    left: 0,
    size: 0,
    begin: 0,
    period: 0,
    l: 0,
    r: 0,
    low: 0,
    g: 0,
    pan: 0,
    at: 0,
    rel: 0,
    outL: 0,
    outR: 0,
  };
}
const ramp = (t) => (t >= 1 ? 1 : 0.5 - 0.5 * Math.cos(Math.PI * t));

function sample(v, guard) {
  const x = v.x | 0,
    elapsed = v.size - v.left;
  // Four-pass loops need guards at the internal wrap points as well.
  const pos = v.size === v.period ? elapsed : elapsed % v.period;
  // Preserve the original linear slope of deliberately long user fades.
  const attack = elapsed / v.at,
    release = v.left / v.rel;
  const gain =
    v.g *
    Math.min(
      v.at > guard * 2.5 ? attack : ramp(attack),
      v.rel > guard * 2.5 ? release : ramp(release),
      ramp(Math.min(pos / guard, (v.period - pos) / guard)),
    );
  v.l += v.low * ((v.b[0][x] || 0) - v.l);
  v.r += v.low * (((v.b[1] || v.b[0])[x] || 0) - v.r);
  v.outL = gain * v.l * Math.min(1, 1 - v.pan);
  v.outR = gain * v.r * Math.min(1, 1 + v.pan);
  v.x += v.dx;
  if (--v.left <= 0) v.live = false;
  else if (pos + 1 === v.period) v.x = v.begin;
}

// A lane is sorted before posting. Its swing is constant, so no sorting or
// per-event allocation on the render thread. Seek only on configuration changes.
function seek(events, phase, shift, span) {
  let lo = 0,
    hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (due(events[mid], shift, span) < phase) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
function due(e, shift, span) {
  if (!Number.isFinite(e?.t)) return -1;
  return shift ? Math.min(e.t + shift, (Math.floor(e.t / span) + 1) * span - 1) : e.t;
}
class Pulse extends AudioWorkletProcessor {
  constructor() {
    super();
    this.mem = [];
    this.voices = Array.from({ length: LIMITS.voices }, voice);
    this.tail = new Array(SLOTS).fill(null);
    this.guard = Math.ceil(sampleRate * 0.002);
    this.fadeL = new Float32Array(this.guard);
    this.fadeR = new Float32Array(this.guard);
    this.fadeIndex = 0;
    // MessagePort is also available for standalone file:// use. Do not rely
    // on shared memory or block on the producer. Drop new hits on overflow.
    this.queue = Array.from({ length: 128 }, () => ({ frame: 0, i: 0, v: 0 }));
    this.pending = this.units = this.frame = 0;
    this.state = "STOPPED";
    this.stopPending = false;
    this.notifyStart = false;
    this.startStamp = { started: 0 };
    this.stats = { stats: true, count: 0, peak: 0, prePeak: 0, busPeak: 0 };
    this.frames = 0;
    this.phase = 0;
    this.clickTick = 0;
    this.clickLeft = 0;
    this.clickPhase = 0;
    this.clickFreq = 1560;
    this.index = 0;
    this.port.onmessage = ({ data: d }) => {
      if (!d || typeof d !== "object") return;
      if (
        bufferId(d.id) &&
        Array.isArray(d.buf) &&
        inRange(d.buf.length, 1, 2) &&
        d.buf[0] instanceof Float32Array &&
        d.buf[0].length &&
        (d.buf.length === 1 ||
          (d.buf[1] instanceof Float32Array && d.buf[1].length === d.buf[0].length))
      )
        this.mem[d.id] = d.buf;
      if (d.config) {
        const c = d.config;
        if (
          !Array.isArray(c.pads) ||
          c.pads.length > SLOTS ||
          !Array.isArray(c.events) ||
          (c.offbeats != null && !Array.isArray(c.offbeats)) ||
          !Number.isInteger(c.bpm) ||
          !inRange(c.bpm, LIMITS.minBpm, LIMITS.maxBpm) ||
          !Number.isInteger(c.total) ||
          !inRange(c.total, 1, BAR * LIMITS.maxBars * LIMITS.maxChain) ||
          !inRange(c.boost ?? 1, 0, 4) ||
          !inRange(c.swing ?? 50, LIMITS.minSwing, LIMITS.maxSwing) ||
          !Number.isInteger(c.bars ?? 1) ||
          !inRange(c.bars ?? 1, 1, LIMITS.maxBars)
        )
          return;
        this.c = c;
        this.offbeats = c.offbeats ?? [];
        this.changed = true;
      }
      if (typeof d.arm === "boolean") this.state = transport(this.state, d.arm ? "arm" : "disarm");
      if (d.scrub === true) this.state = transport(this.state, "scrub");
      if (d.start === true && (this.state === "STOPPED" || this.state === "ARMED")) {
        this.notifyStart = d.notifyStart === true;
        this.changed = true;
        if (!d.continue) this.units = this.phase = this.index = this.odd = 0;
        this.clickTick = Math.ceil(this.units / sampleRate / 480) * 480;
        this.state = transport(this.state, "start");
      }
      if (Number.isFinite(d.seekTicks) && d.seekTicks >= 0) {
        this.units = d.seekTicks * sampleRate;
        this.phase = d.seekTicks;
        this.changed = true;
        this.clickTick = Math.ceil(d.seekTicks / 480) * 480;
      }
      if (d.stop === true) {
        this.notifyStart = false;
        this.state = transport(this.state, "stop");
        this.pending = 0;
        this.stopPending = true;
      }
      if (
        Array.isArray(d.hit) &&
        validHit(d.hit[0], d.hit[1]) &&
        this.c &&
        this.pending < this.queue.length
      ) {
        const frame = d.frame ?? 0;
        const now = typeof currentFrame === "number" ? currentFrame : this.frame;
        if (!Number.isSafeInteger(frame) || frame < 0 || frame > now + sampleRate) return;
        // Descending sample time, FIFO for simultaneous pad hits.
        let k = this.pending++;
        const slot = this.queue[k];
        while (k && this.queue[k - 1].frame <= frame) {
          this.queue[k] = this.queue[k - 1];
          k--;
        }
        slot.frame = frame;
        slot.i = d.hit[0];
        slot.v = d.hit[1];
        this.queue[k] = slot;
      }
    };
  }
  // Sum the next 2 ms into one bounded circular buffer. This releases the
  // voice immediately without dropping a non-zero sample, even if every
  // slot is occupied. A voice replaced before its first sample is silent.
  release(v) {
    if (!v.live) return;
    if (v.left < v.size) {
      let k = this.fadeIndex;
      for (let n = 0; n < this.guard && v.live; n++) {
        const scale = ramp(1 - n / this.guard);
        sample(v, this.guard);
        this.fadeL[k] += scale * v.outL;
        this.fadeR[k] += scale * v.outR;
        if (++k === this.guard) k = 0;
      }
    }
    v.live = false;
  }
  trigger(i, vel) {
    let p = this.c.pads[i];
    if (
      !p ||
      p.mute ||
      !inRange(p.start, LIMITS.sliceMin, LIMITS.sliceMax) ||
      !inRange(p.end, LIMITS.sliceMin, LIMITS.sliceMax) ||
      p.end <= p.start ||
      !inRange(p.tune, -24, 24) ||
      !inRange(p.gain, 0, 225) ||
      !inRange(p.pan, -100, 100) ||
      !inRange(p.attack, 0, 300) ||
      !inRange(p.fade, 0, 2000) ||
      !inRange(p.cut, 60, 20000) ||
      !Number.isInteger(p.group) ||
      (p.group !== 0 &&
        Math.floor((p.group - 1) / LIMITS.chokeGroups) !== Math.floor(i / LIMITS.pads))
    )
      return;
    const high = vel > 100 && p.layer != null;
    const id = high ? p.layer : p.id;
    if (!bufferId(id) || !inRange(high ? p.layerRate : p.rate, 1, 1000000)) return;
    let b = this.mem[id];
    if (!b) return;
    let a = this.voices[0];
    for (let n = 0; n < this.voices.length; n++) {
      let v = this.voices[n];
      if (p.group && p.group === v.group && v.live) this.release(v);
      if (!v.live || (a.live && v.left < a.left)) a = v;
    }
    this.release(a);
    let len = b[0].length,
      rate = ((high ? p.layerRate : p.rate) / sampleRate) * 2 ** (p.tune / 12);
    a.live = true;
    a.group = p.group;
    a.b = b;
    const first = Math.floor(p.start * len);
    a.x = p.rev ? Math.max(first, Math.floor(p.end * len) - 1) : first;
    a.dx = p.rev ? -rate : rate;
    a.left = a.size = Math.max(1, Math.floor(((p.end - p.start) * len) / rate));
    a.begin = a.x;
    a.period = a.size;
    if (p.loop) a.left = a.size *= 4;
    a.l = a.r = 0;
    a.low = 1 - Math.exp((-6.283185 * p.cut) / sampleRate);
    a.g = (p.gain * vel) / 30000;
    a.pan = p.pan / 100;
    a.at = Math.max(this.guard, (p.attack * sampleRate) / 1000);
    a.rel = Math.max(this.guard, (p.fade * sampleRate) / 1000);
  }
  next() {
    const a = this.c.events,
      b = this.offbeats;
    const t = this.index < a.length ? due(a[this.index], 0, this.span) : Infinity;
    const u = this.odd < b.length ? due(b[this.odd], this.shift, this.span) : Infinity;
    this.takeOdd =
      u < t ||
      (u === t &&
        u !== Infinity &&
        Number.isInteger(b[this.odd]?.order) &&
        Number.isInteger(a[this.index]?.order) &&
        b[this.odd].order < a[this.index].order);
    this.tick = this.takeOdd ? u : t;
    this.deadline = this.tick * sampleRate;
  }
  // Positive offsets on the last odd step can land on the same clamped
  // tick after swing. Preserve the compiler's original track/pad order for
  // choke groups and voice stealing. At most one event per slot per step.
  dispatchTail(c) {
    let first = SLOTS,
      last = -1;
    const tick = this.tick;
    do {
      const e = this.offbeats[this.odd++];
      if (e && e.t >= 0 && e.t < c.total && validHit(e.i, e.v)) {
        this.tail[e.i] = e;
        if (e.i < first) first = e.i;
        if (e.i > last) last = e.i;
      }
      this.next();
    } while (this.takeOdd && this.tick === tick);
    for (let i = first; i <= last; i++) {
      const e = this.tail[i];
      if (!e) continue;
      this.tail[i] = undefined;
      this.trigger(e.i, e.v);
      if (c.send) this.port.postMessage(e);
    }
  }
  process(_, out) {
    const L = out[0][0],
      R = out[0][1],
      c = this.c;
    if (!c) return true;
    const frame = typeof currentFrame === "number" ? currentFrame : this.frame;
    this.frame = frame + L.length;
    if (this.notifyStart) {
      this.startStamp.started = frame;
      this.port.postMessage(this.startStamp);
      this.notifyStart = false;
    }
    const wrap = c.total * sampleRate;
    const playing = this.state === "PLAYING" || this.state === "RECORDING";
    const boost = c.boost ?? 1,
      stats = this.stats;
    if (this.stopPending) {
      for (let n = 0; n < this.voices.length; n++) this.release(this.voices[n]);
      this.stopPending = false;
    }
    if (this.changed) {
      this.units %= wrap;
      this.phase = this.units / sampleRate;
      this.span = (c.bars ?? 1) * BAR;
      this.shift =
        (LIMITS.ppqn / LIMITS.swingPPQN) *
        Math.round((LIMITS.swingPPQN / 2) * ((c.swing ?? 50) / 100 - 0.5));
      this.index = seek(c.events, this.phase, 0, this.span);
      this.odd = seek(this.offbeats, this.phase, this.shift, this.span);
      this.changed = false;
      this.next();
    }
    for (let j = 0; j < L.length; j++) {
      while (this.pending && this.queue[this.pending - 1].frame <= frame + j) {
        const hit = this.queue[--this.pending];
        this.trigger(hit.i, hit.v);
      }
      if (playing) {
        while (this.deadline <= this.units + sampleRate * 1e-7) {
          if (this.takeOdd && this.tick >= 0 && this.tick % this.span === this.span - 1) {
            this.dispatchTail(c);
            continue;
          }
          const e = this.takeOdd ? this.offbeats[this.odd++] : c.events[this.index++];
          this.next();
          if (!e || !inRange(e.t, 0, c.total) || e.t >= c.total) continue;
          if (
            e.i === -2 ||
            (e.i === -1 &&
              Number.isInteger(e.s ?? 0) &&
              inRange(e.s ?? 0, 0, (this.span / BAR) * LIMITS.stepsPerBar - 1) &&
              Number.isInteger(e.k ?? 0) &&
              inRange(e.k ?? 0, 0, LIMITS.patterns - 1))
          )
            this.port.postMessage(e);
          else if (validHit(e.i, e.v)) {
            this.trigger(e.i, e.v);
            if (c.send) this.port.postMessage(e);
          }
        }
        if (c.click && this.units / sampleRate >= this.clickTick - 1e-7) {
          this.clickLeft = Math.round(sampleRate * 0.045);
          this.clickPhase = 0;
          this.clickFreq = this.clickTick % 1920 === 0 ? 2093 : 1560;
          this.clickTick += 480;
          if (this.clickTick >= c.total) this.clickTick -= c.total;
        }
        // Integer tick numerator prevents accumulated fractional-sample drift.
        this.units += c.bpm * (LIMITS.ppqn / 60);
        if (this.units >= wrap) {
          this.units -= wrap;
          this.index = this.odd = 0;
          this.next();
        }
      }
      let l = this.fadeL[this.fadeIndex],
        r = this.fadeR[this.fadeIndex];
      this.fadeL[this.fadeIndex] = this.fadeR[this.fadeIndex] = 0;
      if (++this.fadeIndex === this.guard) this.fadeIndex = 0;
      for (let k = 0; k < LIMITS.voices; k++) {
        let v = this.voices[k];
        if (!v.live) continue;
        sample(v, this.guard);
        l += v.outL;
        r += v.outR;
      }
      if (this.clickLeft > 0) {
        let env = this.clickLeft / (sampleRate * 0.045);
        this.clickPhase += 6.283185 * this.clickFreq / sampleRate;
        let click = Math.sin(this.clickPhase) * env * env * 0.5;
        l += click; r += click;
        this.clickLeft--;
      }
      L[j] = Math.tanh(l * boost);
      R[j] = Math.tanh(r * boost);
      if (c.stats) {
        const pre = Math.max(Math.abs(l), Math.abs(r));
        stats.prePeak = Math.max(stats.prePeak, pre);
        stats.busPeak = Math.max(stats.busPeak, pre * boost);
        stats.peak = Math.max(stats.peak, Math.abs(L[j]), Math.abs(R[j]));
      }
    }
    this.phase = this.units / sampleRate;
    if (c.stats && (this.frames += L.length) > sampleRate / 8) {
      let count = 0;
      for (let k = 0; k < LIMITS.voices; k++) if (this.voices[k].live) count++;
      stats.count = count;
      this.port.postMessage(stats);
      stats.peak = stats.prePeak = stats.busPeak = this.frames = 0;
    }
    return true;
  }
}
registerProcessor("pulse53", Pulse);
