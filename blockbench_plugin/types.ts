export interface BonePayload {
  id: string;
  name: string;
  parent: string | null;
  pivot: [number, number, number];
  rotation: [number, number, number];
}

export interface CubePayload {
  id: string;
  name: string;
  bone: string;
  origin: [number, number, number];
  size: [number, number, number];
  pivot: [number, number, number];
  rotation: [number, number, number];
  inflate: number;
}

export interface SyncPayload {
  protocol: 'blockblend';
  version: 2;
  source: 'blender';
  scene_id: string;
  scale: number;
  bones: BonePayload[];
  cubes: CubePayload[];
  animations: AnimationPayload[];
}

export interface BoneDiff {
  added: BonePayload[];
  removed: string[];
  updated: BonePayload[];
}

export interface CubeDiff {
  added: CubePayload[];
  removed: string[];
  updated: CubePayload[];
}

export interface AnimationDiff {
  added: AnimationPayload[];
  removed: string[];
  updated: AnimationPayload[];
}

export interface Diff {
  bones: BoneDiff;
  cubes: CubeDiff;
  animations: AnimationDiff;
  sceneChanged: boolean;
}

export interface KeyframePayload {
  time: number;
  value: [number, number, number];
  interpolation: 'linear' | 'step' | 'catmullrom';
}

export interface BoneChannel {
  rotation: KeyframePayload[];
  position: KeyframePayload[];
  scale: KeyframePayload[];
}

export interface AnimationPayload {
  id: string;
  name: string;
  length: number;
  loop: 'loop' | 'once';
  fps: number;
  bones: Record<string, BoneChannel>;
}
