export interface BonePayload {
  id: string;
  name: string;
  parent: string | null;
  pivot: [number, number, number];
  rotation: [number, number, number];
}

export interface CubeFaceUV {
  /** 像素矩形 [x1, y1, x2, y2]，BB 纹理坐标（左上原点，v 向下） */
  uv: [number, number, number, number];
  /** 面 UV 旋转（0/90/180/270，BB face.rotation） */
  rotation: number;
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
  /** 六面 UV（像素矩形）；仅含 enabled 的面。无纹理时为 null */
  uv: Partial<Record<'north' | 'east' | 'south' | 'west' | 'up' | 'down', CubeFaceUV>> | null;
  /** 主纹理（材质）名；无纹理为 null */
  texture: string | null;
  /** 主纹理像素尺寸 [宽, 高]，Blender 端 UV 归一化用；无纹理为 null */
  texture_size: [number, number] | null;
}

export type Domain = 'model' | 'animation';

export interface SyncPayload {
  protocol: 'blockblend';
  /** v3（2026-08-04）：新增 deleted 字段（增量同步）。旧端（v2）会拒绝 v3。 */
  version: 3;
  source: 'blender' | 'blockbench';
  scene_id: string;
  scale: number;
  bones: BonePayload[];
  cubes: CubePayload[];
  animations: AnimationPayload[];
  /** 增量模式：已删除的对象 id（bone/cube/animation，接收端按 blockblend_id 删除）。
   *  字段存在（含空数组）= 增量快照（只 upsert payload 内对象 + 删 deleted）；
   *  字段缺失 = 全量快照（接收端按 keep_ids 差集删除，旧行为）。 */
  deleted?: string[];
  /** 本快照携带的数据域；缺省 = 模型+动画（旧客户端向后兼容）。
   *  模型权威模式 Blender 只推 ['animation']；接收端据此保护非权威域。 */
  domains?: Domain[];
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
