// Lossless capture worklet: raw float PCM with the context frame of each
// block. Blocks come from a preallocated pool and are transferred to the main
// thread, which copies them and hands them back ({recycle}). No allocation in
// process() beyond postMessage itself; the message object is reused.
class Capture extends AudioWorkletProcessor {
  constructor(o) {
    super();
    const p = (o && o.processorOptions) || {};
    this.size = p.block || 4096;
    this.ch = p.channels === 1 ? 1 : 2;
    this.pool = [];
    for (let i = 0; i < (p.pool || 48); i++) {
      const b = [];
      for (let c = 0; c < this.ch; c++) b.push(new Float32Array(this.size));
      this.pool.push(b);
    }
    this.cur = null;
    this.fill = 0;
    this.on = false;
    this.drops = 0;
    this.frame0 = 0;
    this.msg = { frame: 0, length: 0, data: null, drops: 0, last: false };
    this.list = [];
    this.port.onmessage = ({ data: d }) => {
      if (!d) return;
      if (d.recycle) this.pool.push(d.recycle);
      if (d.start) this.on = true;
      if (d.stop && this.on) {
        this.on = false;
        this.flush(true);
      }
    };
  }
  flush(last) {
    const m = this.msg;
    m.frame = this.frame0;
    m.length = this.fill;
    m.data = this.cur;
    m.drops = this.drops;
    m.last = last;
    this.list.length = 0;
    if (this.cur) for (let c = 0; c < this.ch; c++) this.list.push(this.cur[c].buffer);
    this.port.postMessage(m, this.list);
    this.cur = null;
    this.fill = 0;
  }
  process(inputs) {
    if (!this.on) return true;
    const inp = inputs[0] || [],
      n = 128,
      frame = currentFrame;
    if (!this.cur) {
      this.cur = this.pool.pop() || null;
      this.frame0 = frame;
      if (!this.cur) {
        this.drops += n;
        return true;
      }
    }
    for (let c = 0; c < this.ch; c++) {
      const src = inp[c] || inp[0],
        dst = this.cur[c];
      if (src) dst.set(src, this.fill);
      else dst.fill(0, this.fill, this.fill + n);
    }
    this.fill += n;
    if (this.fill >= this.size) this.flush(false);
    return true;
  }
}
registerProcessor("eli-capture", Capture);
