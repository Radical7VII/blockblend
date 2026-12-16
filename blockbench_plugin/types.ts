export interface ModePayload {
  mode: 'edit' | 'animate';
  target_project_id?: string;
  active_anim_id?: string;
  time?: number;
}

export interface BonePayload {
  visibility?: boolean;
  id: string;
  name: string;
  parent: string | null;
  pivot: [number, number, number];
  rotation: [number, number, number];
  /** Omission preserves existing children; an empty array clears them. */
  locators?: {
    id: string;
    name: string;
    position: [number, number, number];
    rotation: [number, number, number];
    ignore_inherited_scale?: boolean;
  }[];
}

export interface CubeFaceUV {
  /** 像素矩形 [x1, y1, x2, y2]，BB 纹理坐标（左上原点，v 向下） */
  uv: [number, number, number, number];
  /** 面 UV 旋转（0/90/180/270，BB face.rotation） */
  rotation: number;
  /** 面级纹理名；缺失时沿用 cube.texture/Blockbench 原有面纹理。 */
  texture?: string | null;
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
  /** 水平镜像 UV（BB cube.mirror_uv，jsonimport CubePolygons/build + default_uv_for 用）。
   *  可选：旧端不发，缺失按 false 处理。 */
  mirror?: boolean;
  /** 六面 UV（像素矩形）；仅含 enabled 且非退化的面。无显式 UV 时为 null */
  uv: Partial<Record<'north' | 'east' | 'south' | 'west' | 'up' | 'down', CubeFaceUV>> | null;
  /** 主纹理（材质）名；无纹理为 null */
  texture: string | null;
  /** 主纹理像素尺寸 [宽, 高]，Blender 端 UV 归一化用；无纹理为 null */
  texture_size: [number, number] | null;
  /** cube 是否可见（BL 端对应对象隐藏）。可选：旧端不发，缺失按可见处理 */
  visibility?: boolean;
}

/** Blockbench Mesh 的本地坐标与拓扑；顶点/面 key 在往返中保持稳定。 */
export interface PolyMeshPayload {
  id: string;
  name: string;
  bone: string;
  pivot: [number, number, number];
  rotation: [number, number, number];
  vertices: Record<string, [number, number, number]>;
  faces: Record<string, {
    vertices: string[];
    uv: Record<string, [number, number]>;
    texture: string | null;
  }>;
  /** MesHY 以工程纹理宽高把 UV 像素值归一化到 Bedrock。 */
  texture_size?: [number, number];
  seams?: Record<string, 'auto' | 'join' | 'divide'>;
  shading?: 'flat' | 'smooth';
  visibility?: boolean;
}


export interface TexturePayload {
  /** 纹理名（与 cube.texture / 材质名对应） */
  name: string;
  width: number;
  height: number;
  /** PNG 位图 base64（data URL 或纯 base64）。可选：位图不过协议时 BL 端用户手动指定 */
  source?: string;
  render_sides?: 'front' | 'double' | 'auto';
  fingerprint?: string;
}

export interface SyncPayload {
  event_seq?: number;
  active_animation_id?: string | null;
  playing_animation_ids?: string[];
  timeline_time?: number;
  molang_variables?: string;
  protocol: 'blockblend';
  /** v3（2026-08-04）：新增 deleted 字段（增量同步）。旧端（v2）会拒绝 v3。 */
  version: 3 | 4;
  source: 'blender' | 'blockbench';
  scene_id: string;
  scale: number;
  /** 推送序号（BB→BL，2026-08-07）：单调递增，接收端拒绝乱序/重复推送。可选（旧端无）。 */
  seq?: number;
  /** BB 工程绑定元数据（P0 生产加固）：BB→BL /snapshot 附带，用于 BL 侧绑定目标工程与版本。 */
  project_id?: string;
  project_name?: string;
  session_id?: string;
  revision?: number;
  /** BL→BB 工程绑定与幂等重试字段（P0 生产加固）：旧端缺省时按兼容模式放行。 */
  request_id?: string;
  target_project_id?: string;
  target_session_id?: string;
  base_revision?: number;
  force_rebind?: boolean;
  bones: BonePayload[];
  cubes: CubePayload[];
  /** v4：多边形网格；v3 不携带。 */
  meshes?: PolyMeshPayload[];
  animations: AnimationPayload[];
  /** 纹理位图（BB→BL，2026-08-18）：BL 端据此创建 Blender image 赋给材质。
   *  可选：旧端/无位图时不带，BL 端用户手动指定图像。 */
  textures?: TexturePayload[];
  /** 增量模式：已删除的对象 id（bone/cube/animation，接收端按 blockblend_id 删除）。
   *  字段存在（含空数组）= 增量快照（只 upsert payload 内对象 + 删 deleted）；
   *  字段缺失 = 全量快照（接收端按 keep_ids 差集删除，旧行为）。 */
  deleted?: string[];
  /** BB 工程坐标系是否居中（F2.6，2026-08-23）：true = centered_grid
   *  （Bedrock/generic，模型坐标 −8..8 对称）；false = 角点原点
   *  （Java block/item，0..16）。BL 端据此在导入时统一坐标语义：
   *  false 时 cube origin/pivot 与 bone pivot 的 X/Z 轴 −8 居中，反推时
   *  对称 +8。可选：旧端/缺失按 true 处理（不偏移，现状）。 */
  centered_grid?: boolean;
}

export interface PoseBone {
  /** 相对 rest 的旋转 delta（度，BB 内部） */
  rotation: [number, number, number];
  /** 相对 rest 的位移 delta（BB 内部，相对 bone） */
  position: [number, number, number];
  /** 相对 rest(=1) 的缩放（BB 内部序） */
  scale: [number, number, number];
}

export interface PosePayload {
  clear?: boolean;
  target_project_id?: string;
  /** BL 当前帧号（诊断/调试） */
  frame: number;
  /** BL 当前帧映射的时间（秒，frame 模式换算）——BB 播放头跟随 */
  time: number;
  /** bone id → pose delta（BL Pose Mode 当前帧，纯预览不落 keyframe） */
  bones: Record<string, PoseBone>;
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
  meshes: { added: PolyMeshPayload[]; removed: string[]; updated: PolyMeshPayload[] };
  animations: AnimationDiff;
  sceneChanged: boolean;
}

export interface KeyframePayload {
  time: number;
  /** dp0(pre) 数值三元组——数值帧才有（S2/S3，2026-09-06）。BB 内部值可为
   *  Molang 表达式字符串：任一轴非数值时整帧走 `expr` 原样载体，不发 value。 */
  value?: [number, number, number];
  /** dp1(post) 数值三元组——BB 2dp 关键帧（pre≠post）才有（S2）。Blender
   *  单值 fcurve 只能存 pre；post 侧存 BL action sidecar 原样回推。 */
  post?: [number | string, number | string, number | string];
  /** dp0 原样值——任一轴为 Molang 表达式（非数值）时整帧走这里（S3）。
   *  字符串原样透传（BB 内部存储形态），BL 不求值、不数值化。与 value 互斥。 */
  expr?: { x: string | number; y: string | number; z: string | number };
  interpolation: 'linear' | 'step' | 'catmullrom' | 'bezier';
  bezier_linked?: boolean;
  bezier_left_time?: [number, number, number];
  bezier_right_time?: [number, number, number];
  bezier_left_value?: [number, number, number];
  bezier_right_value?: [number, number, number];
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
  /** BB 三态（S2，2026-09-06）：once 播一次、loop 循环、hold 播一次钳末帧。 */
  loop: 'once' | 'loop' | 'hold';
  fps: number;
  bones: Record<string, BoneChannel>;
  /** 动画级 Bedrock/Molang 字段（S3，2026-09-06）：非空才发；BL 存注册表
   *  entry 原样回推，不数值化、不求值。 */
  anim_time_update?: string;
  blend_weight?: string;
  start_delay?: string;
  loop_delay?: string;
}

export type SyncConflictCode = 'project_mismatch' | 'revision_stale';

export interface SyncAppliedCounts {
  bones: number;
  cubes: number;
  meshes?: number;
  animations?: number;
}

export interface ProjectBindingMeta {
  project_id: string | null;
  project_name: string | null;
  session_id: string;
  revision: number;
}

export interface HealthResponse extends ProjectBindingMeta {
  ok: boolean;
  protocol: 'blockblend';
  format: string | null;
  centered_grid: boolean;
}

export interface SyncResult {
  ok: boolean;
  /** 可选 HTTP 状态码提示（409 冲突 / 400 请求非法 / 500 内部错误）。 */
  status?: number;
  code?: SyncConflictCode;
  error?: string;
  applied?: SyncAppliedCounts;
  warnings?: string[];
  project_id?: string | null;
  project_name?: string | null;
  session_id?: string;
  revision?: number;
  duplicate?: boolean;
}

export interface ControlResult {
  ok: boolean;
  status?: number;
  code?: SyncConflictCode;
  error?: string;
  project_id?: string | null;
  project_name?: string | null;
  session_id?: string;
  revision?: number;
}

export interface TimelinePayload {
  time: number;
  playing?: boolean;
  target_project_id?: string;
}

export interface SelectionPayload {
  bones?: string[];
  cubes?: string[];
  meshes?: string[];
  target_project_id?: string;
}

export interface StateResponse {
  project_id: string | null;
  project_name: string | null;
  session_id: string;
  revision: number;
  mode: 'edit' | 'animate';
  active_animation_id: string | null;
  playing_animation_ids: string[];
  timeline_time: number;
  molang_variables: string;
  selection: Required<Pick<SelectionPayload, 'bones' | 'cubes' | 'meshes'>>;
  event_seq: number;
}

export interface CameraPayload {
  position: [number, number, number];
  target: [number, number, number];
  ortho: boolean;
  zoom?: number;
  fov?: number;
  target_project_id?: string;
}

type EditEventMeta = Omit<ProjectBindingMeta, 'project_id'> & { project_id: string };

export interface LiveEventPayloads {
  mode_changed: object;
  anim_state_changed: object;
  timeline_changed: object;
  selection_changed: object;
  model_changed: EditEventMeta & { payload: SyncPayload };
  texture_changed: EditEventMeta & { textures: TexturePayload[] };
  camera_changed: { project_id: string; camera: CameraPayload };
}

export type LiveEvent = {
  [Kind in keyof LiveEventPayloads]: {
    seq: number;
    ts: number;
    type: Kind;
    payload: LiveEventPayloads[Kind];
  };
}[keyof LiveEventPayloads];
