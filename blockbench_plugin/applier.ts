// Blockbench shadows the DOM Animation constructor at runtime.
declare const Animation: typeof _Animation;
type Animation = _Animation;
/// <reference types="three" />
/// <reference types="blockbench-types" />
import type {
  SyncPayload, BonePayload, CubePayload, PolyMeshPayload, AnimationPayload,
  KeyframePayload, Diff, PosePayload, PoseBone, SyncResult, ControlResult, StateResponse, SelectionPayload,
  HealthResponse, ProjectBindingMeta, CameraPayload,
} from './types.ts';
import { computeDiff } from './diff.ts';
import { dbg, fmt, maxCubes } from './log.ts';

const ROOT_ID = 'bb_root';
const REQUEST_CACHE_LIMIT = 64;

// cube 六面方向。与 snapshot.ts / protocol/schema.json 一致；此处独立定义而
// 非 import snapshot.ts —— snapshot.ts 已 import applier，反向导入会成环。
const FACE_DIRS = ['north', 'east', 'south', 'west', 'up', 'down'] as const;

// 反查绑定持久化 key：节点 uuid → Blender payload id。内存反查表
// (boneIds/cubeIds/animIds) 在插件重启后清空，若绑定只在内存，重启后
// Blender 端 id 与 BB 节点 uuid 的对应关系断裂 → 正向同步按 Blender id
// 找不到既有节点、反向拉取按 uuid 找不到 Blender 对象 → 每次重启后第一次
// 同步都复制一份节点。持久化后跨会话恢复绑定，双向幂等。
// 写入按 Blender scene_id 分区(场景替换时整体作废),读取按 node.uuid 全表合并
// (uuid 全局唯一,跨 scene 无冲突,且拉取序列化路径不经 apply 也能恢复绑定)。
const LS_KEY = 'blockblend_idmap';

interface IdMap {
  cubes: Record<string, string>; // node uuid → Blender payload id
  meshes: Record<string, string>;
  bones: Record<string, string>;
  anims: Record<string, string>;
}

interface ProjectRuntimeState {
  lastPayload: SyncPayload | null;
  boneNodes: Record<string, Group>;
  cubeNodes: Record<string, Cube>;
  meshNodes: Record<string, Mesh>;
  animNodes: Record<string, Animation>;
  boneIds: Map<Group, string>;
  cubeIds: Map<Cube, string>;
  meshIds: Map<Mesh, string>;
  animIds: Map<Animation, string>;
  idMap: IdMap;
  sceneId: string | null;
  revision: number;
  recentRequests: Map<string, SyncResult>;
}

function generateSessionId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
  } catch { /* fallback below */ }
  return `bb_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

function vec3Equal(a: readonly number[] | undefined, b: readonly number[] | undefined): boolean {
  if (!a || !b || a.length < 3 || b.length < 3) return false;
  return Math.abs(a[0] - b[0]) <= 1e-9
    && Math.abs(a[1] - b[1]) <= 1e-9
    && Math.abs(a[2] - b[2]) <= 1e-9;
}

class Applier {
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};
  private meshNodes: Record<string, Mesh> = {};
  private animNodes: Record<string, Animation> = {};
  private animWarnings: string[] = [];
  private sceneId: string | null = null;
  private readonly sessionId: string = generateSessionId();
  private revision = 0;
  private recentRequests: Map<string, SyncResult> = new Map();
  private activeProjectKey: string | null = null;
  private projectStates: Map<string, ProjectRuntimeState> = new Map();
  private fallbackProjectIds: WeakMap<object, string> = new WeakMap();
  // 每个 cube 上次从 BL 应用的 face 载荷签名（WeakMap：cube 删除即随 GC
  // 释放，无泄漏）。几何-only push（纯平移/旋转——origin/pivot 变而 uv 没
  // 变）靠它判定「BL 没动 uv」→ 一个字节都不回写 BB 面数据：BB 端手工
  // per-face UV/启用/贴图是 BB 私产，一次 Blender 移动不该被复位
  // （2026-09-06 用户实测「移动 cube 导致 UV 变化」根因）。uv/texture
  // 真变了（签名不同）才全量按协议重写（含「缺席面 = disabled」语义）。
  private appliedFaces: WeakMap<Cube, string | null> = new WeakMap();
  private assignedTextures = new WeakMap<object, string>();
  // 当前 scene 的持久化绑定(apply 时载入,findXById 正向反查用,限定当前 scene)
  private idMap: IdMap = { cubes: {}, meshes: {}, bones: {}, anims: {} };
  // localStorage 全表合并缓存(惰性)。getXxx 反查用:拉取序列化路径不经 apply,
  // 重启后首次拉取也必须能恢复绑定,故不依赖 scene 上下文,按 node.uuid 全表查。
  private persisted: IdMap | null = null;

  private externalPose: Map<Group, PoseBone> | null = null;

  applyExternalPose(): void {
    if (!this.externalPose?.size) return;
    if (typeof Modes === 'undefined' || !Modes.animate || (typeof Timeline !== 'undefined' && Timeline.playing)
        || this.activeProjectKey !== (this.currentProjectId() ?? '__default__')) {
      this.clearExternalPose();
      return;
    }
    for (const [group, pose] of this.externalPose) {
      const mesh = group.mesh;
      if (!mesh) continue;
      const rotation = mesh.fix_rotation;
      const position = mesh.fix_position;
      const radians = Math.PI / 180;
      mesh.rotation.set(
        (rotation?.x ?? 0) + pose.rotation[0] * radians,
        (rotation?.y ?? 0) + pose.rotation[1] * radians,
        (rotation?.z ?? 0) + pose.rotation[2] * radians,
      );
      mesh.position.set(
        (position?.x ?? 0) + pose.position[0],
        (position?.y ?? 0) + pose.position[1],
        (position?.z ?? 0) + pose.position[2],
      );
      mesh.scale.set(...pose.scale);
      mesh.updateMatrixWorld?.(true);
    }
  }

  clearExternalPose(): void {
    if (!this.externalPose) return;
    this.externalPose = null;
    if (typeof Animator !== 'undefined' && typeof Modes !== 'undefined'
        && Modes.animate && (typeof Timeline === 'undefined' || !Timeline.playing)) Animator.preview?.();
  }

  applyPose(pose: PosePayload): ControlResult {
    const mismatch = this.checkTargetProject(pose.target_project_id);
    if (mismatch) return mismatch;
    if (typeof Modes === 'undefined' || !Modes.animate
        || (typeof Timeline !== 'undefined' && Timeline.playing)) {
      this.clearExternalPose();
      return { ok: true };
    }
    const resolved = new Map<Group, PoseBone>();
    if (!pose.clear && Object.keys(pose.bones).length) {
      const groups = this.indexUuidBones();
      for (const [id, transform] of Object.entries(pose.bones)) {
        const group = this.resolveBone(id, groups);
        if (group) resolved.set(group, transform);
      }
    }
    this.externalPose = resolved.size ? resolved : null;
    this.applyTimeline(pose.time, undefined, true);
    this.applyExternalPose();
    return { ok: true };
  }

  applyTimeline(time: number, _playing?: boolean, preservePose = false): ControlResult {
    if (typeof Timeline !== 'undefined' && !Timeline.playing) {
      if (!preservePose) this.externalPose = null;
      Timeline.setTime(time);
      if (typeof Animator !== 'undefined') Animator.preview?.();
    }
    return { ok: true };
  }

  applySelection(selection: SelectionPayload): ControlResult {
    const groups = this.indexUuidBones();
    const cubes = this.indexUuidCubes();
    const meshes = this.indexUuidMeshes();
    const selectedGroups = new Set((selection.bones ?? []).map(id => this.resolveBone(id, groups)));
    const selectedElements = new Set([
      ...(selection.cubes ?? []).map(id => this.resolveCube(id, cubes)),
      ...(selection.meshes ?? []).map(id => this.resolveMesh(id, meshes)),
    ]);
    const elements = typeof Outliner === 'undefined' ? undefined : Outliner.selected;
    if (elements) {
      for (const old of elements) old.selected = false;
      elements.length = 0;
    }
    const groupSelection = typeof Group === 'undefined' ? undefined : Group.multi_selected ?? Group.selected;
    if (Array.isArray(groupSelection)) groupSelection.length = 0;
    for (const group of groups.values()) {
      group.selected = selectedGroups.has(group);
      if (group.selected) {
        groupSelection?.push(group);
        group.openUp?.();
      }
    }
    for (const node of [...cubes.values(), ...meshes.values()]) {
      node.selected = selectedElements.has(node);
      if (node.selected) {
        elements?.push(node);
        if (node.parent !== 'root') node.parent?.openUp?.();
      }
    }
    if (typeof updateSelection === 'function') updateSelection();
    (globalThis as any).Transformer?.updateSelection?.();
    return { ok: true };
  }

  advanceRevision(): ProjectBindingMeta {
    this.getProjectInfo();
    this.revision++;
    return this.getProjectInfo();
  }

  getCameraSnapshot(): CameraPayload | null {
    const preview = typeof Preview !== 'undefined' ? Preview.selected : undefined;
    if (!preview?.camera || !preview.controls?.target) return null;
    const { position } = preview.camera;
    const { target } = preview.controls;
    return {
      position: [position.x, position.y, position.z],
      target: [target.x, target.y, target.z],
      ortho: preview.isOrtho,
      zoom: preview.camOrtho?.zoom,
      fov: preview.camPers?.fov,
    };
  }

  applyCamera(cam: CameraPayload): ControlResult {
    const mismatch = this.checkTargetProject(cam.target_project_id);
    if (mismatch) return mismatch;
    const preview = typeof Preview !== 'undefined' ? Preview.selected : undefined;
    if (!preview?.camera || !preview.controls?.target) return { ok: false, error: 'Preview unavailable' };
    if (preview.isOrtho !== cam.ortho) preview.setProjectionMode(cam.ortho);
    preview.camera.position.set(...cam.position);
    preview.controls.target.set(...cam.target);
    if (cam.zoom !== undefined) preview.camOrtho.zoom = cam.zoom;
    if (cam.fov !== undefined) preview.camPers.fov = cam.fov;
    preview.camOrtho.updateProjectionMatrix();
    preview.camPers.updateProjectionMatrix();
    preview.controls.update();
    return { ok: true };
  }

  getStateSnapshot(eventSeq = 0): StateResponse {
    const info = this.getProjectInfo();
    const animation = typeof Animation === 'undefined' ? null : Animation.selected;
    const elements = typeof Outliner === 'undefined' ? [] : Outliner.selected ?? [];
    const groups = typeof Group === 'undefined' ? [] : Group.multi_selected ?? Group.selected ?? [];
    return {
      ...info,
      mode: typeof Modes !== 'undefined' && Modes.animate ? 'animate' : 'edit',
      active_animation_id: animation ? this.getAnimId(animation) ?? animation.uuid : null,
      playing_animation_ids: (typeof AnimationItem === 'undefined' ? [] : AnimationItem.all)
        .filter(a => a.playing).map(a => this.getAnimId(a as Animation) ?? a.uuid),
      timeline_time: typeof Timeline === 'undefined' ? 0 : Number(Timeline.time || 0),
      molang_variables: typeof Project === 'undefined' ? '' : String(Project?.variable_placeholders ?? ''),
      selection: {
        bones: groups.map(g => this.getBoneId(g) ?? g.uuid).sort(),
        cubes: elements.filter(e => e.type === 'cube').map(e => this.getCubeId(e as Cube) ?? e.uuid).sort(),
        meshes: elements.filter(e => e.type === 'mesh').map(e => this.getMeshId(e as Mesh) ?? e.uuid).sort(),
      },
      event_seq: eventSeq,
    };
  }

  // 反向同步反查映射:BB 对象 → Blender 上次推送的 payload id(snapshot 序列化用)
  // 内存表会话内最新;miss 时回退 localStorage 持久化绑定(跨会话)
  public boneIds: Map<Group, string> = new Map();
  public cubeIds: Map<Cube, string> = new Map();
  public meshIds: Map<Mesh, string> = new Map();
  public animIds: Map<Animation, string> = new Map();

  private currentProjectId(): string | null {
    if (typeof Project === 'undefined' || !Project) return null;
    const raw = (Project as unknown as { uuid?: unknown }).uuid;
    if (typeof raw === 'string' && raw) return raw;
    let synthetic = this.fallbackProjectIds.get(Project as unknown as object);
    if (!synthetic) {
      synthetic = `proj_${generateSessionId()}`;
      this.fallbackProjectIds.set(Project as unknown as object, synthetic);
    }
    return synthetic;
  }

  private currentProjectName(): string | null {
    if (typeof Project === 'undefined' || !Project) return null;
    return typeof Project.name === 'string' && Project.name ? Project.name : 'untitled';
  }

  private currentCenteredGrid(): boolean {
    return (typeof Format !== 'undefined' ? (Format as any)?.centered_grid : true) !== false;
  }

  /** 多标签工程隔离：切到另一个 Blockbench 工程时保存/恢复各自的运行时状态，
   *  防止 Tab A 的节点表/revision 污染 Tab B。同工程内不拷贝，保持零开销。 */
  private syncActiveProjectState(): void {
    const key = this.currentProjectId() ?? '__default__';
    if (this.activeProjectKey === key) return;
    if (this.activeProjectKey !== null) {
      this.projectStates.set(this.activeProjectKey, {
        lastPayload: this.lastPayload,
        boneNodes: this.boneNodes,
        cubeNodes: this.cubeNodes,
        meshNodes: this.meshNodes,
        animNodes: this.animNodes,
        boneIds: this.boneIds,
        cubeIds: this.cubeIds,
        meshIds: this.meshIds,
        animIds: this.animIds,
        idMap: this.idMap,
        sceneId: this.sceneId,
        revision: this.revision,
        recentRequests: this.recentRequests,
      });
    }
    const existing = this.projectStates.get(key);
    if (existing) {
      this.lastPayload = existing.lastPayload;
      this.boneNodes = existing.boneNodes;
      this.cubeNodes = existing.cubeNodes;
      this.meshNodes = existing.meshNodes;
      this.animNodes = existing.animNodes;
      this.boneIds = existing.boneIds;
      this.cubeIds = existing.cubeIds;
      this.meshIds = existing.meshIds;
      this.animIds = existing.animIds;
      this.idMap = existing.idMap;
      this.sceneId = existing.sceneId;
      this.revision = existing.revision;
      this.recentRequests = existing.recentRequests;
    } else if (this.activeProjectKey !== null) {
      this.lastPayload = null;
      this.boneNodes = {};
      this.cubeNodes = {};
      this.meshNodes = {};
      this.animNodes = {};
      this.boneIds = new Map();
      this.cubeIds = new Map();
      this.meshIds = new Map();
      this.animIds = new Map();
      this.idMap = { cubes: {}, meshes: {}, bones: {}, anims: {} };
      this.sceneId = null;
      this.revision = 0;
      this.recentRequests = new Map();
    }
    this.externalPose = null;
    this.activeProjectKey = key;
  }

  getProjectInfo(): ProjectBindingMeta {
    this.syncActiveProjectState();
    return {
      project_id: this.currentProjectId(),
      project_name: this.currentProjectName(),
      session_id: this.sessionId,
      revision: this.revision,
    };
  }

  getHealthInfo(): HealthResponse {
    const info = this.getProjectInfo();
    return {
      ok: true,
      protocol: 'blockblend',
      ...info,
      format: typeof Format !== 'undefined' ? (Format?.id ?? null) : null,
      centered_grid: this.currentCenteredGrid(),
    };
  }

  checkTargetProject(targetProjectId?: string): ControlResult | null {
    const info = this.getProjectInfo();
    if (targetProjectId && info.project_id && targetProjectId !== info.project_id) {
      return {
        ok: false,
        status: 409,
        code: 'project_mismatch',
        error: `目标工程不匹配（请求 ${targetProjectId}，当前 ${info.project_name ?? info.project_id}）`,
        ...info,
      };
    }
    return null;
  }

  private rememberRequest(requestId: string | undefined, res: SyncResult): void {
    if (!requestId) return;
    if (this.recentRequests.has(requestId)) this.recentRequests.delete(requestId);
    this.recentRequests.set(requestId, res);
    while (this.recentRequests.size > REQUEST_CACHE_LIMIT) {
      const oldest = this.recentRequests.keys().next().value;
      if (oldest === undefined) break;
      this.recentRequests.delete(oldest);
    }
  }

  getBoneId(g: Group): string | undefined {
    this.syncActiveProjectState();
    return this.boneIds.get(g) ?? this.persistedTable().bones[g.uuid];
  }
  getCubeId(c: Cube): string | undefined {
    this.syncActiveProjectState();
    return this.cubeIds.get(c) ?? this.persistedTable().cubes[c.uuid];
  }
  getMeshId(m: Mesh): string | undefined {
    this.syncActiveProjectState();
    return this.meshIds.get(m) ?? this.persistedTable().meshes?.[m.uuid];
  }
  getAnimId(a: Animation): string | undefined {
    this.syncActiveProjectState();
    return this.animIds.get(a) ?? this.persistedTable().anims[a.uuid];
  }

  /** BL 激活某动画(id) → 设成 BB 当前动画（Animation.select()，2026-09-06）。 */
  selectAnimation(id: string, targetProjectId?: string): ControlResult {
    const mismatch = this.checkTargetProject(targetProjectId);
    if (mismatch) return mismatch;
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    const cached = this.animNodes[id];
    const anim = (cached && items.includes(cached) ? cached : undefined)
      ?? this.findAnimById(id)
      ?? items.find((a) => a.uuid === id);
    if (!anim) return { ok: false, error: `动画 ${id} 不存在`, ...this.getProjectInfo() };
    try {
      const anyAnim = anim as unknown as {
        select?: () => unknown; playing?: boolean;
      };
      if (typeof anyAnim.select === 'function') {
        anyAnim.select();
      } else if (anyAnim) {
        anyAnim.playing = true; // 无 select 的测试桩：至少标 playing
      }
      return { ok: true, ...this.getProjectInfo() };
    } catch (e) {
      return { ok: false, error: e instanceof Error ? e.message : String(e), ...this.getProjectInfo() };
    }
  }



  // 全表合并缓存:读取时把各 scene 分区并成一张 uuid → id 表(node.uuid 全局
  // 唯一,跨 scene 合并无冲突;分区仅用于写入隔离与场景替换清理)
  private persistedTable(): IdMap {
    if (this.persisted) return this.persisted;
    const merged: IdMap = { cubes: {}, meshes: {}, bones: {}, anims: {} };
    try {
      const all = JSON.parse(globalThis.localStorage?.getItem(LS_KEY) ?? '{}');
      for (const key of Object.keys(all ?? {})) {
        const entry = all[key];
        if (!entry || typeof entry !== 'object') continue;
        Object.assign(merged.cubes, entry.cubes ?? {});
        Object.assign(merged.meshes, entry.meshes ?? {});
        Object.assign(merged.bones, entry.bones ?? {});
        Object.assign(merged.anims, entry.anims ?? {});
      }
    } catch {
      // 解析失败/存储不可用:空表
    }
    this.persisted = merged;
    return merged;
  }

  // 载入当前 scene 的持久化绑定(localStorage 不可用时静默降级为空表)
  private loadIdMap(sceneId: string) {
    this.sceneId = sceneId;
    this.idMap = { cubes: {}, meshes: {}, bones: {}, anims: {} };
    try {
      const raw = globalThis.localStorage?.getItem(LS_KEY);
      if (raw) {
        const all = JSON.parse(raw);
        if (all?.[sceneId]) this.idMap = all[sceneId];
      }
    } catch {
      // 解析失败/存储不可用:空表,仅会话内绑定
    }
  }

  // 把当前内存反查表快照写回 localStorage(apply 成功末尾调用)。按 scene 分区
  // 写入(场景替换时整体清掉该分区),合并缓存同步更新。
  private persist() {
    if (!this.sceneId) return;
    try {
      const cubes: Record<string, string> = { ...this.idMap.cubes };
      for (const [node, id] of this.cubeIds) cubes[node.uuid] = id;
      const meshes: Record<string, string> = { ...(this.idMap.meshes ?? {}) };
      for (const [node, id] of this.meshIds) meshes[node.uuid] = id;
      const bones: Record<string, string> = { ...this.idMap.bones };
      for (const [node, id] of this.boneIds) bones[node.uuid] = id;
      const anims: Record<string, string> = { ...this.idMap.anims };
      for (const [node, id] of this.animIds) anims[node.uuid] = id;
      const all = JSON.parse(globalThis.localStorage?.getItem(LS_KEY) ?? '{}');
      this.idMap = { cubes, meshes, bones, anims };
      all[this.sceneId] = this.idMap;
      globalThis.localStorage?.setItem(LS_KEY, JSON.stringify(all));
      const merged = this.persistedTable();
      Object.assign(merged.cubes, cubes);
      Object.assign(merged.meshes, meshes);
      Object.assign(merged.bones, bones);
      Object.assign(merged.anims, anims);
    } catch {
      // 存储不可用:绑定仅会话内有效
    }
  }

  // 正向同步查找:Blender payload id → BB 节点。内存表/索引按 id 查不到时
  // (插件重启后,Blender id ≠ 节点 uuid),经持久化 idMap 反查节点 uuid 定位。
  private findBoneById(uuidBones: Map<string, Group>, id: string): Group | undefined {
    const bindings = { ...this.persistedTable().bones, ...this.idMap.bones };
    for (const uuid of Object.keys(bindings)) {
      if (bindings[uuid] === id) {
        const g = uuidBones.get(uuid);
        if (g) return g;
      }
    }
    return undefined;
  }

  // 父/子/动画引用的 bone 解析：与「对象自身复用链」同样的三级回退
  // （会话表 → 节点 uuid 同名 → 持久化 idMap 反查）。
  //
  // 只查 this.boneNodes 是不够的：BB 插件重载后会话表清空，而 BL 端不感知
  // 重载（_sent_fps 仍在）继续发**增量**——增量只含变化对象，未变化的父
  // bone 不在 payload 里，也就不会被 applyBones 填回会话表。此时父引用
  // miss → addTo('root') → 整个层级被摘挂到 outliner 根，位置/旋转随父级
  // 丢失而错，且错误层级会被下一次 BB→BL 推送回灌 Blender（双向污染），
  // 直到 BL 重推全量才自愈（2026-08-13 修）。
  //
  // 命中回退时把节点补回会话表与 boneIds：后续查找走快路径，persist() 也能
  // 把绑定写回 idMap。boneNodes 只增不删（删除路径显式 delete），无竞态。
  private resolveBone(id: string, uuidBones: Map<string, Group>): Group | undefined {
    const cached = this.boneNodes[id];
    if (cached && uuidBones.get(cached.uuid) !== cached) {
      delete this.boneNodes[id];
      this.boneIds.delete(cached);
    }
    const hit = this.boneNodes[id] ?? uuidBones.get(id) ?? this.findBoneById(uuidBones, id);
    if (hit && !this.boneNodes[id]) {
      this.boneNodes[id] = hit;
      this.boneIds.set(hit, id);
    }
    return hit;
  }

  private findCubeById(uuidCubes: Map<string, Cube>, id: string): Cube | undefined {
    const bindings = { ...this.persistedTable().cubes, ...this.idMap.cubes };
    for (const uuid of Object.keys(bindings)) {
      if (bindings[uuid] === id) {
        const c = uuidCubes.get(uuid);
        if (c) return c;
      }
    }
    return undefined;
  }

  private resolveCube(id: string, uuidCubes: Map<string, Cube>): Cube | undefined {
    const cached = this.cubeNodes[id];
    if (cached && uuidCubes.get(cached.uuid) !== cached) {
      delete this.cubeNodes[id];
      this.cubeIds.delete(cached);
    }
    const hit = this.cubeNodes[id] ?? uuidCubes.get(id) ?? this.findCubeById(uuidCubes, id);
    if (hit && !this.cubeNodes[id]) {
      this.cubeNodes[id] = hit;
      this.cubeIds.set(hit, id);
    }
    return hit;
  }

  private resolveMesh(id: string, uuidMeshes: Map<string, Mesh>): Mesh | undefined {
    const cached = this.meshNodes[id];
    if (cached && uuidMeshes.get(cached.uuid) !== cached) {
      delete this.meshNodes[id];
      this.meshIds.delete(cached);
    }
    if (this.meshNodes[id]) return this.meshNodes[id];
    const bindings = { ...(this.persistedTable().meshes ?? {}), ...(this.idMap.meshes ?? {}) };
    const uuid = Object.keys(bindings).find((k) => bindings[k] === id);
    const hit = uuidMeshes.get(id) ?? (uuid ? uuidMeshes.get(uuid) : undefined);
    if (hit) {
      this.meshNodes[id] = hit;
      this.meshIds.set(hit, id);
    }
    return hit;
  }

  private findAnimById(id: string): Animation | undefined {
    // Animation 不在 Outliner 树里(AnimationItem.all 全量索引);测试/异常环境
    // 可能无 AnimationItem 全局,typeof 短路防御
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    const bindings = { ...this.persistedTable().anims, ...this.idMap.anims };
    for (const uuid of Object.keys(bindings)) {
      if (bindings[uuid] === id) {
        const anim = items.find((a) => a.uuid === uuid);
        if (anim) return anim;
      }
    }
    return undefined;
  }

  private ensureBedrock(): string {
    // 返回空串 = 就绪；否则返回给用户看的错误提示
    // 2026-08-16：不再要求 Format.id==='bedrock'。apply 用 Blockbench 通用
    // outliner API（new Group/Cube + addTo('root') + init），非 Bedrock 工程
    // （Generic 等）也能 apply——用户开启同步即可连接 BB，无需先切格式。
    // 仅要求 Outliner 就绪（有可遍历的 root 数组）。
    if (typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
      // 诊断信息带 Outliner 实际状态，便于远程定位（面板可见）
      return `Blockbench 工程未就绪（Outliner: ${typeof Outliner}, root: ${typeof (typeof Outliner === 'undefined' ? undefined : Outliner.root)}），请打开/新建一个工程后再同步`;
    }
    return '';
  }

  private clearAll(clearPersisted: boolean) {
    const nB = Object.keys(this.boneNodes).length;
    const nC = Object.keys(this.cubeNodes).length;
    dbg(`[BL→BB] clearAll 删除 b=${nB} c=${nC} clearPersisted=${clearPersisted}`);
    for (const id in this.cubeNodes) { this.cubeNodes[id]?.remove(); }
    for (const id in this.meshNodes) { this.meshNodes[id]?.remove(); }
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    for (const id in this.animNodes) { this.animNodes[id]?.remove(false, false); }
    this.boneNodes = {}; this.cubeNodes = {}; this.meshNodes = {}; this.animNodes = {};
    this.boneIds.clear(); this.cubeIds.clear(); this.meshIds.clear(); this.animIds.clear();
    this.animWarnings = [];
    // 仅真正切换 Blender 场景时作废持久化绑定(节点全删,残留会误导复用);
    // 重启后首次同步(lastPayload=null)保留,供 findXById 复用既有节点
    if (clearPersisted) {
      this.idMap = { cubes: {}, meshes: {}, bones: {}, anims: {} };
      if (this.sceneId) {
        try {
          const all = JSON.parse(globalThis.localStorage?.getItem(LS_KEY) ?? '{}');
          delete all[this.sceneId];
          globalThis.localStorage?.setItem(LS_KEY, JSON.stringify(all));
          this.persisted = null;
        } catch {
          // 存储不可用:跳过清理
        }
      }
    }
  }

  apply(payload: SyncPayload): SyncResult {
    this.animWarnings = [];
    const readyErr = this.ensureBedrock();
    const info = this.getProjectInfo();
    if (readyErr) {
      return {
        ok: false,
        error: readyErr,
        applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
        warnings: [],
        ...info,
      };
    }

    // P0 工程绑定校验：target_project_id 不匹配且未 force_rebind → 409 拒绝，
    // 绝不静默覆盖用户当前切到的另一个 Blockbench 标签页。
    if (!payload.force_rebind) {
      const mismatch = this.checkTargetProject(payload.target_project_id);
      if (mismatch) {
        return {
          ...mismatch,
          applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
          warnings: [],
        };
      }
    }

    // P0 超时幂等重试：同一 request_id 已在当前工程应用过 → 必须先于
    // base_revision 校验返回 200 duplicate:true，避免超时重试被误判 revision_stale。
    if (payload.request_id && this.recentRequests.has(payload.request_id)) {
      const cached = this.recentRequests.get(payload.request_id)!;
      dbg(`[BL→BB] 命中幂等请求缓存 request_id=${payload.request_id} rev=${cached.revision}`);
      this.clearExternalPose();
      return { ...cached, duplicate: true };
    }

    // P0 版本号校验：仅在同一 BB 会话内检查 base_revision，BB 插件重载/重启
    // 换了 session_id 后不误报 revision_stale。
    if (!payload.force_rebind
        && (!payload.target_session_id || payload.target_session_id === this.sessionId)
        && payload.base_revision !== undefined
        && payload.base_revision < this.revision) {
      return {
        ok: false,
        status: 409,
        code: 'revision_stale',
        error: `同步版本过期（base_revision=${payload.base_revision} < current=${this.revision}），请重新拉取或强制推送`,
        applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
        warnings: [],
        ...info,
      };
    }

    if (payload.centered_grid !== undefined && payload.centered_grid !== this.currentCenteredGrid()) {
      this.animWarnings.push(
        `坐标系居中设置不一致（Blender centered_grid=${payload.centered_grid}, Blockbench=${this.currentCenteredGrid()}），位置可能偏移 8px`,
      );
    }

    // 增量 payload（BL 推来带 deleted 字段）：只 upsert payload 内对象 + 删
    // deleted 显式列出的 id，不做差集删除——全量 diff 会把「本次未发送的未变化
    // 对象」当 removed 误删。与 importer 端 is_incremental 语义一致
    //（payload.deleted 存在即增量，缺失即全量）。
    const diff = payload.deleted !== undefined
      ? this.incrementalDiff(payload)
      : computeDiff(this.lastPayload, payload);
    dbg(`[BL→BB] apply ${payload.deleted !== undefined ? '增量' : '全量'} sceneChanged=${diff.sceneChanged} bones +${diff.bones.added.length}~${diff.bones.updated.length}-${diff.bones.removed.length} cubes +${diff.cubes.added.length}~${diff.cubes.updated.length}-${diff.cubes.removed.length} 内存表 b=${Object.keys(this.boneNodes).length} c=${Object.keys(this.cubeNodes).length}`);
    // 先恢复持久化绑定：重启后内存反查表为空，正向查找链靠 idMap 兜底
    this.loadIdMap(payload.scene_id);
    let uuidBones = this.indexUuidBones();
    let uuidCubes = this.indexUuidCubes();
    let uuidMeshes = this.indexUuidMeshes();
    const animationItems = () => typeof AnimationItem !== 'undefined'
      ? [...AnimationItem.all] as Animation[] : [];
    const allElements = () => [
      ...(typeof Cube !== 'undefined' && Array.isArray(Cube.all) ? [...Cube.all] : []),
      ...(typeof Mesh !== 'undefined' && Array.isArray(Mesh.all) ? [...Mesh.all] : []),
    ];
    const allGroups = () => (typeof Group !== 'undefined' && Array.isArray((Group as unknown as { all?: Group[] }).all)
      ? [...(Group as unknown as { all: Group[] }).all] : []);

    const hasAnimPayload = (payload.animations?.length ?? 0) > 0;
    const hasAnimDelete = (payload.deleted ?? []).some((id) =>
      this.animNodes[id] ?? this.findAnimById(id) ?? animationItems().find((a) => a.uuid === id));
    const totalDiffOps = diff.bones.added.length + diff.bones.updated.length + diff.bones.removed.length
      + diff.cubes.added.length + diff.cubes.updated.length + diff.cubes.removed.length
      + diff.meshes.added.length + diff.meshes.updated.length + diff.meshes.removed.length
      + (hasAnimPayload || hasAnimDelete
        ? diff.animations.added.length + diff.animations.updated.length + diff.animations.removed.length
        : 0);

    // 完全无变化（幂等重放全量包 / 空增量）：不记空 Undo 步、不重建 Canvas。
    if (totalDiffOps === 0 && !(diff.sceneChanged && payload.deleted === undefined)) {
      this.clearExternalPose();
      const noopResult: SyncResult = {
        ok: true,
        applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
        warnings: [...this.animWarnings],
        ...this.getProjectInfo(),
      };
      this.rememberRequest(payload.request_id, noopResult);
      return noopResult;
    }

    const buildUndoAspects = () => ({
      outliner: true,
      elements: allElements(),
      groups: allGroups(),
      selection: true,
      animations: animationItems(),
    });
    Undo.initEdit(buildUndoAspects());
    try {
      let sceneCleared = false;
      if (diff.sceneChanged && payload.deleted === undefined) {
        // 真正的场景切换才作废持久化绑定;lastPayload=null(首次/重启后)保留
        const sceneSwitched = this.lastPayload !== null && this.lastPayload.scene_id !== payload.scene_id;
        this.clearAll(sceneSwitched);
        sceneCleared = true;
        uuidBones = this.indexUuidBones();
        uuidCubes = this.indexUuidCubes();
        uuidMeshes = this.indexUuidMeshes();
      }
      const boneStats = this.applyBones(payload, diff, uuidBones);
      const cubeStats = this.applyCubes(diff, uuidCubes, uuidBones);
      const meshStats = this.applyMeshes(diff, uuidMeshes, uuidBones);
      let animsMutated = 0;
      if (hasAnimPayload || hasAnimDelete) {
        animsMutated = this.applyAnimations(diff, uuidBones);
      }
      if (payload.deleted !== undefined && this.lastPayload?.scene_id === payload.scene_id) {
        const deleted = new Set(payload.deleted);
        const merge = <T extends { id: string }>(old: T[], incoming: T[]): T[] => {
          const byId = new Map(old.filter((x) => !deleted.has(x.id)).map((x) => [x.id, x]));
          for (const item of incoming) byId.set(item.id, item);
          return [...byId.values()];
        };
        this.lastPayload = { ...payload,
          bones: merge(this.lastPayload.bones, payload.bones),
          cubes: merge(this.lastPayload.cubes, payload.cubes),
          meshes: merge(this.lastPayload.meshes ?? [], payload.meshes ?? []),
          animations: merge(this.lastPayload.animations ?? [], payload.animations ?? []) };
      } else {
        this.lastPayload = payload;
      }
      // Include newly created elements, groups and animations in the redo snapshot as well.
      Undo.finishEdit('BlockBlend sync', buildUndoAspects());
      const hadExternalPose = this.externalPose !== null;
      this.externalPose = null;

      // 渲染刷新：
      // 1) 仅少量 cube/mesh 变化（无 bone/删除/切场景）→ 走定向 Canvas.updateView，
      //    千盒模型编辑 1 个 cube 无需全场景重建；
      // 2) bone 变化/删除/全量 → 先 Canvas.updateAllBones() 更新骨骼矩阵与 fix_position/
      //    fix_rotation，再 Canvas.updateAll() 更新子元素相对父 origin 的位置与几何；
      // 3) 显式 Canvas.updateVisibility() 确保 H 键隐藏/显示同步到 Three.js mesh.visible；
      // 4) Transformer.updateSelection() 跟随更新 3D gizmo，不残留在旧坐标；
      // 5) 动画模式下在几何更新之后再 Animator.preview()，避免 rest 盖住动画（含删动画复位）。
      const geomMutated = boneStats.mutated + cubeStats.mutated + meshStats.mutated;
      const removals = boneStats.removed + cubeStats.removed + meshStats.removed;
      const touchedElements: OutlinerElement[] = [...cubeStats.touched, ...meshStats.touched];
      if (geomMutated > 0 || sceneCleared) {
        const canTargetView = boneStats.mutated === 0 && removals === 0 && !sceneCleared
          && touchedElements.length > 0
          && typeof Canvas !== 'undefined'
          && typeof Canvas.updateView === 'function';
        if (canTargetView) {
          Canvas.updateView({
            elements: touchedElements,
            element_aspects: {
              transform: true,
              geometry: true,
              faces: cubeStats.facesChanged || meshStats.mutated > 0,
              uv: cubeStats.facesChanged || meshStats.mutated > 0,
              visibility: true,
            },
          });
          if (typeof (Canvas as unknown as { updateVisibility?: () => void }).updateVisibility === 'function') {
            (Canvas as unknown as { updateVisibility: () => void }).updateVisibility();
          }
        } else if (typeof Canvas !== 'undefined') {
          if (typeof (Canvas as unknown as { updateAllBones?: () => void }).updateAllBones === 'function') {
            (Canvas as unknown as { updateAllBones: () => void }).updateAllBones();
          }
          if (typeof Canvas.updateAll === 'function') {
            Canvas.updateAll();
          }
          if (typeof (Canvas as unknown as { updateVisibility?: () => void }).updateVisibility === 'function') {
            (Canvas as unknown as { updateVisibility: () => void }).updateVisibility();
          }
        }
        if (typeof Transformer !== 'undefined'
            && typeof (Transformer as unknown as { updateSelection?: () => void }).updateSelection === 'function') {
          (Transformer as unknown as { updateSelection: () => void }).updateSelection();
        }
      }

      const animate = (typeof Animator !== 'undefined' && Animator.open)
        || (typeof Modes !== 'undefined' && Modes && typeof Modes === 'object'
          && 'animate' in Modes && Boolean(Modes.animate));
      if ((hadExternalPose || hasAnimPayload || hasAnimDelete || animsMutated > 0 || (geomMutated > 0 && animate))
        && animate && typeof Animator !== 'undefined') {
        if (typeof Animator.preview === 'function') {
          Animator.preview();
        } else if (typeof (Animator as unknown as { showDefaultPose?: () => void }).showDefaultPose === 'function') {
          (Animator as unknown as { showDefaultPose: () => void }).showDefaultPose();
        }
      }

      // 绑定建立/变更后落盘，下次会话(重启后)按 Blender id 复用同一批节点
      this.persist();
      this.revision += 1;
      const result: SyncResult = {
        ok: true,
        applied: {
          bones: diff.bones.added.length + diff.bones.updated.length,
          cubes: diff.cubes.added.length + diff.cubes.updated.length,
          meshes: diff.meshes.added.length + diff.meshes.updated.length,
          animations: diff.animations.added.length + diff.animations.updated.length,
        },
        warnings: [...this.animWarnings],
        ...this.getProjectInfo(),
      };
      this.rememberRequest(payload.request_id, result);
      return result;
    } catch (e) {
      Undo.cancelEdit();
      // 完整堆栈进 BB DevTools console，便于远程定位（面板只显示 message）
      console.error('[blockblend] apply error:', e);
      const msg = e instanceof Error ? e.message : String(e);
      return {
        ok: false,
        error: msg,
        applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
        warnings: [],
        ...this.getProjectInfo(),
      };
    }
  }

  // 增量 payload → diff：payload 内对象全部视为 added（applyBones/applyCubes
  // 内部有复用链，已有节点会走更新路径，不重复创建），deleted 显式删除。
  // 关键：不推断 removed——增量 payload 只含变化对象，差集推断会把
  // 「上次全量有、本次增量没发」的未变化对象误删。
  private incrementalDiff(payload: SyncPayload): Diff {
    const removed = [...(payload.deleted ?? [])];
    return {
      sceneChanged: this.lastPayload !== null && this.lastPayload.scene_id !== payload.scene_id,
      bones: { added: payload.bones, removed, updated: [] },
      cubes: { added: payload.cubes, removed, updated: [] },
      meshes: { added: payload.meshes ?? [], removed, updated: [] },
      animations: { added: payload.animations ?? [], removed, updated: [] },
    };
  }

  // 全树索引：payload id == 节点 uuid 时复用既有节点（BB 原生工程 / 插件
  // 重启后内存表为空）。查找顺序：本会话表 → uuid 索引 → 新建。
  // 优先用 outlinerNodes()（安全取 Project.groups + Project.elements 扁平
  // 列表，含嵌套），单遍过滤即可覆盖所有层级；回退 root 树遍历。
  private indexUuidBones(): Map<string, Group> {
    const m = new Map<string, Group>();
    const collect = (node: OutlinerNode) => {
      if (node.type === 'group') {
        m.set(node.uuid, node as Group);
        if ((node as Group).children?.length) {
          for (const c of (node as Group).children ?? []) collect(c);
        }
      } else if (node.type === 'cube' && (node as Cube).children?.length) {
        for (const c of (node as Cube).children ?? []) collect(c);
      }
    };
    if (typeof Outliner === 'undefined') return m;
    const nodes = this.outlinerNodes();
    if (nodes) {
      for (const n of nodes) collect(n);
      return m;
    }
    for (const n of Outliner.root ?? []) collect(n);
    return m;
  }

  private indexUuidCubes(): Map<string, Cube> {
    const m = new Map<string, Cube>();
    const collect = (node: OutlinerNode) => {
      if (node.type === 'cube') {
        m.set(node.uuid, node as Cube);
        if ((node as Cube).children?.length) {
          for (const c of (node as Cube).children ?? []) collect(c);
        }
      } else if (node.type === 'group' && (node as Group).children?.length) {
        for (const c of (node as Group).children ?? []) collect(c);
      }
    };
    if (typeof Outliner === 'undefined') return m;
    const nodes = this.outlinerNodes();
    if (nodes) {
      for (const n of nodes) collect(n);
      return m;
    }
    for (const n of Outliner.root ?? []) collect(n);
    return m;
  }

  private indexUuidMeshes(): Map<string, Mesh> {
    const result = new Map<string, Mesh>();
    const collect = (node: OutlinerNode) => {
      if (node.type === 'mesh') result.set(node.uuid, node as Mesh);
      for (const child of ((node as Group).children ?? [])) collect(child);
    };
    for (const node of Outliner.root ?? []) collect(node);
    return result;
  }

  private resolveMeshFaceTexture(
    ref: string | null | undefined,
    textures: Texture[],
    existingTexture?: string | false | null,
  ): string | false {
    if (!ref) return false;
    const match = textures.find((t) => t.uuid === ref) ?? textures.find((t) => t.name === ref);
    if (match) return match.uuid;
    const msg = `纹理 ${ref} 在当前工程中不存在，已保留原有纹理`;
    if (!this.animWarnings.includes(msg)) this.animWarnings.push(msg);
    return typeof existingTexture === 'string' && existingTexture ? existingTexture : false;
  }

  private applyMeshes(
    diff: Diff,
    byUuid: Map<string, Mesh>,
    bones: Map<string, Group>,
  ): { mutated: number; removed: number; touched: Mesh[] } {
    let mutated = 0;
    let removed = 0;
    const touched: Mesh[] = [];
    if (diff.meshes.added.length + diff.meshes.updated.length
        && (Format?.id === 'bedrock' || Format?.id === 'bedrock_old')
        && !Format.meshes) {
      throw new Error('基岩版 Mesh 同步需要先在 Blockbench 安装并启用 MesHY 插件');
    }
    const textures = typeof Project !== 'undefined' ? (Project.textures ?? []) : [];
    for (const id of diff.meshes.removed) {
      const mesh = this.resolveMesh(id, byUuid);
      if (mesh) {
        mesh.remove();
        this.meshIds.delete(mesh);
        byUuid.delete(mesh.uuid);
        mutated++;
        removed++;
      }
      delete this.meshNodes[id];
    }
    for (const item of [...diff.meshes.added, ...diff.meshes.updated]) {
      let mesh = this.resolveMesh(item.id, byUuid);
      if (!mesh) {
        if (typeof Mesh === 'undefined' || typeof MeshFace === 'undefined') {
          throw new Error('当前 Blockbench 格式不支持 Mesh 元素');
        }
        mesh = new Mesh({ name: item.name, vertices: {}, origin: [...item.pivot],
          rotation: [...item.rotation] });
        mesh.addTo(this.resolveBone(item.bone, bones) ?? 'root', 0);
        mesh.init();
        byUuid.set(mesh.uuid, mesh);
      }
      mesh.extend({ name: item.name, origin: [...item.pivot],
        rotation: [...item.rotation], visibility: item.visibility !== false,
        shading: item.shading ?? 'flat' });
      const oldFaces = mesh.faces ?? {};
      const nextVertices = Object.fromEntries(
        Object.entries(item.vertices).map(([k, v]) => [k, [v[0], v[1], v[2]] as [number, number, number]]),
      );
      const nextFaces = Object.fromEntries(
        Object.entries(item.faces).map(([k, f]) => {
          const prevTex = (oldFaces as Record<string, { texture?: string | false | null }>)[k]?.texture;
          const deepUv = Object.fromEntries(
            Object.entries(f.uv ?? {}).map(([vk, uv]) => [vk, [uv[0], uv[1]] as [number, number]]),
          );
          return [k, new MeshFace(mesh!, {
            vertices: [...f.vertices],
            uv: deepUv,
            texture: this.resolveMeshFaceTexture(f.texture, textures, prevTex),
          })];
        }),
      );
      const nextSeams = { ...(item.seams ?? {}) };
      // 原地更新 _static.properties 容器，兼容只读 getter 并保持引用稳定
      if (mesh.vertices && typeof mesh.vertices === 'object') {
        for (const k of Object.keys(mesh.vertices)) delete mesh.vertices[k];
        Object.assign(mesh.vertices, nextVertices);
      } else {
        mesh.vertices = nextVertices;
      }
      if (mesh.faces && typeof mesh.faces === 'object') {
        for (const k of Object.keys(mesh.faces)) delete mesh.faces[k];
        Object.assign(mesh.faces, nextFaces);
      } else {
        mesh.faces = nextFaces;
      }
      if (mesh.seams && typeof mesh.seams === 'object') {
        for (const k of Object.keys(mesh.seams)) delete (mesh.seams as Record<string, unknown>)[k];
        Object.assign(mesh.seams, nextSeams);
      } else {
        mesh.seams = nextSeams;
      }
      // 清理失效的 mesh_selection 顶点/面键，避免 BB 选区渲染访问已删顶点抛错
      const meshSel = typeof Project !== 'undefined'
        ? (Project as unknown as { mesh_selection?: Record<string, { vertices?: string[]; faces?: string[]; edges?: string[][] }> }).mesh_selection?.[mesh.uuid]
        : undefined;
      if (meshSel) {
        if (Array.isArray(meshSel.vertices)) {
          meshSel.vertices = meshSel.vertices.filter((vk) => vk in nextVertices);
        }
        if (Array.isArray(meshSel.faces)) {
          meshSel.faces = meshSel.faces.filter((fk) => fk in nextFaces);
        }
        if (Array.isArray(meshSel.edges)) {
          meshSel.edges = meshSel.edges.filter((edge) =>
            Array.isArray(edge) && edge.every((vk) => vk in nextVertices));
        }
      }
      const parent = this.resolveBone(item.bone, bones) ?? 'root';
      if (mesh.parent !== parent) mesh.addTo(parent, 0);
      this.meshNodes[item.id] = mesh;
      this.meshIds.set(mesh, item.id);
      touched.push(mesh);
      mutated++;
    }
    return { mutated, removed, touched };
  }

  private rootGroup(): Group | undefined { return this.boneNodes[ROOT_ID]; }

  // 扁平全量节点列表，**不直接访问 Outliner.nodes**：真实 Blockbench 里
  // Outliner.nodes 是 getter = `Project.groups.concat(Project.elements)`，
  // 非 Bedrock 工程（free/Generic/Image 等）下 Project.groups/elements 可能
  // 不是数组 → getter 内 undefined.concat 抛 "reading 'concat'" → 整个 apply
  // 变 HTTP 500（2026-08-16 实测，放宽格式门禁后暴露）。这里安全取值：
  // 两个属性都是数组才用扁平列表；否则返回 null，调用方回退 Outliner.root
  // 树遍历（collect 递归 children，覆盖全部层级，与 Bedrock 行为一致）。
  private outlinerNodes(): OutlinerNode[] | null {
    if (typeof Project !== 'undefined'
        && Array.isArray((Project as any).groups)
        && Array.isArray((Project as any).elements)) {
      return [...(Project as any).groups, ...(Project as any).elements];
    }
    return null;
  }

  private applyBones(
    payload: SyncPayload,
    diff: Diff,
    uuidBones: Map<string, Group>,
  ): { mutated: number; removed: number } {
    const byId: Record<string, BonePayload> = {};
    for (const b of payload.bones) byId[b.id] = b;
    // 调试限制模式（只同步前 N 个 cube）：对方全量 payload 不含全部对象，
    // diff 会把未同步对象当 removed → 跳过一次删除（下轮全量恢复）。
    const limited = maxCubes() !== null;
    let mutated = 0;
    let removed = 0;
    for (const id of diff.bones.removed) {
      if (limited) {
        dbg(`[BL→BB] 调试限制：跳过 bone 删除 ${id}`);
        continue;
      }
      const g = id !== ROOT_ID ? this.resolveBone(id, uuidBones) : undefined;
      if (g) {
        // remove(false)：不连带删除 children（cube 可能还在 payload 里重挂
        // 到其他 bone/根；连带删掉后 updateCube 需重建，浪费且易丢失）
        for (const child of [...g.children]) {
          if (child.type === 'locator') child.remove();
        }
        g.remove(false);
        this.boneIds.delete(g);
        uuidBones.delete(g.uuid);
        mutated++;
        removed++;
      }
      delete this.boneNodes[id];
    }
    const ordered = this.topoOrder([...diff.bones.added, ...diff.bones.updated], byId);
    let reused = 0, created = 0;
    for (const b of ordered) {
      if (b.id === ROOT_ID) continue;
      const visible = b.visibility !== false;
      let g = this.resolveBone(b.id, uuidBones);
      if (!g) {
        created++;
        mutated++;
        g = new Group({
          name: b.name,
          visibility: visible,
          origin: [...b.pivot] as [number, number, number],
          rotation: [...b.rotation] as [number, number, number],
        });
        const parent = b.parent ? this.resolveBone(b.parent, uuidBones) : this.rootGroup();
        // parent 可能为 undefined（顶层 bone 无父 Group）：显式 'root' 走 BB 标准路径
        g.addTo(parent ?? 'root', 0);
        g.init();
        uuidBones.set(g.uuid, g);
        dbg(`[BL→BB] 新建 bone ${b.name}(${b.id}) pivot=${fmt(b.pivot)} rot=${fmt(b.rotation)} parent=${b.parent ?? 'root'}`);
      } else {
        reused++;
        const want = b.parent ? this.resolveBone(b.parent, uuidBones) : this.rootGroup();
        const target = want ?? 'root';
        const changed = g.name !== b.name
          || (g.visibility !== false) !== visible
          || !vec3Equal(g.origin, b.pivot)
          || !vec3Equal(g.rotation, b.rotation)
          || g.parent !== target;
        if (changed) {
          // 优先走 Group.extend()（Blockbench Property.merge 原地替换向量，保留 Vue 响应性）
          if (typeof (g as unknown as { extend?: (d: Record<string, unknown>) => unknown }).extend === 'function') {
            (g as unknown as { extend: (d: Record<string, unknown>) => unknown }).extend({
              name: b.name,
              origin: [...b.pivot] as [number, number, number],
              rotation: [...b.rotation] as [number, number, number],
            });
          } else {
            g.name = b.name;
            g.origin = [...b.pivot] as [number, number, number];
            g.rotation = [...b.rotation] as [number, number, number];
          }
          // 无条件校正挂载（同 updateCube）：换父必须重挂，否则 BB 端
          // Group 留在旧父下，位置+层级都错。
          g.visibility = visible;
          if (g.parent !== target) g.addTo(target, 0);
          mutated++;
        }
        dbg(`[BL→BB] 复用 bone ${b.name}(${b.id}) pivot=${fmt(b.pivot)} rot=${fmt(b.rotation)} parent=${b.parent ?? 'root'}`);
      }
      if (b.locators && typeof Locator !== 'undefined') {
        const previous = new Map(g.children.filter(n => n.type === 'locator').map(n => [n.uuid, n as Locator]));
        for (const loc of b.locators) {
          const props = {name: loc.name, position: [...loc.position], from: loc.position,
            rotation: [...loc.rotation], ignore_inherited_scale: !!loc.ignore_inherited_scale};
          const existing = previous.get(loc.id);
          if (existing) {
            existing.extend(props);
            previous.delete(loc.id);
          } else {
            new Locator(props, loc.id).addTo(g).init();
          }
        }
        for (const stale of previous.values()) stale.remove();
        if (b.locators.length || previous.size) mutated++;
      }
      this.boneNodes[b.id] = g;
      this.boneIds.set(g, b.id);
    }
    dbg(`[BL→BB] applyBones 复用=${reused} 新建=${created} 变更=${mutated}`);
    return { mutated, removed };
  }

  private topoOrder(bones: BonePayload[], byId: Record<string, BonePayload>): BonePayload[] {
    const visited = new Set<string>();
    const out: BonePayload[] = [];
    const visit = (b: BonePayload) => {
      if (visited.has(b.id)) return;
      visited.add(b.id);
      if (b.parent && byId[b.parent]) visit(byId[b.parent]);
      out.push(b);
    };
    for (const b of bones) visit(b);
    return out;
  }

  private applyCubes(
    diff: Diff,
    uuidCubes: Map<string, Cube>,
    uuidBones: Map<string, Group>,
  ): { mutated: number; removed: number; facesChanged: boolean; touched: Cube[] } {
    const limited = maxCubes() !== null;
    let mutated = 0;
    let removed = 0;
    let facesChanged = false;
    const touched: Cube[] = [];
    for (const id of diff.cubes.removed) {
      if (limited) {
        dbg(`[BL→BB] 调试限制：跳过 cube 删除 ${id}`);
        continue;
      }
      const cube = this.resolveCube(id, uuidCubes);
      if (cube) {
        cube.remove();
        this.cubeIds.delete(cube);
        uuidCubes.delete(cube.uuid);
        mutated++;
        removed++;
      }
      delete this.cubeNodes[id];
    }
    for (const c of diff.cubes.added) {
      const r = this.addCube(c, uuidCubes, uuidBones);
      if (r.mutated) { mutated++; touched.push(r.cube); }
      if (r.facesChanged) facesChanged = true;
    }
    for (const c of diff.cubes.updated) {
      const r = this.updateCube(c, uuidCubes, uuidBones);
      if (r.mutated) { mutated++; touched.push(r.cube); }
      if (r.facesChanged) facesChanged = true;
    }
    dbg(`[BL→BB] applyCubes 完成（+${diff.cubes.added.length} ~${diff.cubes.updated.length} -${diff.cubes.removed.length} 变更=${mutated}）内存表 c=${Object.keys(this.cubeNodes).length}`);
    return { mutated, removed, facesChanged, touched };
  }

  private applyAnimations(diff: Diff, uuidBones: Map<string, Group>): number {
    const items = () => (typeof AnimationItem !== 'undefined' ? AnimationItem.all : []);
    const prevSelected = (typeof Animation !== 'undefined' && (Animation as unknown as { selected?: Animation | null }).selected)
      ? (Animation as unknown as { selected: Animation }).selected
      : null;
    let mutated = 0;
    const touched: Animation[] = [];
    for (const id of diff.animations.removed) {
      const all = items();
      const cached = this.animNodes[id];
      const anim = (cached && all.includes(cached) ? cached : undefined)
        ?? this.findAnimById(id)
        ?? all.find((a) => a.uuid === id);
      if (anim) {
        anim.remove(false, false);
        this.animIds.delete(anim);
        mutated++;
      }
      delete this.animNodes[id];
    }
    for (const a of diff.animations.added) {
      touched.push(this.addAnimation(a, uuidBones));
      mutated++;
    }
    for (const a of diff.animations.updated) {
      touched.push(this.updateAnimation(a, uuidBones));
      mutated++;
    }

    // 保留用户当前选中的动画，不因为批量推送多条动画而把时间轴劫持到最后一条。
    const remaining = items();
    const prevStillExists = prevSelected !== null && remaining.includes(prevSelected);
    const targetSelected = prevStillExists
      ? prevSelected
      : (touched[0] ?? remaining[0] ?? null);

    if (targetSelected) {
      const currentSelected = typeof Animation !== 'undefined'
        ? (Animation as unknown as { selected?: Animation | null }).selected
        : null;
      const shouldActivate = currentSelected !== targetSelected || touched.includes(targetSelected);
      if (shouldActivate) {
        if (typeof targetSelected.select === 'function') targetSelected.select();
        this.syncTimelineAnimators(targetSelected);
      }
      const timeline = (globalThis as any).Timeline;
      if (timeline?.vue?._data) {
        timeline.vue._data.animation_length = targetSelected.length;
      }
    }
    return mutated;
  }

  private syncTimelineAnimators(anim: Animation): void {
    const table = anim.animators ?? {};
    for (const id of Object.keys(table)) {
      const at = table[id];
      if (!at || typeof at !== 'object') continue;
      let n = 0;
      if ('keyframes' in at && Array.isArray(at.keyframes)) n = at.keyframes.length;
      else {
        if ('rotation' in at && Array.isArray(at.rotation)) n += at.rotation.length;
        if ('position' in at && Array.isArray(at.position)) n += at.position.length;
        if ('scale' in at && Array.isArray(at.scale)) n += at.scale.length;
      }
      if (n && 'addToTimeline' in at && typeof at.addToTimeline === 'function') {
        at.addToTimeline();
      }
    }
  }

  private addAnimation(a: AnimationPayload, uuidBones: Map<string, Group>): Animation {
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    const cached = this.animNodes[a.id];
    const existing = (cached && items.includes(cached) ? cached : undefined)
      ?? this.findAnimById(a.id)
      ?? items.find((x) => x.uuid === a.id);
    if (existing) {
      this.animNodes[a.id] = existing;
      this.animIds.set(existing, a.id);
      return this.updateAnimation(a, uuidBones);
    }
    const snapping = Number.isFinite(a.fps) && a.fps > 0 ? Math.round(a.fps) : 24;
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop, snapping });
    this.applyAnimFields(anim, a);
    anim.add(false);
    this.animNodes[a.id] = anim;
    this.animIds.set(anim, a.id);
    this.fillAnimation(anim, a, uuidBones);
    this.applyAnimationLength(anim, a.length);
    return anim;
  }

  /** S3：动画级 Molang 字段（anim_time_update/blend_weight/start_delay/
   *  loop_delay）——载荷里有才写；旧 BL 载荷缺省时不动 BB 既有值
   *  （否则每次 BL 编辑整条重建会把 BB 手工 Molang 字段清掉）。 */
  private applyAnimFields(anim: Animation, a: AnimationPayload): void {
    const extra: Record<string, string> = {};
    if (a.anim_time_update) extra.anim_time_update = a.anim_time_update;
    if (a.blend_weight) extra.blend_weight = a.blend_weight;
    if (a.start_delay) extra.start_delay = a.start_delay;
    if (a.loop_delay) extra.loop_delay = a.loop_delay;
    if (Object.keys(extra).length) anim.extend(extra);
  }

  private updateAnimation(a: AnimationPayload, uuidBones: Map<string, Group>): Animation {
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    const cached = this.animNodes[a.id];
    const anim = cached && items.includes(cached) ? cached : undefined;
    if (!anim) return this.addAnimation(a, uuidBones);
    for (const uuid of Object.keys(anim.animators)) anim.removeAnimator(uuid);
    const snapping = Number.isFinite(a.fps) && a.fps > 0 ? Math.round(a.fps) : 24;
    anim.extend({ name: a.name, length: a.length, loop: a.loop, snapping });
    this.applyAnimFields(anim, a);
    this.fillAnimation(anim, a, uuidBones);
    this.applyAnimationLength(anim, a.length);
    return anim;
  }

  private fillAnimation(anim: Animation, a: AnimationPayload, uuidBones: Map<string, Group>) {
    for (const boneId of Object.keys(a.bones)) {
      const group = this.resolveBone(boneId, uuidBones);
      if (!group) {
        this.animWarnings.push(`动画 ${a.name}: bone ${boneId} 不存在,跳过通道`);
        continue;
      }
      const animator = anim.getBoneAnimator(group);
      if (!animator) continue;
      const ch = a.bones[boneId];
      this.addChannel(animator, 'rotation', ch.rotation);
      this.addChannel(animator, 'position', ch.position);
      this.addChannel(animator, 'scale', ch.scale);
    }
  }

  // BB 源码：addKeyframe 若 this[channel] 未初始化则静默 return；
  // Animation.add(false) 不 select；select 后必须 addToTimeline 关键帧才上时间轴；
  // Modes.animate 时 Animator.preview() 才显示。
  private addChannel(animator: BoneAnimator, channel: string, kfs: KeyframePayload[]) {
    if (channel === 'rotation' || channel === 'position' || channel === 'scale') {
      if (!Array.isArray(animator[channel])) animator[channel] = [];
    }
    const sorted = [...kfs].sort((a, b) => a.time - b.time);
    for (const k of sorted) {
      if (k.expr) {
        // S3：表达式帧——原样透传（BL 不求值、不数值化）。数值轴保留 BB
        // 存储形态（字符串/数值），BB MolangParser 原生求值。
        animator.addKeyframe({
          channel,
          time: k.time,
          data_points: [{ x: k.expr.x, y: k.expr.y, z: k.expr.z }],
          interpolation: k.interpolation,
        });
        continue;
      }
      const pre = k.value ?? [0, 0, 0];
      // S2：2dp（pre≠post，BB 出入值对）→ 双 data point；普通帧单 dp
      const data_points = k.post
        ? [
            { x: pre[0], y: pre[1], z: pre[2] },
            { x: k.post[0], y: k.post[1], z: k.post[2] },
          ]
        : [{ x: pre[0], y: pre[1], z: pre[2] }];
      animator.addKeyframe({
        channel,
        time: k.time,
        data_points,
        interpolation: k.interpolation,
      });
    }
  }

  private applyAnimationLength(anim: Animation, length: number): void {
    if (typeof anim.setLength === 'function') anim.setLength(length);
    // Blockbench's setter clamps to the last keyframe. Blender's explicit end
    // can be earlier: preserve that duration without deleting authored keys.
    anim.length = length;
  }

  private allowPerFaceUv(): boolean {
    return typeof Format === 'undefined' || (Format as unknown as { per_face_uv?: boolean })?.per_face_uv !== false;
  }

  private addCube(
    c: CubePayload,
    uuidCubes: Map<string, Cube>,
    uuidBones: Map<string, Group>,
  ): { cube: Cube; mutated: boolean; facesChanged: boolean } {
    const existing = this.resolveCube(c.id, uuidCubes);
    if (existing) {
      // BB 原生 cube（id == uuid）→ 复用并走更新路径，不复制
      this.cubeNodes[c.id] = existing;
      this.cubeIds.set(existing, c.id);
      return this.updateCube(c, uuidCubes, uuidBones);
    }
    const to: [number, number, number] = [
      c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2],
    ];
    const hasExplicitUv = Boolean(c.uv);
    const cube = new Cube({
      name: c.name,
      from: [...c.origin] as [number, number, number],
      to,
      origin: [...c.pivot] as [number, number, number],
      rotation: [...c.rotation] as [number, number, number],
      inflate: c.inflate ?? 0,
      ...(c.mirror !== undefined ? { mirror_uv: c.mirror === true } : {}),
      // 显式 per-face UV：关闭 autouv 与 box_uv（否则 Bedrock 默认 Project.box_uv=true
      // 下 Cube.updateUV 会用十字布局覆盖 face.uv，视口渲染与 payload 不一致）。
      ...(hasExplicitUv ? { autouv: 0, ...(this.allowPerFaceUv() ? { box_uv: false } : {}) } : {}),
      // visibility 可选（旧端不发）→ 缺失按可见处理，不能当 false
      visibility: c.visibility !== false,
    });
    const parent = this.resolveBone(c.bone, uuidBones) ?? this.rootGroup();
    cube.addTo(parent ?? 'root', 0);
    cube.init();
    uuidCubes.set(cube.uuid, cube);
    this.cubeNodes[c.id] = cube;
    this.cubeIds.set(cube, c.id);
    const facesChanged = this.applyCubeFaces(cube, c);
    dbg(`[BL→BB] 新建 cube ${c.name}(${c.id}) origin=${fmt(c.origin)} size=${fmt(c.size)} pivot=${fmt(c.pivot)} rot=${fmt(c.rotation)} bone=${c.bone}`);
    return { cube, mutated: true, facesChanged };
  }

  private updateCube(
    c: CubePayload,
    uuidCubes: Map<string, Cube>,
    uuidBones: Map<string, Group>,
  ): { cube: Cube; mutated: boolean; facesChanged: boolean } {
    const cube = this.resolveCube(c.id, uuidCubes);
    if (!cube) return this.addCube(c, uuidCubes, uuidBones);
    const to: [number, number, number] = [
      c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2],
    ];
    const want = this.resolveBone(c.bone, uuidBones);
    // 目标 bone 不存在（已删/bb_root 从不建 Group）→ 挂到 outliner 根。
    // 无条件校正挂载：bone 删除后 cube 可能被连带脱离 Outliner，必须恢复
    const target = want ?? 'root';
    const vis = c.visibility !== false;
    const inflate = c.inflate ?? 0;
    const stretch = (cube as unknown as { stretch?: number[] }).stretch;
    const needsStretchReset = Array.isArray(stretch) && !vec3Equal(stretch, [1, 1, 1]);
    const mirrorChanged = c.mirror !== undefined && Boolean((cube as Cube).mirror_uv) !== (c.mirror === true);
    const geomOrPropsChanged = cube.name !== c.name
      || !vec3Equal(cube.from, c.origin)
      || !vec3Equal(cube.to, to)
      || !vec3Equal(cube.origin, c.pivot)
      || !vec3Equal(cube.rotation, c.rotation)
      || Math.abs((cube.inflate ?? 0) - inflate) > 1e-9
      || (cube.visibility !== false) !== vis
      || mirrorChanged
      || needsStretchReset
      || cube.parent !== target;

    if (geomOrPropsChanged) {
      // 用 extend() 批量应用属性，这是 Blockbench 内部标准更新路径，
      // 会触发几何重算；直接逐个赋值 cube.from=... 只改数据不刷新 mesh。
      cube.extend({
        name: c.name,
        from: [...c.origin] as [number, number, number],
        to,
        origin: [...c.pivot] as [number, number, number],
        rotation: [...c.rotation] as [number, number, number],
        inflate,
        visibility: vis,
        ...(c.mirror !== undefined ? { mirror_uv: c.mirror === true } : {}),
        // stretch 必须显式重置为 1：协议 CubePayload 没有 stretch 字段（BL 端
        // origin/size 已是 BB 烘焙 stretch 后的显示盒）。不重置的话，BB 原有
        // stretch=[2,1,1] 的 cube 每经过一轮 BL→BB 往返，adjustFromAndToFor
        // 就再套一遍 stretch → 该轴尺寸持续翻倍发散（2026-08-13 审计发现）。
        stretch: [1, 1, 1],
      });
      if (cube.parent !== target) cube.addTo(target, 0);
    }
    const facesChanged = this.applyCubeFaces(cube, c);
    dbg(`[BL→BB] 更新 cube ${c.name}(${c.id}) origin=${fmt(c.origin)} size=${fmt(c.size)} pivot=${fmt(c.pivot)} rot=${fmt(c.rotation)} bone=${c.bone}`);
    return { cube, mutated: geomOrPropsChanged || facesChanged, facesChanged };
  }

  // 把 payload 的 UV / 纹理应用到 cube 六面（addCube 新建分支与 updateCube
  // 更新分支都调用）。返回 true 表示面数据被实际写入（需要刷新 Canvas faces/uv）。
  private applyCubeFaces(cube: Cube, c: CubePayload): boolean {
    if (!c.uv) { this.appliedFaces.set(cube, null); return false; }
    const sig = this.facePayloadSig(c);
    if (this.appliedFaces.get(cube) === sig) {
      dbg(`[BL→BB] cube ${c.name}(${c.id}) 面载荷未变（几何-only），跳过面数据`);
      return false;
    }
    // 显式 UV 真有变化时确保 autouv=0；若处于 box_uv 模式且格式支持 per-face UV，
    // 关闭 box_uv 避免 updateUV 用十字布局把显式 per-face UV 覆盖掉。
    const uvModePatch: Record<string, unknown> = {};
    if ((cube as unknown as { autouv?: number }).autouv !== 0) uvModePatch.autouv = 0;
    if ((cube as unknown as { box_uv?: boolean }).box_uv === true && this.allowPerFaceUv()) {
      uvModePatch.box_uv = false;
    }
    if (Object.keys(uvModePatch).length) {
      cube.extend(uvModePatch);
    }
    // Blender 只能发材质**名**（位图不过协议），按 name 在当前工程里找同名
    // 纹理；Project 在测试/异常环境可能不存在，typeof 短路防御。
    const textures = typeof Project !== 'undefined' ? (Project.textures ?? []) : [];
    const tex = c.texture ? textures.find((t) => t.name === c.texture) : undefined;
    if (c.texture && !tex) {
      // 找不到同名纹理是**正常情况**（BB 工程里没导入这张图）：保留 cube 原
      // 有纹理，不清空也不报错，只给一条提示。按纹理名去重，避免几百个 cube
      // 共用一张缺失纹理时刷屏。
      const msg = `纹理 ${c.texture} 在当前工程中不存在，已保留原有纹理`;
      if (!this.animWarnings.includes(msg)) this.animWarnings.push(msg);
    }
    for (const dir of FACE_DIRS) {
      const face = cube.faces?.[dir];
      if (!face) continue; // 该方向的面不存在 → 跳过，不报错
      const data = c.uv[dir];
      if (!data) {
        // Blockbench Cube.updateFaces 按 face.texture === null 剔除禁用面，
        // 必须同时设 enabled: false 与 texture: null，否则 3D 视口仍渲染该面。
        // （blockbench-types 漏标了 null，运行时是合法剔除哨兵。）
        face.extend({ enabled: false, texture: null as unknown as false });
        continue;
      }
      const faceTex = data.texture
        ? textures.find((t) => t.name === data.texture)
        : tex;
      // Only replace an inherited texture we assigned, never a manual BB override.
      const previous = this.assignedTextures.get(face);
      const inherited = previous && previous === face.texture;
      if (!inherited || data.texture) this.assignedTextures.delete(face);
      const texturePatch: { texture?: string | false } = faceTex && (data.texture || !face.texture || inherited)
        ? { texture: faceTex.uuid }
        : (face.texture === null ? { texture: false as const } : {});
      if (!data.texture && texturePatch.texture) this.assignedTextures.set(face, texturePatch.texture);
      face.extend({
        uv: [...data.uv] as [number, number, number, number],
        rotation: data.rotation ?? 0,
        enabled: true,
        ...texturePatch,
      });
    }
    this.appliedFaces.set(cube, sig);
    return true;
  }

  /** BL face 载荷签名：六面 uv 矩形/rotation + 缺席标记 + cube 级 texture。 */
  private facePayloadSig(c: CubePayload): string {
    const parts: string[] = [];
    for (const dir of FACE_DIRS) {
      const data = c.uv?.[dir];
      parts.push(data
        ? `${data.uv[0]},${data.uv[1]},${data.uv[2]},${data.uv[3]},${data.rotation ?? 0},${data.texture ?? ''}`
        : '-');
    }
    parts.push(`tex:${c.texture ?? ''}`);
    return parts.join(';');
  }
}
export function installPosePreviewHook(): { delete(): void } | null {
  return Blockbench.on('render_frame', () => applier.applyExternalPose());
}

export const applier = new Applier();
