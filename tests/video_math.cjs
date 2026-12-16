// Video Console: the exported .cube must match the preview shader, and EDL timecode
// must count whole frames. Pulls the real functions out of video.html.
const fs = require('fs'), path = require('path'), assert = require('assert')
const html = fs.readFileSync(path.join(__dirname, '..', 'video.html'), 'utf8')

function grab(name) {
  const start = html.indexOf('function ' + name + '(')
  assert(start >= 0, 'missing ' + name)
  let depth = 0
  for (let i = html.indexOf('{', start); i < html.length; i++) {
    if (html[i] === '{') depth++
    else if (html[i] === '}' && --depth === 0) return html.slice(start, i + 1)
  }
  throw Error('unterminated ' + name)
}

const P = new Function('return {' + /var P=\{[^\n]*\n([^}]*)\}/.exec(html)[1] + '}')()
const S = {fps: 24}
const wheels = {lift: {x: 0, y: 0}, gamma: {x: 0, y: 0}, gain: {x: 0, y: 0}}
const clamp = (v, a, b) => Math.min(b, Math.max(a, v))
const api = new Function('P', 'S', 'wheels', 'clamp',
  [grab('wheelRGB'), grab('transform'), grab('frames'), grab('tcFrames'), grab('tc')].join('\n') +
  '\nreturn {transform, frames, tcFrames, tc}')(P, S, wheels, clamp)

// GLSL reference for hueRot: mat3(a..i) fills columns; c*m dots c with each column.
function shaderHue(c, hue) {
  const a = hue * Math.PI, co = Math.cos(a), si = Math.sin(a)
  const m = [.299+.701*co+.168*si, .587-.587*co+.330*si, .114-.114*co-.497*si,
    .299-.299*co-.328*si, .587+.413*co+.035*si, .114-.114*co+.292*si,
    .299-.3*co+1.25*si, .587-.588*co-1.05*si, .114+.886*co-.203*si]
  const col = k => m.slice(k * 3, k * 3 + 3)
  return [0, 1, 2].map(k => col(k).reduce((n, v, i) => n + v * c[i], 0)).map(v => clamp(v, 0, 1))
}

let checked = 0
for (const hue of [-0.75, -1/3, 0.2, 0.5, 1]) {
  P.hue = hue
  for (let r = 0; r <= 1; r += .25) for (let g = 0; g <= 1; g += .25) for (let b = 0; b <= 1; b += .25) {
    const got = api.transform([r, g, b]), want = shaderHue([r, g, b], hue)
    got.forEach((v, i) => assert(Math.abs(v - want[i]) < 1e-9, `hue ${hue} rgb ${[r, g, b]}: ${got} vs ${want}`))
    checked++
  }
}
P.hue = 0

// One hour of 29.97 is 107,892 frames, which non-drop timecode labels 00:59:56:12.
S.fps = 29.97
assert.strictEqual(api.frames(3600), 107892)
assert.strictEqual(api.tcFrames(107892), '00:59:56:12')
assert.strictEqual(api.tc(3600), '00:59:56:12')
S.fps = 23.976
assert.strictEqual(api.tcFrames(24), '00:00:01:00')
S.fps = 25
assert.strictEqual(api.tc(1.5), '00:00:01:12')

console.log(`Video console: .cube hue matches shader on ${checked} samples; frame-based NDF timecode OK`)
