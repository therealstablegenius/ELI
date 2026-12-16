// Generates assets/plugins/{catalog,free,studio}.json from the definitions below.
// Run: node tools/make_plugins.mjs   (output is committed; edit here, then regenerate)
// Every plugin is an original design: one of the DSP engines in assets/plugins.js plus fixed settings
// and 2-6 exposed knobs. Param shorthand: [id, label, min, max, default, step, unit]
import { writeFileSync, mkdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const out = join(dirname(fileURLToPath(import.meta.url)), '..', 'assets', 'plugins')
const list = []
const FREE = new Set(['bedrock-808', 'acid-line', 'tine-ep', 'nylon-pluck', 'warm-pad', 'tight-kit',
  'small-room', 'quarter-echo', 'tube-warmth', 'glue-comp'])
function P(id, name, category, kind, engine, desc, tags, fixed, params) {
  list.push({ id, name, category, kind, engine, desc, tags, fixed, params: params.map(([pid, label, min, max, def, step, unit]) =>
    ({ id: pid, label, min, max, default: def, step: step ?? (max - min > 20 ? 1 : 0.01), ...(unit ? { unit } : {}) })) })
}
const I = (...a) => P(a[0], a[1], a[2], 'instrument', ...a.slice(3))
const E = (...a) => P(a[0], a[1], a[2], 'effect', ...a.slice(3))

// ---------------- Instruments (60) ----------------
// 808 and sub bass (6) - engine "boom": pitched sine/tri body with glide, click, drive
const C808 = '808 & sub'
I('bedrock-808', 'Bedrock 808', C808, 'boom', 'Long, round 808 with a gentle drop into pitch.', ['808', 'sub', 'long'],
  { wave: 'sine', glideTime: 0.05, hold: 0.05, len: 1.6 },
  [['decay', 'Decay', 0.2, 3, 1.4, 0.01, 's'], ['glide', 'Drop', 0, 12, 3, 0.1, 'st'], ['drive', 'Drive', 0, 1, 0.15], ['tone', 'Tone', 80, 4000, 1800, 1, 'Hz']])
I('knock-808', 'Knock 808', C808, 'boom', 'Short punchy 808 with a hard click on top.', ['808', 'punch'],
  { wave: 'sine', glideTime: 0.025, hold: 0.02, len: 0.7 },
  [['decay', 'Decay', 0.1, 1.5, 0.45, 0.01, 's'], ['click', 'Click', 0, 1, 0.7], ['drive', 'Drive', 0, 1, 0.45], ['glide', 'Drop', 0, 24, 9, 0.1, 'st']])
I('glide-808', 'Glide 808', C808, 'boom', 'Slides down an octave into the note for trap-style slides.', ['808', 'slide'],
  { wave: 'sine', hold: 0.04, len: 1.8 },
  [['glide', 'Slide', 0, 24, 12, 0.1, 'st'], ['glideTime', 'Slide time', 0.02, 0.8, 0.28, 0.01, 's'], ['decay', 'Decay', 0.2, 3, 1.6, 0.01, 's'], ['drive', 'Drive', 0, 1, 0.25]])
I('rumble-sub', 'Rumble Sub', C808, 'boom', 'Clean sustained sine sub, no click.', ['sub', 'clean'],
  { wave: 'sine', glideTime: 0.01, glide: 0, len: 2 },
  [['hold', 'Hold', 0, 2, 0.8, 0.01, 's'], ['decay', 'Release', 0.1, 2, 0.6, 0.01, 's'], ['tone', 'Tone', 60, 1000, 400, 1, 'Hz'], ['drive', 'Warmth', 0, 0.6, 0.05]])
I('grit-808', 'Grit 808', C808, 'boom', 'Heavily driven 808 that cuts through small speakers.', ['808', 'distorted'],
  { wave: 'triangle', glideTime: 0.04, hold: 0.03, len: 1.4 },
  [['drive', 'Drive', 0, 1, 0.8], ['tone', 'Tone', 200, 8000, 2600, 1, 'Hz'], ['decay', 'Decay', 0.2, 3, 1.1, 0.01, 's'], ['glide', 'Drop', 0, 12, 5, 0.1, 'st']])
I('pulse-sub', 'Pulse Sub', C808, 'boom', 'Square-core sub, filtered so it reads as a bass on laptops.', ['sub', 'square'],
  { wave: 'square', glideTime: 0.02, glide: 2, hold: 0.1, len: 1.2 },
  [['tone', 'Filter', 60, 1500, 320, 1, 'Hz'], ['decay', 'Decay', 0.1, 2.5, 0.9, 0.01, 's'], ['drive', 'Drive', 0, 1, 0.2]])

// Synth bass (6) - engine "analog"
const CB = 'Synth bass'
I('acid-line', 'Acid Line', CB, 'analog', 'Resonant saw bass with a squelchy filter envelope.', ['acid', 'resonant'],
  { waves: ['sawtooth'], unison: 1, attack: 0.003, sustain: 0.6, release: 0.08, len: 0.35 },
  [['cutoff', 'Cutoff', 60, 4000, 320, 1, 'Hz'], ['reso', 'Resonance', 0.5, 25, 14, 0.1], ['envAmt', 'Env amount', 0, 6, 3.6, 0.1, 'oct'], ['fdecay', 'Env decay', 0.03, 1, 0.18, 0.01, 's'], ['drive', 'Drive', 0, 1, 0.35]])
I('reese-drift', 'Reese Drift', CB, 'analog', 'Two detuned saws beating against each other, low-passed.', ['reese', 'dnb'],
  { waves: ['sawtooth', 'sawtooth'], unison: 2, attack: 0.01, decay: 0.3, sustain: 0.9, release: 0.2, len: 1.2, envAmt: 0.5, fdecay: 0.4, reso: 2 },
  [['detune', 'Detune', 0, 60, 22, 1, 'ct'], ['cutoff', 'Cutoff', 80, 6000, 900, 1, 'Hz'], ['spread', 'Width', 0, 1, 0.5], ['drive', 'Drive', 0, 1, 0.3]])
I('rubber-bass', 'Rubber Bass', CB, 'analog', 'Square bass with a round, bouncy filter pluck.', ['funk', 'square'],
  { waves: ['square'], unison: 1, sub: 0.5, attack: 0.002, decay: 0.25, sustain: 0.35, release: 0.08, len: 0.4, reso: 4 },
  [['cutoff', 'Cutoff', 60, 3000, 220, 1, 'Hz'], ['envAmt', 'Bounce', 0, 5, 2.6, 0.1, 'oct'], ['fdecay', 'Bounce time', 0.03, 0.8, 0.12, 0.01, 's'], ['sub', 'Sub', 0, 1, 0.5]])
I('fm-growl-bass', 'FM Growl Bass', CB, 'fm', 'Gritty FM bass whose bite fades into a round tail.', ['fm', 'growl'],
  { ratio: 1, ratio2: 2, attack: 0.003, sustain: 0.7, release: 0.1, len: 0.6, isus: 0.25 },
  [['index', 'Growl', 0, 12, 5, 0.1], ['idecay', 'Growl decay', 0.02, 1.5, 0.35, 0.01, 's'], ['index2', 'Edge', 0, 6, 1.2, 0.1], ['tone', 'Tone', 200, 8000, 3000, 1, 'Hz']])
I('wobble-lump', 'Wobble Lump', CB, 'analog', 'Low-passed saw stack with an LFO on the filter.', ['wobble', 'lfo'],
  { waves: ['sawtooth', 'square'], unison: 1, sub: 0.4, attack: 0.005, decay: 0.2, sustain: 1, release: 0.1, len: 1.5, reso: 6, envAmt: 0 },
  [['lfoRate', 'Wobble rate', 0.5, 12, 3, 0.1, 'Hz'], ['lfoDepth', 'Wobble depth', 0, 4, 2.4, 0.1, 'oct'], ['cutoff', 'Cutoff', 60, 2000, 180, 1, 'Hz'], ['drive', 'Drive', 0, 1, 0.4]])
I('pluck-bass', 'String Bass Pluck', CB, 'pluck', 'Plucked-string bass with a short woody body.', ['plucked', 'upright'],
  { pick: 0.25, len: 1.5 },
  [['decay', 'Sustain', 0.2, 4, 1.6, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.35], ['damp', 'Damping', 0, 1, 0.6], ['body', 'Body', 150, 4000, 900, 1, 'Hz']])

// Keys and EPs (6)
const CK = 'Keys & EP'
I('tine-ep', 'Tine EP', CK, 'fm', 'Bell-tined electric piano with a soft tremolo.', ['ep', 'rhodes-style'],
  { ratio: 1, ratio2: 14, index2: 0.35, isus: 0.08, attack: 0.002, decay: 1.5, sustain: 0.2, release: 0.35, len: 1.4, tremDepth: 0.15 },
  [['index', 'Bark', 0, 6, 1.8, 0.01], ['idecay', 'Bark decay', 0.05, 2, 0.6, 0.01, 's'], ['trem', 'Tremolo rate', 0, 9, 4.5, 0.1, 'Hz'], ['tone', 'Tone', 500, 12000, 6000, 1, 'Hz']])
I('velvet-ep', 'Velvet EP', CK, 'fm', 'Darker, rounder EP with a slow chorus shimmer.', ['ep', 'mellow'],
  { ratio: 1, ratio2: 7, index2: 0.15, isus: 0.15, attack: 0.004, decay: 2, sustain: 0.3, release: 0.5, len: 1.6, detune: 7 },
  [['index', 'Body', 0, 4, 0.9, 0.01], ['idecay', 'Decay', 0.05, 2, 0.8, 0.01, 's'], ['tone', 'Tone', 400, 8000, 2400, 1, 'Hz'], ['detune', 'Chorus', 0, 20, 7, 0.1, 'ct']])
I('reed-keys', 'Reed Keys', CK, 'fm', 'Reedy, slightly growly electric keys with odd harmonics.', ['reed', 'keys'],
  { ratio: 2, ratio2: 3, isus: 0.3, attack: 0.002, decay: 1.2, sustain: 0.4, release: 0.25, len: 1.1 },
  [['index', 'Reed', 0, 6, 2.2, 0.01], ['index2', 'Growl', 0, 4, 0.7, 0.01], ['drive', 'Drive', 0, 1, 0.3], ['tone', 'Tone', 500, 10000, 4200, 1, 'Hz']])
I('snap-keys', 'Snap Keys', CK, 'pluck', 'Bright, percussive keyboard with a snappy attack.', ['clavinet-style', 'funk'],
  { pick: 0.12, len: 0.6 },
  [['bright', 'Brightness', 0, 1, 0.9], ['decay', 'Sustain', 0.1, 2, 0.6, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.25], ['body', 'Body', 800, 12000, 5000, 1, 'Hz']])
I('glass-piano', 'Glass Piano', CK, 'bell', 'Additive piano-like tone with glassy upper partials.', ['piano', 'glassy'],
  { partials: [[1, 1, 1], [2, 0.5, 0.7], [3, 0.3, 0.5], [4, 0.18, 0.4], [5.02, 0.1, 0.3], [6.04, 0.06, 0.25]], strike: 0.15 },
  [['decay', 'Decay', 0.3, 5, 2.2, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.6], ['beat', 'Detune', 0, 3, 0.6, 0.01, 'Hz'], ['strike', 'Hammer', 0, 1, 0.15]])
I('felt-keys', 'Felt Keys', CK, 'analog', 'Soft, muted triangle keys for lo-fi chords.', ['lofi', 'soft'],
  { waves: ['triangle', 'sine'], unison: 1, attack: 0.008, decay: 1.2, sustain: 0.15, release: 0.4, len: 1.2, reso: 0.7, envAmt: 1.5, fdecay: 0.3 },
  [['cutoff', 'Felt', 200, 6000, 1400, 1, 'Hz'], ['decay', 'Decay', 0.2, 3, 1.2, 0.01, 's'], ['vib', 'Wobble', 0, 20, 4, 0.1, 'ct'], ['noise', 'Air', 0, 0.3, 0.03]])

// Organs (5) - engine "organ" (drawbar additive)
const CO = 'Organ'
I('drawbar-full', 'Drawbar Full', CO, 'organ', 'All the main drawbars out: a big bright organ.', ['organ', 'full'],
  { bars: [8, 8, 8, 8, 6, 6, 4, 4, 4], vibRate: 6.2, attack: 0.006, release: 0.08, len: 1.2 },
  [['bright', 'Upper bars', 0, 1, 0.8], ['vib', 'Vibrato', 0, 30, 8, 0.1, 'ct'], ['drive', 'Drive', 0, 1, 0.2], ['click', 'Key click', 0, 1, 0.4]])
I('gospel-perc', 'Gospel Perc', CO, 'organ', 'Percussive organ with a third-harmonic ping.', ['organ', 'percussion'],
  { bars: [8, 8, 8, 0, 0, 0, 0, 0, 0], percHarm: 3, vibRate: 6.5, attack: 0.004, release: 0.06, len: 1 },
  [['perc', 'Percussion', 0, 1, 0.8], ['vib', 'Vibrato', 0, 30, 10, 0.1, 'ct'], ['drive', 'Drive', 0, 1, 0.35], ['click', 'Key click', 0, 1, 0.5]])
I('jazz-soft', 'Jazz Soft Organ', CO, 'organ', 'Mellow first-three-drawbar tone for comping.', ['organ', 'mellow'],
  { bars: [8, 3, 8, 2, 0, 0, 0, 0, 0], vibRate: 5.5, attack: 0.01, release: 0.12, len: 1.2, percHarm: 2 },
  [['vib', 'Vibrato', 0, 30, 14, 0.1, 'ct'], ['perc', 'Percussion', 0, 1, 0.3], ['bright', 'Upper bars', 0, 1, 0.3], ['drive', 'Drive', 0, 1, 0.05]])
I('reed-organ', 'Reed Organ', CO, 'organ', 'Odd-harmonic, hollow pump-organ voice.', ['organ', 'hollow'],
  { bars: [0, 8, 6, 0, 6, 0, 4, 0, 0], vibRate: 4, attack: 0.04, release: 0.2, len: 1.4 },
  [['bright', 'Reedy', 0, 1, 0.7], ['vib', 'Waver', 0, 30, 5, 0.1, 'ct'], ['attack', 'Attack', 0.005, 0.4, 0.04, 0.001, 's'], ['drive', 'Drive', 0, 1, 0.1]])
I('cathedral-pipes', 'Cathedral Pipes', CO, 'organ', 'Slow-speaking full pipe registration with long release.', ['organ', 'pipes'],
  { bars: [8, 4, 8, 6, 4, 6, 2, 3, 5], vibRate: 0.3, vib: 2, release: 1.2, len: 2 },
  [['attack', 'Speak time', 0.02, 0.8, 0.18, 0.001, 's'], ['release', 'Release', 0.1, 3, 1.2, 0.01, 's'], ['bright', 'Mixture', 0, 1, 0.75]])

// Plucks (6)
const CP = 'Pluck'
I('nylon-pluck', 'Nylon Pluck', CP, 'pluck', 'Warm plucked nylon-string tone.', ['guitar-style', 'warm'],
  { pick: 0.18, body: 2600, len: 1.6 },
  [['bright', 'Brightness', 0, 1, 0.45], ['decay', 'Sustain', 0.2, 5, 2.2, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.45], ['pick', 'Pick position', 0.02, 0.5, 0.18]])
I('steel-pluck', 'Steel Pluck', CP, 'pluck', 'Bright, ringing steel-string pluck.', ['guitar-style', 'bright'],
  { pick: 0.1, len: 2 },
  [['bright', 'Brightness', 0, 1, 0.92], ['decay', 'Sustain', 0.2, 6, 3.2, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.15], ['body', 'Body', 1000, 14000, 9000, 1, 'Hz']])
I('harp-pluck', 'Harp Pluck', CP, 'pluck', 'Soft, long harp-like string.', ['harp', 'soft'],
  { pick: 0.4, body: 3500, len: 2.5 },
  [['decay', 'Sustain', 0.5, 8, 4, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.3], ['damp', 'Damping', 0, 1, 0.55]])
I('silk-string', 'Silk String', CP, 'pluck', 'Detuned twin strings with a shimmering chorus.', ['pluck', 'chorus'],
  { pick: 0.22, body: 6000, len: 2 },
  [['detune', 'Twin detune', 0, 25, 9, 0.1, 'ct'], ['decay', 'Sustain', 0.2, 6, 2.6, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.65]])
I('muted-pluck', 'Muted Pluck', CP, 'pluck', 'Palm-muted, very short string thump.', ['muted', 'short'],
  { pick: 0.3, len: 0.35 },
  [['decay', 'Sustain', 0.05, 1, 0.25, 0.01, 's'], ['damp', 'Mute', 0, 1, 0.9], ['body', 'Body', 200, 5000, 1500, 1, 'Hz']])
I('synth-pluck', 'Synth Pluck', CP, 'analog', 'Classic short saw pluck with a fast filter snap.', ['pluck', 'edm'],
  { waves: ['sawtooth', 'sawtooth'], unison: 2, detune: 9, spread: 0.6, attack: 0.001, decay: 0.3, sustain: 0, release: 0.15, len: 0.3, reso: 3, fdecay: 0.1 },
  [['cutoff', 'Cutoff', 100, 4000, 400, 1, 'Hz'], ['envAmt', 'Snap', 0, 6, 4, 0.1, 'oct'], ['decay', 'Length', 0.05, 1.5, 0.3, 0.01, 's'], ['spread', 'Width', 0, 1, 0.6]])

// Leads (6)
const CL = 'Lead'
I('saw-lead', 'Saw Lead', CL, 'analog', 'Fat unison saw lead with vibrato.', ['lead', 'saw'],
  { waves: ['sawtooth'], unison: 3, attack: 0.01, decay: 0.3, sustain: 0.85, release: 0.15, len: 0.9, reso: 1.5, envAmt: 1, fdecay: 0.3, vibRate: 5.5 },
  [['detune', 'Detune', 0, 40, 14, 1, 'ct'], ['cutoff', 'Cutoff', 300, 12000, 4000, 1, 'Hz'], ['vib', 'Vibrato', 0, 40, 10, 0.1, 'ct'], ['spread', 'Width', 0, 1, 0.5]])
I('square-lead', 'Square Lead', CL, 'analog', 'Hollow square lead, a little nasal.', ['lead', 'square'],
  { waves: ['square'], unison: 1, attack: 0.005, decay: 0.2, sustain: 0.9, release: 0.1, len: 0.8, envAmt: 0.6, fdecay: 0.2, vibRate: 5 },
  [['cutoff', 'Cutoff', 300, 10000, 2800, 1, 'Hz'], ['reso', 'Resonance', 0.5, 12, 3, 0.1], ['vib', 'Vibrato', 0, 40, 6, 0.1, 'ct'], ['drive', 'Drive', 0, 1, 0.15]])
I('bright-hook', 'Bright Hook', CL, 'wave', 'Cutting wavetable lead that morphs from pulse to buzz.', ['lead', 'wavetable'],
  { tableA: 'pulse25', tableB: 'buzz', attack: 0.005, sustain: 0.9, release: 0.12, len: 0.8, reso: 1 },
  [['morph', 'Morph', 0, 1, 0.4], ['mrate', 'Morph LFO', 0, 8, 0.8, 0.01, 'Hz'], ['cutoff', 'Cutoff', 500, 16000, 7000, 1, 'Hz'], ['vib', 'Vibrato', 0, 40, 8, 0.1, 'ct']])
I('whistle-lead', 'Whistle Lead', CL, 'wave', 'Pure, breathy whistle tone with delayed vibrato.', ['lead', 'whistle'],
  { tableA: 'sine', tableB: 'tri', morph: 0.2, attack: 0.04, sustain: 0.9, release: 0.2, len: 1, cutoff: 8000 },
  [['vib', 'Vibrato', 0, 50, 18, 0.1, 'ct'], ['air', 'Breath', 0, 0.4, 0.12], ['attack', 'Attack', 0.005, 0.5, 0.04, 0.001, 's']])
I('fm-lead', 'FM Lead', CL, 'fm', 'Metallic FM lead with a bright, sustaining edge.', ['lead', 'fm'],
  { ratio: 2, ratio2: 1, attack: 0.008, decay: 0.4, sustain: 0.8, release: 0.15, len: 0.9, isus: 0.6 },
  [['index', 'Edge', 0, 8, 3, 0.1], ['index2', 'Buzz', 0, 4, 0.5, 0.1], ['vib', 'Vibrato', 0, 40, 9, 0.1, 'ct'], ['tone', 'Tone', 500, 14000, 7000, 1, 'Hz']])
I('chip-lead', 'Chip Lead', CL, 'wave', 'Thin 12.5% pulse lead for 8-bit melodies.', ['chiptune', 'pulse'],
  { tableA: 'pulse12', tableB: 'square', attack: 0.001, sustain: 1, release: 0.03, len: 0.5, cutoff: 16000, vibRate: 7 },
  [['morph', 'Width', 0, 1, 0, 0.01], ['vib', 'Vibrato', 0, 60, 0, 0.1, 'ct'], ['release', 'Release', 0.01, 0.5, 0.03, 0.001, 's']])

// Pads (5)
const CPD = 'Pad'
I('warm-pad', 'Warm Pad', CPD, 'analog', 'Slow-blooming detuned saw pad, softly filtered.', ['pad', 'warm'],
  { waves: ['sawtooth', 'triangle'], unison: 3, decay: 1, sustain: 0.9, len: 2.6, reso: 0.8, envAmt: 1, fdecay: 1.5, vibRate: 0.4, vib: 6, spread: 0.8 },
  [['attack', 'Attack', 0.01, 2, 0.6, 0.01, 's'], ['release', 'Release', 0.1, 3, 1.2, 0.01, 's'], ['cutoff', 'Cutoff', 200, 8000, 1500, 1, 'Hz'], ['detune', 'Detune', 0, 40, 12, 1, 'ct']])
I('air-pad', 'Air Pad', CPD, 'wave', 'Breathy glass wavetable pad with a slow morph.', ['pad', 'airy'],
  { tableA: 'glass', tableB: 'formantE', attack: 0.8, sustain: 0.9, release: 1.5, len: 3, unison: 2, detune: 8, reso: 0.8 },
  [['air', 'Air', 0, 0.5, 0.2], ['mrate', 'Drift', 0, 2, 0.25, 0.01, 'Hz'], ['cutoff', 'Cutoff', 500, 14000, 6000, 1, 'Hz'], ['attack', 'Attack', 0.05, 2.5, 0.8, 0.01, 's']])
I('vowel-pad', 'Vowel Pad', CPD, 'wave', 'Choir-like pad that moves between "ah" and "oh" vowels.', ['pad', 'vocal'],
  { tableA: 'formantA', tableB: 'formantO', attack: 0.5, sustain: 0.9, release: 1.2, len: 2.8, unison: 3, detune: 10, vibRate: 5, vib: 5, cutoff: 9000 },
  [['morph', 'Vowel', 0, 1, 0.3], ['mrate', 'Vowel LFO', 0, 3, 0.3, 0.01, 'Hz'], ['attack', 'Attack', 0.05, 2, 0.5, 0.01, 's']])
I('dark-drone', 'Dark Drone', CPD, 'analog', 'Low, brooding pad with slow filter breathing.', ['pad', 'dark', 'cinematic'],
  { waves: ['sawtooth', 'square'], unison: 2, sub: 0.6, attack: 1, decay: 1, sustain: 1, release: 2, len: 3.2, reso: 3, envAmt: 0, detune: 16, spread: 0.7 },
  [['cutoff', 'Cutoff', 60, 2000, 380, 1, 'Hz'], ['lfoRate', 'Breathing', 0.05, 2, 0.2, 0.01, 'Hz'], ['lfoDepth', 'Breath depth', 0, 3, 1.2, 0.1, 'oct'], ['noise', 'Hiss', 0, 0.3, 0.04]])
I('shimmer-pad', 'Shimmer Pad', CPD, 'bell', 'Additive pad of octave partials with a slow beating shimmer.', ['pad', 'bright'],
  { partials: [[1, 1, 1], [2, 0.6, 1], [4, 0.35, 1], [3, 0.25, 1], [8, 0.12, 0.8]], attack: 0.9, sustain: true },
  [['decay', 'Length', 1, 6, 3, 0.01, 's'], ['beat', 'Shimmer', 0, 6, 1.8, 0.01, 'Hz'], ['bright', 'Brightness', 0, 1, 0.6], ['attack', 'Attack', 0.05, 2, 0.9, 0.01, 's']])

// Strings and brass (5)
const CS = 'Strings & brass'
I('synth-strings', 'Synth Strings', CS, 'analog', 'Lush ensemble of detuned saws with slow bow attack.', ['strings', 'ensemble'],
  { waves: ['sawtooth'], unison: 5, decay: 1, sustain: 1, len: 2.4, reso: 0.6, envAmt: 0, vibRate: 5.2, spread: 1 },
  [['attack', 'Bow attack', 0.01, 1.5, 0.35, 0.01, 's'], ['release', 'Release', 0.1, 3, 0.8, 0.01, 's'], ['cutoff', 'Tone', 400, 12000, 3800, 1, 'Hz'], ['detune', 'Ensemble', 0, 40, 15, 1, 'ct'], ['vib', 'Vibrato', 0, 30, 6, 0.1, 'ct']])
I('pizz-strings', 'Pizz Strings', CS, 'pluck', 'Pizzicato-style short bowed-string pluck.', ['strings', 'pizzicato'],
  { pick: 0.33, body: 2200, len: 0.5, detune: 6 },
  [['decay', 'Sustain', 0.05, 1.5, 0.45, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.5], ['damp', 'Damping', 0, 1, 0.7]])
I('brass-stab', 'Brass Stab', CS, 'analog', 'Punchy synth brass stab with a filter swell.', ['brass', 'stab'],
  { waves: ['sawtooth', 'sawtooth'], unison: 2, detune: 8, attack: 0.02, decay: 0.3, sustain: 0.6, release: 0.15, len: 0.45, reso: 1.2, fdecay: 0.25 },
  [['cutoff', 'Cutoff', 200, 6000, 700, 1, 'Hz'], ['envAmt', 'Swell', 0, 5, 2.8, 0.1, 'oct'], ['attack', 'Attack', 0.001, 0.3, 0.02, 0.001, 's'], ['drive', 'Drive', 0, 1, 0.2]])
I('soft-horn', 'Soft Horn', CS, 'fm', 'Mellow FM horn with breath-like brightening.', ['brass', 'horn'],
  { ratio: 1, ratio2: 1, index2: 0, attack: 0.07, decay: 0.5, sustain: 0.85, release: 0.25, len: 1.2, isus: 0.6, vibRate: 5 },
  [['index', 'Brass', 0, 5, 2.2, 0.01], ['idecay', 'Bloom', 0.05, 1.5, 0.4, 0.01, 's'], ['attack', 'Attack', 0.01, 0.4, 0.07, 0.001, 's'], ['vib', 'Vibrato', 0, 30, 5, 0.1, 'ct']])
I('bowed-low', 'Bowed Low', CS, 'wave', 'Dark bowed cello-like tone with rosin noise.', ['strings', 'low'],
  { tableA: 'saw', tableB: 'hollow', morph: 0.4, attack: 0.25, sustain: 0.9, release: 0.6, len: 2, vibRate: 5.5, reso: 1.5 },
  [['cutoff', 'Tone', 200, 6000, 1600, 1, 'Hz'], ['air', 'Rosin', 0, 0.4, 0.08], ['vib', 'Vibrato', 0, 30, 9, 0.1, 'ct'], ['attack', 'Bow attack', 0.02, 1, 0.25, 0.01, 's']])

// Bells and mallets (6) - engine "bell" (inharmonic additive)
const CM = 'Bells & mallets'
I('tubular-bell', 'Tubular Bell', CM, 'bell', 'Long, inharmonic tubular chime.', ['bell', 'chime'],
  { partials: [[1, 0.6, 1], [2.76, 1, 0.8], [5.4, 0.7, 0.5], [8.93, 0.45, 0.35], [13.34, 0.25, 0.25], [18.64, 0.12, 0.2]], strike: 0.2 },
  [['decay', 'Decay', 0.5, 8, 4.5, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.6], ['beat', 'Beating', 0, 3, 0.7, 0.01, 'Hz']])
I('music-box', 'Music Box', CM, 'fm', 'Tiny metal comb, bright and twinkly.', ['bell', 'cute'],
  { ratio: 5, ratio2: 9, index2: 0.4, isus: 0, attack: 0.001, decay: 1.5, sustain: 0, release: 0.4, len: 1.5, octave: 1 },
  [['index', 'Ping', 0, 5, 1.6, 0.01], ['idecay', 'Ping decay', 0.02, 1, 0.15, 0.01, 's'], ['decay', 'Decay', 0.2, 4, 1.5, 0.01, 's']])
I('marimba-wood', 'Marimba Wood', CM, 'bell', 'Woody bar with a strong fourth-harmonic overtone.', ['mallet', 'wood'],
  { partials: [[1, 1, 1], [3.93, 0.5, 0.35], [9.2, 0.15, 0.15]], strike: 0.35 },
  [['decay', 'Decay', 0.1, 2, 0.6, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.5], ['strike', 'Mallet', 0, 1, 0.35]])
I('vibes-tremolo', 'Vibes Tremolo', CM, 'bell', 'Metal bars with a spinning tremolo.', ['mallet', 'vibraphone-style'],
  { partials: [[1, 1, 1], [4, 0.35, 0.5], [10, 0.08, 0.25]], strike: 0.1 },
  [['decay', 'Decay', 0.3, 5, 2.4, 0.01, 's'], ['trem', 'Motor', 0, 10, 5, 0.1, 'Hz'], ['tremDepth', 'Depth', 0, 1, 0.45]])
I('kalimba-tine', 'Kalimba Tine', CM, 'bell', 'Thumb-piano tine with a buzzy pluck.', ['mallet', 'thumb piano'],
  { partials: [[1, 1, 1], [5.95, 0.3, 0.3], [14.3, 0.12, 0.12]], strike: 0.5 },
  [['decay', 'Decay', 0.2, 3, 1.1, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.55], ['strike', 'Thumb', 0, 1, 0.5], ['beat', 'Buzz', 0, 8, 2.5, 0.01, 'Hz']])
I('glock-sparkle', 'Glock Sparkle', CM, 'bell', 'High, glittery glockenspiel-like bar.', ['mallet', 'bright'],
  { partials: [[1, 1, 1], [2.71, 0.4, 0.6], [5.15, 0.25, 0.4]], strike: 0.25, octave: 2 },
  [['decay', 'Decay', 0.2, 4, 1.8, 0.01, 's'], ['bright', 'Brightness', 0, 1, 0.7], ['strike', 'Mallet', 0, 1, 0.25]])

// FX hits and risers (5) - engine "sweep"
const CF = 'FX & risers'
I('noise-riser', 'Noise Riser', CF, 'sweep', 'White-noise build with a rising band and pitch.', ['riser', 'build'],
  { mode: 'rise' },
  [['length', 'Length', 0.5, 6, 2.5, 0.01, 's'], ['range', 'Range', 1, 6, 4, 0.1, 'oct'], ['noise', 'Noise', 0, 1, 0.75], ['reso', 'Resonance', 0.5, 15, 5, 0.1]])
I('downlifter', 'Downlifter', CF, 'sweep', 'Falling noise and tone that empties the mix.', ['fall', 'transition'],
  { mode: 'fall' },
  [['length', 'Length', 0.3, 5, 1.8, 0.01, 's'], ['range', 'Range', 1, 6, 3.5, 0.1, 'oct'], ['noise', 'Noise', 0, 1, 0.6]])
I('impact-boom', 'Impact Boom', CF, 'sweep', 'Cinematic hit: sub drop, crack and a long tail.', ['impact', 'hit'],
  { mode: 'impact' },
  [['length', 'Tail', 0.5, 5, 2.5, 0.01, 's'], ['range', 'Drop', 0.5, 4, 2, 0.1, 'oct'], ['noise', 'Crack', 0, 1, 0.6]])
I('laser-zap', 'Laser Zap', CF, 'sweep', 'Quick pitch-dive zap for ear candy.', ['zap', 'retro'],
  { mode: 'zap' },
  [['length', 'Length', 0.05, 1, 0.22, 0.01, 's'], ['range', 'Dive', 1, 6, 4, 0.1, 'oct'], ['reso', 'Buzz', 0.5, 15, 2, 0.1]])
I('reverse-swell', 'Reverse Swell', CF, 'sweep', 'Chord swell that grows and cuts off like a reversed hit.', ['swell', 'reverse'],
  { mode: 'swell' },
  [['length', 'Length', 0.3, 4, 1.5, 0.01, 's'], ['range', 'Filter open', 0, 6, 4, 0.1, 'oct'], ['noise', 'Air', 0, 1, 0.2]])

// Drum kits (4) - engine "drums"; Load to pads gives 16 distinct hits
const CD = 'Drum kit'
const kitParams = (tune, decay, snap, drive, tone) => [['tune', 'Tune', -12, 12, tune, 0.1, 'st'], ['decay', 'Decay', 0.3, 2.5, decay, 0.01, 'x'],
  ['snap', 'Snap', 0, 2, snap, 0.01, 'x'], ['drive', 'Drive', 0, 1, drive], ['tone', 'Tone', 1000, 20000, tone, 1, 'Hz']]
I('tight-kit', 'Tight Kit', CD, 'drums', 'Crisp, short modern kit: dry kick, cracking snare, ticking hats.', ['drums', 'kit', 'crisp'],
  { style: 'tight' }, kitParams(0, 0.8, 1.1, 0.1, 18000))
I('boom-kit', 'Boom Kit', CD, 'drums', 'Long-decay electronic kit with a deep pitched kick.', ['drums', 'kit', '808-style'],
  { style: 'boom' }, kitParams(0, 1.4, 0.8, 0.15, 14000))
I('dusty-kit', 'Dusty Kit', CD, 'drums', 'Muffled, saturated kit for boom-bap and lo-fi.', ['drums', 'kit', 'lofi'],
  { style: 'dusty' }, kitParams(-2, 1, 0.9, 0.5, 6000))
I('metal-kit', 'Metal Works Kit', CD, 'drums', 'Industrial kit with clanging metallic tones.', ['drums', 'kit', 'industrial'],
  { style: 'metal' }, kitParams(1, 1.1, 1.3, 0.6, 16000))

// ---------------- Effects (40) ----------------
const mix = (d) => ['mix', 'Mix', 0, 1, d]
// Reverbs (6)
const CR = 'Reverb'
E('small-room', 'Small Room', CR, 'reverb', 'Short, natural room ambience.', ['room', 'short'], { pre: 3 },
  [['size', 'Size', 0.2, 1.5, 0.6, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.5], mix(0.25)])
E('bright-plate', 'Bright Plate', CR, 'reverb', 'Dense, bright plate-style reverb for vocals and snares.', ['plate', 'bright'], { pre: 10, density: 1 },
  [['size', 'Decay', 0.5, 4, 1.8, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.15], ['pre', 'Pre-delay', 0, 120, 10, 1, 'ms'], mix(0.3)])
E('long-hall', 'Long Hall', CR, 'reverb', 'Big, slow hall with a soft rolled-off tail.', ['hall', 'long'], { pre: 25 },
  [['size', 'Decay', 1, 8, 4, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.6], ['pre', 'Pre-delay', 0, 150, 25, 1, 'ms'], mix(0.35)])
E('dark-chamber', 'Dark Chamber', CR, 'reverb', 'Woolly, heavily damped chamber.', ['chamber', 'dark'], { pre: 8 },
  [['size', 'Decay', 0.5, 4, 1.6, 0.01, 's'], ['damp', 'Darkness', 0, 1, 0.85], mix(0.3)])
E('gated-verb', 'Gated Verb', CR, 'reverb', 'Flat, abruptly cut reverb for big 80s-style drums.', ['gated', 'drums'], { gate: true, pre: 2 },
  [['size', 'Gate time', 0.1, 1, 0.35, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.3], mix(0.45)])
E('reverse-bloom', 'Reverse Bloom', CR, 'reverb', 'Reversed reverb that swells up into every hit.', ['reverse', 'swell'], { reverse: true, pre: 0 },
  [['size', 'Bloom', 0.2, 2.5, 0.9, 0.01, 's'], ['damp', 'Damping', 0, 1, 0.4], mix(0.4)])
// Delays (5)
const CDL = 'Delay'
E('quarter-echo', 'Quarter Echo', CDL, 'delay', 'Tempo-synced quarter-note echo.', ['echo', 'sync'], { beats: 1 },
  [['fb', 'Feedback', 0, 0.9, 0.35], ['tone', 'Tone', 500, 16000, 6000, 1, 'Hz'], mix(0.3)])
E('ping-pong', 'Ping Pong', CDL, 'delay', 'Stereo echo bouncing left and right on 8th notes.', ['stereo', 'sync'], { beats: 0.5, ping: true },
  [['beats', 'Time', 0.125, 1, 0.5, 0.125, 'beat'], ['fb', 'Feedback', 0, 0.9, 0.45], ['tone', 'Tone', 500, 16000, 8000, 1, 'Hz'], mix(0.3)])
E('tape-echo', 'Tape Echo', CDL, 'delay', 'Warm, wobbling echo that darkens with every repeat.', ['tape', 'warm'], { beats: 0.75, drive: 0.4 },
  [['fb', 'Feedback', 0, 0.95, 0.55], ['tone', 'Tone', 400, 8000, 2200, 1, 'Hz'], ['wow', 'Wow', 0, 1, 0.4], mix(0.3)])
E('slapback', 'Slapback', CDL, 'delay', 'Single short slap for rockabilly-style thickening.', ['slap', 'short'], { fb: 0.05 },
  [['ms', 'Time', 40, 200, 95, 1, 'ms'], ['tone', 'Tone', 1000, 16000, 7000, 1, 'Hz'], mix(0.35)])
E('dotted-dub', 'Dotted Dub', CDL, 'delay', 'Dotted-8th echo with a dark, swampy feedback filter.', ['dub', 'sync'], { beats: 0.75, hp: 250 },
  [['fb', 'Feedback', 0, 0.95, 0.7], ['tone', 'Tone', 300, 6000, 1200, 1, 'Hz'], mix(0.35)])
// Modulation (5)
const CMD = 'Modulation'
E('wide-chorus', 'Wide Chorus', CMD, 'mod', 'Classic stereo chorus for thickening.', ['chorus'], { base: 14, voices: 2 },
  [['rate', 'Rate', 0.05, 5, 0.7, 0.01, 'Hz'], ['depth', 'Depth', 0, 8, 3, 0.01, 'ms'], mix(0.5)])
E('jet-flanger', 'Jet Flanger', CMD, 'mod', 'Swooshing resonant flanger.', ['flanger'], { base: 1.5, voices: 1 },
  [['rate', 'Rate', 0.02, 3, 0.25, 0.01, 'Hz'], ['depth', 'Depth', 0, 3, 1.3, 0.01, 'ms'], ['fb', 'Feedback', -0.9, 0.9, 0.65, 0.01], mix(0.5)])
E('phaser-swirl', 'Phaser Swirl', CMD, 'phaser', 'Six-stage swirling phaser.', ['phaser'], { stages: 6 },
  [['rate', 'Rate', 0.02, 5, 0.4, 0.01, 'Hz'], ['depth', 'Depth', 0, 4, 2.5, 0.01, 'oct'], ['freq', 'Center', 200, 4000, 800, 1, 'Hz'], ['fb', 'Feedback', 0, 0.85, 0.5], mix(0.5)])
E('vibrato-wobble', 'Vibrato Wobble', CMD, 'mod', 'Pure pitch wobble, fully wet.', ['vibrato', 'wobble'], { base: 6, voices: 1, mix: 1 },
  [['rate', 'Rate', 0.1, 10, 4.5, 0.01, 'Hz'], ['depth', 'Depth', 0, 5, 1.6, 0.01, 'ms']])
E('tri-ensemble', 'Tri Ensemble', CMD, 'mod', 'Three-voice ensemble with layered slow and fast motion.', ['ensemble', 'lush'], { base: 10, voices: 3, spread: 1 },
  [['rate', 'Rate', 0.1, 4, 0.9, 0.01, 'Hz'], ['depth', 'Depth', 0, 6, 2.2, 0.01, 'ms'], mix(0.55)])
// Filters (5)
const CFL = 'Filter'
E('warm-lowpass', 'Warm Low Pass', CFL, 'filter', 'Gentle resonant low pass to tuck sounds back.', ['lowpass'], { type: 'lowpass' },
  [['freq', 'Cutoff', 100, 18000, 2500, 1, 'Hz'], ['q', 'Resonance', 0.3, 15, 1, 0.1]])
E('thin-highpass', 'Thin High Pass', CFL, 'filter', 'Removes lows to thin out a sound.', ['highpass'], { type: 'highpass' },
  [['freq', 'Cutoff', 20, 4000, 400, 1, 'Hz'], ['q', 'Resonance', 0.3, 10, 0.9, 0.1]])
E('phone-band', 'Phone Band', CFL, 'filter', 'Narrow band-pass like a small speaker or phone.', ['telephone', 'bandpass'], { type: 'bandpass', drive: 0.3, out: 8 },
  [['freq', 'Center', 300, 4000, 1400, 1, 'Hz'], ['q', 'Narrowness', 0.3, 6, 1.2, 0.1]])
E('auto-wah', 'Auto Wah', CFL, 'filter', 'LFO-swept resonant band filter.', ['wah', 'lfo'], { type: 'bandpass', lfo: 'sine', out: 10 },
  [['freq', 'Center', 200, 3000, 700, 1, 'Hz'], ['rate', 'Rate', 0.1, 8, 2, 0.01, 'Hz'], ['lfoDepth', 'Sweep', 0, 3, 1.6, 0.01, 'oct'], ['q', 'Resonance', 0.5, 15, 3, 0.1]])
E('filter-gate', 'Filter Gate', CFL, 'filter', 'Tempo-synced chopping low pass for rhythmic movement.', ['gate', 'sync'], { type: 'lowpass', lfo: 'square', sync: true },
  [['beats', 'Rate', 0.125, 1, 0.25, 0.125, 'beat'], ['freq', 'Floor', 100, 4000, 400, 1, 'Hz'], ['lfoDepth', 'Depth', 0, 6, 4, 0.01, 'oct'], ['q', 'Resonance', 0.5, 10, 2, 0.1]])
// Saturation and lo-fi (6)
const CSA = 'Saturation & lo-fi'
E('tube-warmth', 'Tube Warmth', CSA, 'drive', 'Asymmetric soft saturation that adds even harmonics.', ['saturation', 'warm'], { curve: 'tube' },
  [['amount', 'Drive', 0, 1, 0.35], ['tone', 'Tone', 1000, 20000, 12000, 1, 'Hz'], mix(1)])
E('hard-clip', 'Hard Clip', CSA, 'drive', 'Aggressive hard clipper for loud, square edges.', ['clip', 'loud'], { curve: 'hard' },
  [['amount', 'Drive', 0, 1, 0.5], ['tone', 'Tone', 1000, 20000, 14000, 1, 'Hz'], mix(1)])
E('wavefolder', 'Wavefolder', CSA, 'drive', 'Folds peaks back on themselves for metallic overtones.', ['fold', 'metallic'], { curve: 'fold' },
  [['amount', 'Folds', 0, 1, 0.4], ['tone', 'Tone', 1000, 20000, 9000, 1, 'Hz'], mix(0.8)])
E('bitcrusher', 'Bitcrusher', CSA, 'drive', 'Reduces bit depth for crunchy digital grit.', ['bitcrush', 'digital'], { curve: 'crush' },
  [['bits', 'Bits', 2, 12, 6, 1, 'bit'], ['tone', 'Tone', 1000, 20000, 9000, 1, 'Hz'], mix(1)])
E('cassette-lofi', 'Cassette Lo-fi', CSA, 'lofi', 'Worn tape: wow, flutter, hiss and rolled-off highs.', ['tape', 'lofi'], { crackle: 0 },
  [['wow', 'Wow', 0, 1, 0.5], ['hiss', 'Hiss', 0, 1, 0.3], ['tone', 'Tone', 1500, 12000, 5000, 1, 'Hz'], ['drive', 'Saturation', 0, 1, 0.3]])
E('vinyl-crackle', 'Vinyl Crackle', CSA, 'lofi', 'Record crackle, dust and narrowed bandwidth.', ['vinyl', 'lofi'], { wow: 0.1, hiss: 0.05 },
  [['crackle', 'Crackle', 0, 1, 0.5], ['tone', 'Tone', 1500, 14000, 7000, 1, 'Hz'], ['hp', 'Low cut', 20, 300, 60, 1, 'Hz']])
// Dynamics (4)
const CDY = 'Dynamics'
E('glue-comp', 'Glue Compressor', CDY, 'dyn', 'Gentle bus compressor that holds a mix together.', ['compressor', 'bus'], { mode: 'comp', knee: 6 },
  [['thresh', 'Threshold', -40, 0, -18, 0.1, 'dB'], ['ratio', 'Ratio', 1, 10, 3, 0.1], ['attack', 'Attack', 0.001, 0.1, 0.02, 0.001, 's'], ['makeup', 'Makeup', 0, 18, 3, 0.1, 'dB']])
E('brickwall', 'Brickwall Limiter', CDY, 'dyn', 'Fast, hard limiter to raise loudness safely.', ['limiter', 'loud'], { mode: 'limit', ratio: 20, knee: 0, attack: 0.001, release: 0.08 },
  [['thresh', 'Threshold', -24, 0, -8, 0.1, 'dB'], ['makeup', 'Gain', 0, 18, 6, 0.1, 'dB'], ['release', 'Release', 0.01, 0.5, 0.08, 0.001, 's']])
E('punch-shaper', 'Punch Shaper', CDY, 'dyn', 'Slow-attack compression that exaggerates transients.', ['transient', 'punch'], { mode: 'punch', ratio: 6, knee: 3, release: 0.12 },
  [['attack', 'Punch', 0.005, 0.08, 0.03, 0.001, 's'], ['thresh', 'Threshold', -40, 0, -24, 0.1, 'dB'], ['makeup', 'Makeup', 0, 18, 3, 0.1, 'dB'], mix(1)])
E('sidechain-pump', 'Sidechain Pump', CDY, 'pump', 'Tempo-synced ducking that breathes on every beat.', ['pump', 'sync'], { beats: 1 },
  [['depth', 'Depth', 0, 1, 0.7], ['curve', 'Release', 0.1, 0.9, 0.45], ['beats', 'Rate', 0.25, 2, 1, 0.25, 'beat']])
// EQ (3)
const CE = 'EQ'
E('smile-eq', 'Smile EQ', CE, 'eq', 'Bass and treble lift with a slightly scooped middle.', ['eq', 'loudness'], { lowF: 100, midF: 900, highF: 9000 },
  [['low', 'Low', -12, 12, 4, 0.1, 'dB'], ['mid', 'Mid', -12, 12, -2.5, 0.1, 'dB'], ['high', 'High', -12, 12, 4, 0.1, 'dB']])
E('vocal-presence', 'Vocal Presence', CE, 'eq', 'Low cut, boxiness cut and a presence lift for voices.', ['eq', 'vocal'], { lowF: 180, midF: 3200, highF: 12000, midQ: 0.9 },
  [['hp', 'Low cut', 20, 300, 90, 1, 'Hz'], ['mid', 'Presence', -6, 12, 4, 0.1, 'dB'], ['high', 'Air', -6, 12, 2, 0.1, 'dB'], ['low', 'Body', -12, 6, -2, 0.1, 'dB']])
E('low-end-focus', 'Low End Focus', CE, 'eq', 'Tightens bass: rumble cut, punch boost, mud cut.', ['eq', 'bass'], { lowF: 60, midF: 300, highF: 6000, midQ: 1.2, high: 0 },
  [['hp', 'Rumble cut', 20, 80, 30, 1, 'Hz'], ['low', 'Punch', -6, 12, 3, 0.1, 'dB'], ['mid', 'Mud', -12, 6, -4, 0.1, 'dB']])
// Tremolo and pan (2)
const CT = 'Tremolo & pan'
E('tremolo', 'Tremolo', CT, 'trem', 'Volume pulsing, smooth or choppy.', ['tremolo'], { shape: 'sine' },
  [['rate', 'Rate', 0.5, 16, 5, 0.1, 'Hz'], ['depth', 'Depth', 0, 1, 0.6], ['shape', 'Choppy', 0, 1, 0]])
E('auto-pan', 'Auto Pan', CT, 'trem', 'Tempo-synced left-right panning.', ['pan', 'sync'], { pan: true, sync: true },
  [['beats', 'Rate', 0.25, 4, 1, 0.25, 'beat'], ['depth', 'Width', 0, 1, 0.8]])
// Stereo (1)
E('stereo-widener', 'Stereo Widener', 'Stereo', 'width', 'Widens stereo sources and adds width to mono with a short decorrelated side.', ['width', 'stereo'], {},
  [['width', 'Width', 0, 2, 1.4, 0.01], ['haas', 'Mono spread', 0, 1, 0.4], ['lowMono', 'Mono below', 20, 400, 120, 1, 'Hz']])
// Pitch tricks (2) and tape stop (1) - pad only (offline resampling)
const CPI = 'Pitch & tape'
E('octave-down', 'Octave Down', CPI, 'resample', 'Resamples the pad down in pitch, slower and heavier.', ['pitch', 'pad only'], { mode: 'pitch' },
  [['semis', 'Shift', -24, 0, -12, 1, 'st'], ['tone', 'Tone', 1000, 20000, 16000, 1, 'Hz']])
E('chipmunk-up', 'Chipmunk Up', CPI, 'resample', 'Resamples the pad up in pitch and speed.', ['pitch', 'pad only'], { mode: 'pitch' },
  [['semis', 'Shift', 0, 24, 12, 1, 'st'], ['tone', 'Tone', 1000, 20000, 18000, 1, 'Hz']])
E('tape-stop', 'Tape Stop', CPI, 'resample', 'Slows the end of the pad to a halt like a stopping deck.', ['tape stop', 'pad only'], { mode: 'stop' },
  [['time', 'Stop time', 0.1, 3, 0.8, 0.01, 's'], ['curve', 'Curve', 0.3, 3, 1.5, 0.01]])

// ---------------- write ----------------
const ids = new Set(), names = new Set()
for (const p of list) {
  if (ids.has(p.id) || names.has(p.name)) throw Error('duplicate ' + p.id)
  ids.add(p.id); names.add(p.name); p.tier = FREE.has(p.id) ? 'free' : 'studio'
}
if (list.length !== 100) throw Error('expected 100 plugins, got ' + list.length)
mkdirSync(out, { recursive: true })
const catalog = { version: 1, plugins: list.map(({ id, name, category, kind, tier, desc, tags }) => ({ id, name, category, kind, tier, desc, tags })) }
const defs = (tier) => ({ version: 1, tier, plugins: Object.fromEntries(list.filter((p) => p.tier === tier).map(({ id, engine, fixed, params }) => [id, { engine, fixed, params }])) })
writeFileSync(join(out, 'catalog.json'), JSON.stringify(catalog, null, 1) + '\n')
writeFileSync(join(out, 'free.json'), JSON.stringify(defs('free')) + '\n')
writeFileSync(join(out, 'studio.json'), JSON.stringify(defs('studio')) + '\n')
console.log('wrote', list.length, 'plugins:', list.filter((p) => p.kind === 'instrument').length, 'instruments,', list.filter((p) => p.tier === 'free').length, 'free')
