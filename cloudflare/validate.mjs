// Validate workstation v1 before touching account storage.
const n = (x, a, b) => Number.isFinite(x) && x >= a && x <= b
const i = (x, a, b) => Number.isInteger(x) && n(x, a, b)
const list = (xs, a, b, fn) => Array.isArray(xs) && i(xs.length, a, b) && xs.every(fn)
const wav = s => {
  if (typeof s !== 'string' || s.length < 64 || s.length%4 || !s.startsWith('UklGR') || /[^A-Za-z0-9+/=]/.test(s)) return false
  const h = atob(s.slice(0, 60))
  const d = new DataView(Uint8Array.from(h, c=>c.charCodeAt(0)).buffer)
  const bytes = 3*s.length/4-(s.endsWith('==') ? 2 : s.endsWith('=') ? 1 : 0)
  return h.slice(8,16) === 'WAVEfmt ' && h.slice(36,40) === 'data' &&
    d.getUint16(20,true) === 1 && i(d.getUint16(22,true),1,2) &&
    i(d.getUint32(24,true),8000,384000) && d.getUint16(34,true) === 16 &&
    d.getUint32(40,true) === bytes-44 && d.getUint32(4,true) === bytes-8
}
export function validProject(d) {
  try {
    const m = d.mixer
    if (!(d.version === 1 && d.ppqn === 480 && [16,64].includes(m.limit) &&
      n(d.bpm,40,240) && n(d.swing,50,75) && n(d.quant,0,100) && n(d.beatGain,0,130) &&
      n(d.sensitivity,5,85) && n(d.gap,40,600) && i(d.bars,1,8) && i(d.pattern,0,7) &&
      i(d.bank,0,m.limit-1) && d.banks[d.bank] && i(m.master,-24,12) && i(m.velocity,1,127) &&
      i(m.inChannel,0,16) && list(m.notes,16,16,x=>i(x,0,127)) &&
      list(m.strips,64,64,t=>typeof t.name==='string' && t.name.length<=20 &&
        i(t.volume,0,150) && i(t.pan,-100,100) && i(t.channel,1,16) && i(t.gate,1,480) && i(t.transpose,-24,24)) &&
      list(d.design,5,5,x=>n(x,0,3000)) && list(d.song,1,32,x=>i(x,0,7)) &&
      list(d.cuts,0,128,x=>n(x,0,1)) && list(d.raw,0,100000,x=>i(x.b,0,m.limit-1) && i(x.i,0,15) &&
        i(x.k,0,7) && n(x.velocity,0,127) && i(x.offset,-90,90)) &&
      list(d.samples,1,4096,wav))) return false
    const sample = x => i(x,0,d.samples.length-1)
    const pad = p => sample(p.id) && (p.layer==null || sample(p.layer)) && n(p.start,0,1) &&
      n(p.end,0,1) && p.start < p.end && i(p.group,0,8) && n(p.cut,60,20000) &&
      n(p.tune,-24,24) && n(p.gain,0,150) && n(p.pan,-100,100) && n(p.attack,0,300) && n(p.fade,0,2000)
    const lane = a => list(a,8,8,x=>list(x,16,16,row=>list(row,128,128,v=>n(v,0,127))))
    return Array.isArray(d.lanes) && d.lanes.length === d.banks.length &&
      list(d.banks,1,m.limit,(bank,k)=>bank===null ? d.lanes[k]===null : list(bank,16,16,pad) && lane(d.lanes[k])) &&
      list(d.vocals,0,1024,v=>sample(v.id) && n(v.gain,0,150) && n(v.ms,-1000,600000)) &&
      list(d.clips,0,1000,c=>/^[a-f0-9]{64}\.(mp4|m4v|mov|webm|mkv)$/.test(c.key) &&
        n(c.duration,.033,7200) && n(c.start,0,86400))
  } catch { return false }
}
