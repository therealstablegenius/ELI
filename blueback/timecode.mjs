// Timecode for supported rates. Drop-frame only for 29.97 / 59.94 (SMPTE).
export const FPS = {
  '23.976': { rate: 24000 / 1001, nominal: 24, drop: false },
  '24': { rate: 24, nominal: 24, drop: false },
  '25': { rate: 25, nominal: 25, drop: false },
  '29.97': { rate: 30000 / 1001, nominal: 30, drop: true },
  '30': { rate: 30, nominal: 30, drop: false },
  '50': { rate: 50, nominal: 50, drop: false },
  '59.94': { rate: 60000 / 1001, nominal: 60, drop: true },
  '60': { rate: 60, nominal: 60, drop: false },
};
export function fpsSpec(fps) {
  const s = FPS[String(fps)];
  if (!s) throw new Error(`unsupported fps ${fps}; supported: ${Object.keys(FPS).join(', ')}`);
  return s;
}
const pad = (n) => String(n).padStart(2, '0');
export function framesToTimecode(totalFrames, fps) {
  const { nominal, drop } = fpsSpec(fps);
  let f = Math.max(0, Math.floor(totalFrames));
  if (drop) {
    const dropPerMin = nominal === 30 ? 2 : 4;
    const framesPer10Min = nominal * 600 - dropPerMin * 9;
    const framesPerMin = nominal * 60 - dropPerMin;
    const d = Math.floor(f / framesPer10Min), m = f % framesPer10Min;
    f += dropPerMin * 9 * d + (m >= dropPerMin ? dropPerMin * Math.floor((m - dropPerMin) / framesPerMin) : 0);
  }
  const ff = f % nominal, s = Math.floor(f / nominal) % 60,
    min = Math.floor(f / (nominal * 60)) % 60, h = Math.floor(f / (nominal * 3600)) % 24;
  return `${pad(h)}:${pad(min)}:${pad(s)}${drop ? ';' : ':'}${pad(ff)}`;
}
export function elapsedToTimecode(elapsedMs, fps, startFrames = 0) {
  const { rate } = fpsSpec(fps);
  return framesToTimecode(startFrames + Math.floor((elapsedMs / 1000) * rate), fps);
}
export function timecodeToFrames(tc, fps) {
  const { nominal, drop } = fpsSpec(fps);
  const m = /^(\d{2}):(\d{2}):(\d{2})[:;](\d{2})$/.exec(tc);
  if (!m) throw new Error(`bad timecode ${tc}`);
  const [, h, min, s, ff] = m.map(Number);
  let f = ((h * 3600 + min * 60 + s) * nominal) + ff;
  if (drop) { const d = nominal === 30 ? 2 : 4; f -= d * (h * 60 + min - Math.floor((h * 60 + min) / 10)); }
  return f;
}
