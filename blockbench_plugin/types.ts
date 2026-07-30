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
  version: 1;
  source: 'blender';
  scene_id: string;
  scale: number;
  bones: BonePayload[];
  cubes: CubePayload[];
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

export interface Diff {
  bones: BoneDiff;
  cubes: CubeDiff;
  sceneChanged: boolean;
}
