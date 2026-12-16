// EDL (CMX3600-style) + xmeml XML from the cut log. Cuts carry timecode (SWX-03).
import { framesToTimecode, fpsSpec } from './timecode.mjs';
import { xmlEscape } from './util.mjs';
// cuts: [{source, atMs (from take start), note?}]; take: {id, fps, durationMs}
export function buildEdl(take, cuts) {
  const { rate, nominal, drop } = fpsSpec(take.fps);
  const sorted = [...cuts].sort((a, b) => a.atMs - b.atMs);
  const events = sorted.map((c, i) => {
    const startF = Math.floor((c.atMs / 1000) * rate);
    const endMs = i + 1 < sorted.length ? sorted[i + 1].atMs : (take.durationMs ?? c.atMs);
    const endF = Math.max(startF + 1, Math.floor((endMs / 1000) * rate));
    return { n: i + 1, source: c.source, startF, endF,
      recIn: framesToTimecode(startF, take.fps), recOut: framesToTimecode(endF, take.fps), note: c.note ?? '' };
  });
  const lines = [`TITLE: ${take.id}`, `FCM: ${drop ? 'DROP FRAME' : 'NON-DROP FRAME'}`, ''];
  for (const e of events) {
    lines.push(`${String(e.n).padStart(3, '0')}  ${String(e.source).slice(0, 8).padEnd(8)} V     C        ${e.recIn} ${e.recOut} ${e.recIn} ${e.recOut}`);
    lines.push(`* FROM CLIP NAME: ${e.source}${e.note ? ' | ' + e.note : ''}`);
  }
  const edl = lines.join('\n') + '\n';
  const clips = events.map(e => `      <clipitem id="clip-${e.n}"><name>${xmlEscape(e.source)}</name><start>${e.startF}</start><end>${e.endF}</end><in>${e.startF}</in><out>${e.endF}</out><file id="file-${xmlEscape(e.source)}"><name>${xmlEscape(e.source)}</name></file></clipitem>`).join('\n');
  const xml = `<?xml version="1.0" encoding="UTF-8"?>\n<xmeml version="5">\n  <sequence id="${xmlEscape(take.id)}">\n    <name>${xmlEscape(take.id)} pre-cut</name>\n    <rate><timebase>${nominal}</timebase><ntsc>${drop ? 'TRUE' : 'FALSE'}</ntsc></rate>\n    <media><video><track>\n${clips}\n    </track></video></media>\n  </sequence>\n</xmeml>\n`;
  return { edl, xml, events };
}
