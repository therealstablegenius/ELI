
export type PlatformTarget = "web" | "desktop" | "waveshare_touch" | "mobile";

export interface PadSlot {
  padIndex: number; // 0..15
  label: string;
  startSample: number;
  endSample: number;
  chokeGroup: number;
  armed: boolean;
}

export interface TimelineTrackItem {
  id: string;
  kind: "beat" | "vocal" | "video";
  title: string;
  startTick: number;
  lengthTicks: number;
}

export interface EliClientState {
  tenantId: string;
  projectId: string;
  platform: PlatformTarget;
  online: boolean;
  awsBridgeEnabled: boolean;
  bpm: number;
  ppqn: 96 | 480;
  swingPct: number; // 50..75
  recordingVocal: boolean;
  pads: PadSlot[];
  timeline: TimelineTrackItem[];
}

/**
 * Computes sample offset for a given sequencer tick, applying MPC-style
 * swing offset on off-beat 16th steps while preserving exact sample clock math.
 */
export function tickToSampleOffset(
  tick: number,
  sampleRate: number,
  bpm: number,
  ppqn: number,
  swingPct: number
): number {
  const step16th = Math.max(1, Math.floor(ppqn / 4));
  const eighthStep = Math.max(1, Math.floor(ppqn / 2));
  let effectiveTick = tick;

  if (tick % eighthStep === step16th && swingPct > 50) {
    const swingRatio = Math.min(1, Math.max(0, (swingPct - 50) / 25));
    effectiveTick = tick + Math.round(swingRatio * 12) * (ppqn / 96);
  }

  const samplesPerTick = (sampleRate * 60) / (bpm * ppqn);
  return Math.max(0, Math.round(effectiveTick * samplesPerTick));
}
