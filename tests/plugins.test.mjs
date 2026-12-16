// node tests/plugins.test.mjs  - static checks of the Plugins catalog and definition packs (no browser)
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import assert from 'node:assert/strict'

const root = join(dirname(fileURLToPath(import.meta.url)), '..'), read = (p) => readFileSync(join(root, p), 'utf8')
const catalog = JSON.parse(read('assets/plugins/catalog.json')).plugins
const free = JSON.parse(read('assets/plugins/free.json')).plugins
const studio = JSON.parse(read('assets/plugins/studio.json')).plugins
const src = read('assets/plugins.js')

// the module defines itself and nothing else at load
const sandbox = { window: {}, setTimeout, clearTimeout }
vm.runInNewContext(src, sandbox)
const P = sandbox.window.ELIPlugins
assert.ok(P && typeof P.mount === 'function' && typeof P.unmount === 'function' && typeof P.printTarget === 'function')
assert.equal(Object.keys(sandbox.window).join(), 'ELIPlugins', 'plugins.js must only define window.ELIPlugins')
const { INST, FX } = P._internal

assert.equal(catalog.length, 100, 'exactly 100 plugins')
assert.equal(new Set(catalog.map((p) => p.id)).size, 100, 'unique ids')
assert.equal(new Set(catalog.map((p) => p.name.toLowerCase())).size, 100, 'unique names')
assert.equal(catalog.filter((p) => p.tier === 'free').length, 10, '10 free')
assert.equal(catalog.filter((p) => p.tier === 'studio').length, 90, '90 Studio')
const inst = catalog.filter((p) => p.kind === 'instrument'), fx = catalog.filter((p) => p.kind === 'effect')
assert.equal(inst.length + fx.length, 100)
assert.ok(inst.length >= 55 && fx.length >= 35, 'about 60 instruments and 40 effects')
assert.ok(inst.some((p) => p.tier === 'free') && fx.some((p) => p.tier === 'free'), 'free mix of both kinds')
assert.ok(!/\bvst\b/i.test(JSON.stringify(catalog) + src.replace(/^\s*\/\/.*$/gm, '')), 'no VST naming in the product')
const engines = new Set()
for (const p of catalog) {
  for (const k of ['id', 'name', 'category', 'kind', 'tier', 'desc']) assert.equal(typeof p[k], 'string', p.id + ' ' + k)
  assert.ok(Array.isArray(p.tags) && p.tags.length, p.id + ' tags')
  assert.ok(p.desc.length > 10 && p.desc.length < 120, p.id + ' one-line description')
  const inFree = Object.hasOwn(free, p.id), inStudio = Object.hasOwn(studio, p.id)
  assert.ok(inFree !== inStudio, p.id + ' must be defined in exactly one pack')
  assert.equal(inFree, p.tier === 'free', p.id + ' pack matches tier')
  const d = (inFree ? free : studio)[p.id]
  const table = p.kind === 'instrument' ? INST : FX
  assert.ok(Object.hasOwn(table, d.engine) || (p.kind === 'effect' && d.engine === 'resample'), p.id + ' engine ' + d.engine + ' exists')
  engines.add(d.engine)
  assert.ok(d.params.length >= 2 && d.params.length <= 6, p.id + ' 2-6 knobs')
  assert.equal(new Set(d.params.map((x) => x.id)).size, d.params.length, p.id + ' unique knob ids')
  for (const k of d.params) {
    assert.ok(Number.isFinite(k.min) && Number.isFinite(k.max) && Number.isFinite(k.default) && k.step > 0, p.id + '.' + k.id + ' numbers')
    assert.ok(k.min < k.max && k.default >= k.min && k.default <= k.max, p.id + '.' + k.id + ' default in range')
    assert.ok(typeof k.label === 'string' && k.label.length, p.id + '.' + k.id + ' label')
  }
}
assert.equal(Object.keys(free).length + Object.keys(studio).length, 100, 'no extra definitions')
assert.ok(engines.size >= 18, 'at least 8 instrument and 10 effect engines in use: ' + [...engines])
// no two plugins share the same engine + settings
const sig = new Set()
for (const [id, d] of Object.entries({ ...free, ...studio })) {
  const v = { ...d.fixed }; for (const k of d.params) v[k.id] = k.default
  const s = d.engine + JSON.stringify(Object.keys(v).sort().map((k) => [k, v[k]]))
  assert.ok(!sig.has(s), id + ' duplicates another plugin'); sig.add(s)
}
assert.ok(src.length < 120 * 1024, 'plugins.js under 120 KB')
console.log('PASS plugins catalog: 100 plugins (' + inst.length + ' instruments, ' + fx.length + ' effects), 10 free, ' + engines.size + ' engines, plugins.js ' + (src.length / 1024).toFixed(1) + ' KB')
