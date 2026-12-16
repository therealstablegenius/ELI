// 480 PPQN. Swing positions are rounded to a 96 PPQN lattice.
class Pulse extends AudioWorkletProcessor {
  constructor() {
    super();
    this.mem = [];
    this.voices = Array.from({ length: 64 }, () => ({ live: false }));
    this.on = false;
    this.frames=0;this.peak=0;this.phase = 0;
    this.index = 0;
    this.port.onmessage = ({ data: d }) => {
      if (d.buf) this.mem[d.id] = d.buf;
      if (d.config) {
        this.c = d.config;
        this.phase %= this.c.total;
        this.index = this.c.events.findIndex((e) => e.t >= this.phase);
        if (this.index < 0) this.index = this.c.events.length;
      }
      if (d.start) {
        this.phase = 0;
        this.index = 0;
        this.on = true;
      }
      if (d.stop) {
        this.on = false;
        for (let v of this.voices) v.live = false;
      }
      if (d.hit) this.trigger(...d.hit);
    };
  }
  trigger(i, vel) {
    let p = this.c.pads[i];
    if (!p || p.mute) return;
    const high=vel>100 && p.layer!=null;
    let b=this.mem[high?p.layer:p.id];
    if (!b) return;
    let a = this.voices[0];
    for(let n=0;n<this.voices.length;n++){let v=this.voices[n];
      if (p.group && p.group === v.group && v.live)
        v.left = Math.min(v.left, 64);
      if (!v.live || v.left < a.left) a = v;
    }
    let len = b[0].length,
      rate = ((high?p.layerRate:p.rate) / sampleRate) * 2 ** (p.tune / 12);
    a.live = true;
    a.group = p.group;
    a.b = b;
    a.x = p.rev ? Math.floor(p.end * len) - 1 : Math.floor(p.start * len);
    a.dx = p.rev ? -rate : rate;
    a.left = a.size = Math.max(1, Math.floor(((p.end - p.start) * len) / rate));
    a.begin = a.x;
    a.period = a.size;
    if (p.loop) a.left = a.size *= 4;
    a.l = a.r = 0;
    a.low = 1 - Math.exp((-6.283185 * p.cut) / sampleRate);
    a.g = (p.gain * vel) / 30000;
    a.pan = p.pan / 100;
    a.at = Math.max(1, (p.attack * sampleRate) / 1000);
    a.rel = Math.max(64, (p.fade * sampleRate) / 1000);
  }
  process(_, out) {
    let [L, R] = out[0],
      c = this.c;
    if (!c) return true;
    for (let j = 0; j < L.length; j++) {
      if (this.on) {
        while (
          this.index < c.events.length &&
          c.events[this.index].t <= this.phase + 1e-7
        ) {
          let e = c.events[this.index++];
          if (e.i < 0) this.port.postMessage(e);
          else {this.trigger(e.i,e.v);if(c.send)this.port.postMessage(e)}
        }
        this.phase += (c.bpm * 8) / sampleRate;
        if (this.phase >= c.total - 1e-7) {
          this.phase = Math.max(0, this.phase - c.total);
          this.index = 0;
        }
      }
      let l = 0,
        r = 0;
      for (let k = 0; k < 64; k++) {
        let v = this.voices[k];
        if (!v.live) continue;
        let x = v.x | 0,
          g = v.g * Math.min(1, (v.size - v.left) / v.at, v.left / v.rel);
        v.l += v.low * ((v.b[0][x] || 0) - v.l);
        v.r += v.low * (((v.b[1] || v.b[0])[x] || 0) - v.r);
        l += g * v.l * Math.min(1, 1 - v.pan);
        r += g * v.r * Math.min(1, 1 + v.pan);
        v.x += v.dx;
        if (--v.left <= 0) v.live = false;
        else if (v.left % v.period === 0) v.x = v.begin;
      }
      L[j]=Math.tanh(l*(c.boost??1));R[j]=Math.tanh(r*(c.boost??1))
      if(c.stats)this.peak=Math.max(this.peak,Math.abs(L[j]),Math.abs(R[j]))
    }
    if(c.stats&&(this.frames+=L.length)>sampleRate/8){let count=0;for(let k=0;k<64;k++)if(this.voices[k].live)count++;this.port.postMessage({stats:true,count,peak:this.peak});this.peak=this.frames=0}
    return true;
  }
}
registerProcessor("pulse53", Pulse);
