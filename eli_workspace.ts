// Mirror schema/eli.schema.json for standalone clients. Checked by tests/contracts.cjs.
export const SCHEMA_VERSION = 1;
export interface CloudHead {
  schema_version: typeof SCHEMA_VERSION;
  tenant_id: string;
  project_id: string;
  revision: number;
  hash: string;
}

// Legacy records omit schema_version and/or base_revision (revision - 1).
// Verify digests over the original bytes: time_ns exceeds JS safe integers.
export interface SnapshotRecord extends Omit<CloudHead, "hash" | "schema_version"> {
  schema_version?: typeof SCHEMA_VERSION;
  base_revision?: number;
  previous: string;
  action: string;
  ref: string;
  time_ns: bigint;
}

// prettier-ignore
export const LIMITS = {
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
} as const;
export type TrackCount = (typeof LIMITS.trackCounts)[number];
export type PadIndex = 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15;
export type ChokeGroup = 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8;
export type PatternIndex = 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7;

export interface VideoClip {
  key: string;
  start: number; // source in, seconds; out = start + duration (exclusive)
  duration: number;
  limit?: number;
  position?: number; // cumulative output frames at LIMITS.fps
}

export interface PatternHit {
  b: number; // track index within TrackCount
  i: PadIndex;
  k: PatternIndex;
  s: number; // 0..bars*stepsPerBar-1
  offset: number; // ±maxOffset ticks
  velocity?: number; // 0 rest, 1..127 hit
}

export type PlatformTarget = "web" | "desktop" | "waveshare_touch" | "mobile";

export interface PadSlot {
  padIndex: PadIndex;
  label: string;
  startSample: number;
  endSample: number;
  chokeGroup: ChokeGroup;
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
  ppqn: typeof LIMITS.ppqn;
  trackCount?: TrackCount;
  bars?: number;
  song?: PatternIndex[];
  cuts?: number[]; // increasing normalized markers strictly inside (0,1)
  clips?: VideoClip[];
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
  swingPct: number,
): number {
  const step16th = Math.max(1, Math.floor(ppqn / 4));
  const eighthStep = Math.max(1, Math.floor(ppqn / 2));
  let effectiveTick = tick;

  if (tick % eighthStep === step16th && swingPct > 50) {
    const swing = Math.min(LIMITS.maxSwing, swingPct);
    effectiveTick +=
      Math.round(((swing / 100 - 0.5) * LIMITS.swingPPQN) / 2) * (ppqn / LIMITS.swingPPQN);
  }

  const samplesPerTick = (sampleRate * 60) / (bpm * ppqn);
  return Math.max(0, Math.ceil(effectiveTick * samplesPerTick - 1e-8));
}
