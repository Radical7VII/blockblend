/// <reference types="three" />
/// <reference types="blockbench-types" />
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, KeyframePayload, Diff, PosePayload, PoseBone } from './types.ts';
import { computeDiff, snapshotIndex, type SnapshotIndex } from './diff.ts';
import { dbg, fmt, maxCubes } from './log.ts';

const ROOT_ID = 'bb_root';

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
  bones: Record<string, string>;
  anims: Record<string, string>;
}

class Applier {
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};
  private animNodes: Record<string, Animation> = {};
  private animWarnings: string[] = [];
  private sceneId: string | null = null;
  // 当前 scene 的持久化绑定(apply 时载入,findXById 正向反查用,限定当前 scene)
  private idMap: IdMap = { cubes: {}, bones: {}, anims: {} };
  // localStorage 全表合并缓存(惰性)。getXxx 反查用:拉取序列化路径不经 apply,
  // 重启后首次拉取也必须能恢复绑定,故不依赖 scene 上下文,按 node.uuid 全表查。
  private persisted: IdMap | null = null;

  // 外部 pose 预览（2026-08-23，BL Pose Mode 操作同步）：纯预览不写
  // keyframe。键 = bone Group 对象（渲染时直接查 group.mesh，动态对象键）。
  // 渲染钩子：index.ts 监听全局 'render_frame' 事件（主渲染循环每帧派发，
  // 源码 preview.js animate() 末尾）→ applyExternalPose()。源码验证：动画
  // 刷新（Animator.preview）只在播放中（Timeline.loop）或用户操作后调用，
  // displayFrame 只作用于有 animator 的 bone——两者都不覆盖「未插帧摆动」，
  // 必须挂 render_frame。
  private externalPose: Map<Group, PoseBone> | null = null;

  // 每帧应用外部 pose（render_frame 监听调用）：动画模式且存在外部 pose →
  // 覆盖 bone mesh 为 fix + delta（纯预览，不写 keyframe 数据；下一帧动画
  // 刷新/复位前持续显示）。
  applyExternalPose(): void {
    if (!this.externalPose || this.externalPose.size === 0) return;
    // 只在动画模式生效（BL POSE → BB animate 由 /mode 保证）
    if (typeof Animator === 'undefined' || !Animator.open) return;
    const DEG = Math.PI / 180;
    for (const [group, ext] of this.externalPose) {
      const mesh = group.mesh;
      if (!mesh) continue;
      if (ext.rotation) {
        const fix = mesh.fix_rotation;
        mesh.rotation.set(
          (fix ? fix.x : 0) + ext.rotation[0] * DEG,
          (fix ? fix.y : 0) + ext.rotation[1] * DEG,
          (fix ? fix.z : 0) + ext.rotation[2] * DEG,
        );
      }
      if (ext.position) {
        const fix = mesh.fix_position;
        mesh.position.set(
          (fix ? fix.x : 0) + ext.position[0],
          (fix ? fix.y : 0) + ext.position[1],
          (fix ? fix.z : 0) + ext.position[2],
        );
      }
      if (ext.scale) {
        mesh.scale.set(ext.scale[0], ext.scale[1], ext.scale[2]);
      }
    }
  }

  // 清外部 pose（BL 切出 Pose Mode → /mode edit 时调用）：避免残留旧姿势
  // 在下次进动画模式时误显示。
  clearExternalPose(): void {
    this.externalPose = null;
  }

  // BL Pose 预览应用（2026-08-23）：播放头跟随 BL 当前帧 + 存外部 pose。
  // 控制消息语义（同 /mode）：失败只记日志不重试；BL 持续发 pose 才持续显示。
  applyPose(pose: PosePayload): { ok: boolean; error?: string } {
    try {
      // 播放头跟随 BL 当前帧（用户决策 2026-08-23：BL 当前帧驱动）。
      // 用 Timeline.setTime（驱动时间轴 UI + 刷新）而非直接赋 .time。
      if (typeof Timeline !== 'undefined' && typeof pose.time === 'number') {
        if (typeof Timeline.setTime === 'function') {
          Timeline.setTime(pose.time);
        } else {
          Timeline.time = pose.time;
        }
      }
      // 只保留已同步 bone 的通道（resolveBone 三级回退，与动画同链）
      const resolved = new Map<Group, PoseBone>();
      const uuidBones = this.indexUuidBones();
      for (const id of Object.keys(pose.bones ?? {})) {
        const g = this.resolveBone(id, uuidBones);
        if (g) resolved.set(g, pose.bones[id]);
      }
      this.externalPose = resolved;
      // 注意：**不能在这里调 Animator.preview()**——showDefaultPose 会复位
      // 所有 bone mesh，而外部 pose 要到下一帧 render_frame 才应用 → BL 持续
      // 发 pose（拖动中约每 50ms）时 rest↔pose 每帧交替 = 闪烁（真机验证
      // 2026-08-23）。显示由 render_frame 钩子每帧应用外部 pose 维持。
      return { ok: true };
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      return { ok: false, error: msg };
    }
  }

  // 反向同步反查映射:BB 对象 → Blender 上次推送的 payload id(snapshot 序列化用)
  // 内存表会话内最新;miss 时回退 localStorage 持久化绑定(跨会话)
  public boneIds: Map<Group, string> = new Map();
  public cubeIds: Map<Cube, string> = new Map();
  public animIds: Map<Animation, string> = new Map();

  getBoneId(g: Group): string | undefined {
    return this.boneIds.get(g) ?? this.persistedTable().bones[g.uuid];
  }
  getCubeId(c: Cube): string | undefined {
    return this.cubeIds.get(c) ?? this.persistedTable().cubes[c.uuid];
  }
  getAnimId(a: Animation): string | undefined {
    return this.animIds.get(a) ?? this.persistedTable().anims[a.uuid];
  }

  // 全表合并缓存:读取时把各 scene 分区并成一张 uuid → id 表(node.uuid 全局
  // 唯一,跨 scene 合并无冲突;分区仅用于写入隔离与场景替换清理)
  private persistedTable(): IdMap {
    if (this.persisted) return this.persisted;
    const merged: IdMap = { cubes: {}, bones: {}, anims: {} };
    try {
      const all = JSON.parse(globalThis.localStorage?.getItem(LS_KEY) ?? '{}');
      for (const key of Object.keys(all ?? {})) {
        const entry = all[key];
        if (!entry || typeof entry !== 'object') continue;
        Object.assign(merged.cubes, entry.cubes ?? {});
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
    this.idMap = { cubes: {}, bones: {}, anims: {} };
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
      const cubes: Record<string, string> = {};
      for (const [node, id] of this.cubeIds) cubes[node.uuid] = id;
      const bones: Record<string, string> = {};
      for (const [node, id] of this.boneIds) bones[node.uuid] = id;
      const anims: Record<string, string> = {};
      for (const [node, id] of this.animIds) anims[node.uuid] = id;
      const all = JSON.parse(globalThis.localStorage?.getItem(LS_KEY) ?? '{}');
      all[this.sceneId] = { cubes, bones, anims };
      globalThis.localStorage?.setItem(LS_KEY, JSON.stringify(all));
      const merged = this.persistedTable();
      Object.assign(merged.cubes, cubes);
      Object.assign(merged.bones, bones);
      Object.assign(merged.anims, anims);
    } catch {
      // 存储不可用:绑定仅会话内有效
    }
  }

  // 正向同步查找:Blender payload id → BB 节点。内存表/索引按 id 查不到时
  // (插件重启后,Blender id ≠ 节点 uuid),经持久化 idMap 反查节点 uuid 定位。
  private findBoneById(uuidBones: Map<string, Group>, id: string): Group | undefined {
    for (const uuid of Object.keys(this.idMap.bones)) {
      if (this.idMap.bones[uuid] === id) {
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
    const hit = this.boneNodes[id] ?? uuidBones.get(id) ?? this.findBoneById(uuidBones, id);
    if (hit && !this.boneNodes[id]) {
      this.boneNodes[id] = hit;
      this.boneIds.set(hit, id);
    }
    return hit;
  }

  private findCubeById(uuidCubes: Map<string, Cube>, id: string): Cube | undefined {
    for (const uuid of Object.keys(this.idMap.cubes)) {
      if (this.idMap.cubes[uuid] === id) {
        const c = uuidCubes.get(uuid);
        if (c) return c;
      }
    }
    return undefined;
  }

  private findAnimById(id: string): Animation | undefined {
    // Animation 不在 Outliner 树里(AnimationItem.all 全量索引);测试/异常环境
    // 可能无 AnimationItem 全局,typeof 短路防御
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    for (const uuid of Object.keys(this.idMap.anims)) {
      if (this.idMap.anims[uuid] === id) {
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
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    for (const id in this.animNodes) { this.animNodes[id]?.remove(false, false); }
    this.boneNodes = {}; this.cubeNodes = {}; this.animNodes = {};
    this.boneIds.clear(); this.cubeIds.clear(); this.animIds.clear();
    this.animWarnings = [];
    // 仅真正切换 Blender 场景时作废持久化绑定(节点全删,残留会误导复用);
    // 重启后首次同步(lastPayload=null)保留,供 findXById 复用既有节点
    if (clearPersisted) {
      this.idMap = { cubes: {}, bones: {}, anims: {} };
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

  apply(payload: SyncPayload): { ok: boolean; error?: string; applied: { bones: number; cubes: number }; warnings: string[] } {
    this.animWarnings = [];
    const readyErr = this.ensureBedrock();
    if (readyErr) {
      return {
        ok: false,
        error: readyErr,
        applied: { bones: 0, cubes: 0 },
        warnings: [],
      };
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
    const uuidBones = this.indexUuidBones();
    const uuidCubes = this.indexUuidCubes();
    Undo.initEdit({ outliner: true, elements: Cube.all, selection: true });
    try {
      if (diff.sceneChanged) {
        // 真正的场景切换才作废持久化绑定;lastPayload=null(首次/重启后)保留
        const sceneSwitched = this.lastPayload !== null && this.lastPayload.scene_id !== payload.scene_id;
        this.clearAll(sceneSwitched);
      }
      this.applyBones(payload, diff, uuidBones);
      this.applyCubes(diff, uuidCubes, uuidBones);
      this.applyAnimations(diff, uuidBones);
      this.lastPayload = payload;
      Undo.finishEdit('BlockBlend sync');
      Canvas.updateAll();
      // 绑定建立/变更后落盘，下次会话(重启后)按 Blender id 复用同一批节点
      this.persist();
      return {
        ok: true,
        applied: {
          bones: diff.bones.added.length + diff.bones.updated.length,
          cubes: diff.cubes.added.length + diff.cubes.updated.length,
        },
        warnings: this.animWarnings,
      };
    } catch (e) {
      Undo.cancelEdit();
      // 完整堆栈进 BB DevTools console，便于远程定位（面板只显示 message）
      console.error('[blockblend] apply error:', e);
      const msg = e instanceof Error ? e.message : String(e);
      return { ok: false, error: msg, applied: { bones: 0, cubes: 0 }, warnings: [] };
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
          for (const c of (node as Group).children) collect(c);
        }
      } else if (node.type === 'cube' && (node as Cube).children?.length) {
        for (const c of (node as Cube).children) collect(c);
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
          for (const c of (node as Cube).children) collect(c);
        }
      } else if (node.type === 'group' && (node as Group).children?.length) {
        for (const c of (node as Group).children) collect(c);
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

  private applyBones(payload: SyncPayload, diff: Diff, uuidBones: Map<string, Group>) {
    const byId: Record<string, BonePayload> = {};
    for (const b of payload.bones) byId[b.id] = b;
    // 调试限制模式（只同步前 N 个 cube）：对方全量 payload 不含全部对象，
    // diff 会把未同步对象当 removed → 跳过一次删除（下轮全量恢复）。
    const limited = maxCubes() !== null;
    for (const id of diff.bones.removed) {
      if (limited) {
        dbg(`[BL→BB] 调试限制：跳过 bone 删除 ${id}`);
        continue;
      }
      if (id !== ROOT_ID) {
        // remove(false)：不连带删除 children（cube 可能还在 payload 里重挂
        // 到其他 bone/根；连带删掉后 updateCube 需重建，浪费且易丢失）
        this.boneNodes[id]?.remove(false);
      }
      const g = this.boneNodes[id];
      if (g) this.boneIds.delete(g);
      delete this.boneNodes[id];
    }
    const ordered = this.topoOrder([...diff.bones.added, ...diff.bones.updated], byId);
    let reused = 0, created = 0;
    for (const b of ordered) {
      if (b.id === ROOT_ID) continue;
      let g = this.resolveBone(b.id, uuidBones);
      if (!g) {
        created++;
        g = new Group({
          name: b.name,
          origin: [...b.pivot] as [number, number, number],
          rotation: [...b.rotation] as [number, number, number],
        });
        const parent = b.parent ? this.resolveBone(b.parent, uuidBones) : this.rootGroup();
        // parent 可能为 undefined（顶层 bone 无父 Group）：显式 'root' 走 BB 标准路径
        g.addTo(parent ?? 'root', 0);
        g.init();
        dbg(`[BL→BB] 新建 bone ${b.name}(${b.id}) pivot=${fmt(b.pivot)} rot=${fmt(b.rotation)} parent=${b.parent ?? 'root'}`);
      } else {
        reused++;
        g.name = b.name;
        g.origin = [...b.pivot] as [number, number, number];
        g.rotation = [...b.rotation] as [number, number, number];
        // 无条件校正挂载（同 updateCube）：换父必须重挂，否则 BB 端
        // Group 留在旧父下，位置+层级都错。bone 换父的 depsgraph 事件
        // 里 bone 自身必变 → 指纹变 → 进 payload；父可能是未变化的既有
        // bone（增量时不在 payload 里），topoOrder 前已由历史同步建好。
        const want = b.parent ? this.resolveBone(b.parent, uuidBones) : this.rootGroup();
        const target = want ?? 'root';
        if (g.parent !== target) g.addTo(target, 0);
        dbg(`[BL→BB] 复用 bone ${b.name}(${b.id}) pivot=${fmt(b.pivot)} rot=${fmt(b.rotation)} parent=${b.parent ?? 'root'}`);
      }
      this.boneNodes[b.id] = g;
      this.boneIds.set(g, b.id);
    }
    dbg(`[BL→BB] applyBones 复用=${reused} 新建=${created}`);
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

  private applyCubes(diff: Diff, uuidCubes: Map<string, Cube>, uuidBones: Map<string, Group>) {
    const limited = maxCubes() !== null;
    for (const id of diff.cubes.removed) {
      if (limited) {
        dbg(`[BL→BB] 调试限制：跳过 cube 删除 ${id}`);
        continue;
      }
      const cube = this.cubeNodes[id];
      if (cube) { cube.remove(); this.cubeIds.delete(cube); }
      delete this.cubeNodes[id];
    }
    for (const c of diff.cubes.added) this.addCube(c, uuidCubes, uuidBones);
    for (const c of diff.cubes.updated) this.updateCube(c, uuidBones);
    dbg(`[BL→BB] applyCubes 完成（+${diff.cubes.added.length} ~${diff.cubes.updated.length} -${diff.cubes.removed.length}）内存表 c=${Object.keys(this.cubeNodes).length}`);
  }

  private applyAnimations(diff: Diff, uuidBones: Map<string, Group>) {
    for (const id of diff.animations.removed) {
      const anim = this.animNodes[id];
      if (anim) { anim.remove(false, false); this.animIds.delete(anim); }
      delete this.animNodes[id];
    }
    for (const a of diff.animations.added) this.addAnimation(a, uuidBones);
    for (const a of diff.animations.updated) this.updateAnimation(a, uuidBones);
  }

  private addAnimation(a: AnimationPayload, uuidBones: Map<string, Group>) {
    // 复用链：本会话表 → 持久化反查 → AnimationItem uuid 索引（Blender 动画
    // id 已统一为 blockblend_id，首次拉取的 BB 原生动画 id == Animation uuid，
    // 推送时按 uuid 复用既有 Animation，不复制；BB 原生工程/插件重启后同样命中）
    const items = typeof AnimationItem !== 'undefined' ? AnimationItem.all : [];
    const existing = this.animNodes[a.id] ?? this.findAnimById(a.id)
      ?? items.find((x) => x.uuid === a.id);
    if (existing) {
      this.animNodes[a.id] = existing;
      this.animIds.set(existing, a.id);
      this.updateAnimation(a, uuidBones);
      return;
    }
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop });
    anim.add(false);
    this.animNodes[a.id] = anim;
    this.animIds.set(anim, a.id);
    this.fillAnimation(anim, a, uuidBones);
  }

  private updateAnimation(a: AnimationPayload, uuidBones: Map<string, Group>) {
    const anim = this.animNodes[a.id];
    if (!anim) { this.addAnimation(a, uuidBones); return; }
    // 重建:清空 animators 后按新数据填充(保持同一 Animation 对象)
    for (const uuid of Object.keys(anim.animators)) anim.removeAnimator(uuid);
    anim.extend({ name: a.name, length: a.length, loop: a.loop });
    this.fillAnimation(anim, a, uuidBones);
  }

  private fillAnimation(anim: Animation, a: AnimationPayload, uuidBones: Map<string, Group>) {
    for (const boneId of Object.keys(a.bones)) {
      // 动画通道引用**整条 action 的全部 bone**（BL 端 serialize_animations
      // 全量序列化），增量 payload 的 bones 只含变化对象——未变化的 bone
      // 不在 payload 里，重载后会话表也没有 → 只查 boneNodes 会把这些通道
      // 整段跳过，keyframe 持续丢失到下次全量。走 resolveBone 三级回退
      // （BB 端 boneNodes 只增不删，无 Blender 端那种删除竞态，可放心回退）。
      const group = this.resolveBone(boneId, uuidBones);
      // 动画只作用于已同步的 bone(Group);bb_root 从不建 Group(一期决策),
      // 且引用不存在 bone 时显式跳过——不能依赖 getBoneAnimator(undefined)
      // 的返回值,真实 API 对 undefined 参数行为未定义,可能抛异常变 500。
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

  private addChannel(animator: BoneAnimator, channel: string, kfs: KeyframePayload[]) {
    for (const k of kfs) {
      animator.addKeyframe({
        channel,
        time: k.time,
        data_points: [{ x: k.value[0], y: k.value[1], z: k.value[2] }],
        interpolation: k.interpolation,
      });
    }
  }

  private addCube(c: CubePayload, uuidCubes: Map<string, Cube>, uuidBones: Map<string, Group>) {
    const existing = this.cubeNodes[c.id] ?? uuidCubes.get(c.id) ?? this.findCubeById(uuidCubes, c.id);
    if (existing) {
      // BB 原生 cube（id == uuid）→ 复用并走更新路径，不复制
      this.cubeNodes[c.id] = existing;
      this.cubeIds.set(existing, c.id);
      this.updateCube(c, uuidBones);
      return;
    }
    const to: [number, number, number] = [
      c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2],
    ];
    const cube = new Cube({
      name: c.name,
      from: [...c.origin] as [number, number, number],
      to,
      origin: [...c.pivot] as [number, number, number],
      rotation: [...c.rotation] as [number, number, number],
      inflate: c.inflate ?? 0,
      // visibility 可选（旧端不发）→ 缺失按可见处理，不能当 false
      visibility: c.visibility !== false,
    });
    const parent = this.resolveBone(c.bone, uuidBones) ?? this.rootGroup();
    cube.addTo(parent ?? 'root', 0);
    cube.init();
    this.cubeNodes[c.id] = cube;
    this.cubeIds.set(cube, c.id);
    this.applyCubeFaces(cube, c);
    dbg(`[BL→BB] 新建 cube ${c.name}(${c.id}) origin=${fmt(c.origin)} size=${fmt(c.size)} pivot=${fmt(c.pivot)} rot=${fmt(c.rotation)} bone=${c.bone}`);
  }

  private updateCube(c: CubePayload, uuidBones: Map<string, Group>) {
    const cube = this.cubeNodes[c.id];
    // uuidCubes 只在 addCube 的复用链里用；这里已知 cubeNodes miss，重建
    // 索引比漏传安全（传 undefined 会在 .get 抛错 → 整个 apply 变 HTTP 500）
    if (!cube) { this.addCube(c, this.indexUuidCubes(), uuidBones); return; }
    // 用 extend() 批量应用属性，这是 Blockbench 内部标准更新路径，
    // 会触发几何重算；直接逐个赋值 cube.from=... 只改数据不刷新 mesh。
    cube.extend({
      name: c.name,
      from: [...c.origin] as [number, number, number],
      to: [c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2]],
      origin: [...c.pivot] as [number, number, number],
      rotation: [...c.rotation] as [number, number, number],
      inflate: c.inflate ?? 0,
      visibility: c.visibility !== false,
      // stretch 必须显式重置为 1：协议 CubePayload 没有 stretch 字段（BL 端
      // origin/size 已是 BB 烘焙 stretch 后的显示盒）。不重置的话，BB 原有
      // stretch=[2,1,1] 的 cube 每经过一轮 BL→BB 往返，adjustFromAndToFor
      // 就再套一遍 stretch → 该轴尺寸持续翻倍发散（2026-08-13 审计发现）。
      // addCube 新建路径构造默认 [1,1,1]，只有复用/更新路径踩中。
      stretch: [1, 1, 1],
    });
    const want = this.resolveBone(c.bone, uuidBones);
    // 目标 bone 不存在（已删/bb_root 从不建 Group）→ 挂到 outliner 根。
    // 无条件校正挂载：bone 删除后 cube 可能被连带脱离 Outliner，必须恢复
    const target = want ?? 'root';
    if (cube.parent !== target) cube.addTo(target, 0);
    this.applyCubeFaces(cube, c);
    dbg(`[BL→BB] 更新 cube ${c.name}(${c.id}) origin=${fmt(c.origin)} size=${fmt(c.size)} pivot=${fmt(c.pivot)} rot=${fmt(c.rotation)} bone=${c.bone}`);
  }

  // 把 payload 的 UV / 纹理应用到 cube 六面（addCube 新建分支与 updateCube
  // 更新分支都调用）。
  //
  // 硬语义：c.uv 为 null/undefined = 发送端**没有 UV 信息**（Blender 对象无
  // UV 层或无材质）→ 直接返回，一个字节都不碰面数据。绝不能理解成「清空
  // UV」：用户在 BB 里展好的 UV 会被一次纯几何同步抹平，而且下一轮 BB→BL
  // 推送还会把这份空 UV 回灌 Blender（双向污染，且不可逆）。
  //
  // 有 uv 时 uv 内只列**启用面**（协议约定），未出现的方向 = 该面 disabled。
  //
  // 刻意忽略 c.texture_size：BB 的 face.uv 单位本来就是纹理像素，Blender 端
  // 已用 texture_size 把 0..1 归一化 UV 还原成像素值才发过来，这里再按尺寸
  // 换算一次会翻倍。该字段只对 BL 端有意义，不是遗漏。
  private applyCubeFaces(cube: Cube, c: CubePayload) {
    if (!c.uv) return;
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
      if (!data) { face.extend({ enabled: false }); continue; }
      // 纹理只指派给**原本没有**贴图的面：Blender 一个对象只有一个材质名，
      // 无法表达 BB 的 per-face 贴图（六面各贴不同纹理是 bbmodel 常见用法）。
      // 若无条件覆盖，用户在 Blender 里移动一次 cube（纯几何编辑，BL 顺带
      // 发了 texture 名）就会把 BB 端手工维护的每面贴图全抹成同一张——数据
      // 丢失且不可逆（2026-08-13 审计发现）。面已有自己的纹理时保留。
      face.extend({
        uv: [...data.uv] as [number, number, number, number],
        rotation: data.rotation ?? 0,
        enabled: true,
        ...(tex && !face.texture ? { texture: tex.uuid } : {}),
      });
    }
  }
}

// 动画模式渲染钩子（2026-08-23，BL Pose 操作同步）：注册全局 'render_frame'
// 事件（主渲染循环每帧派发，源码 preview.js animate() 末尾）→ 每帧应用 BL
// 外部 pose（纯预览，不写 keyframe）。返回句柄，onunload 时 delete。
// 源码验证（2026-08-23）：Animator.preview 只在播放中（Timeline.playing →
// Timeline.loop）或用户操作后调用；BoneAnimator.displayFrame 只作用于有
// animator 的 bone——两者都不覆盖「未插帧摆动」，render_frame 是唯一每帧
// 必发的全局钩子。显示被覆盖后下一帧动画刷新（showDefaultPose）复位，
// 预览瞬时、BL 持续发 pose 才持续显示。
export function installPosePreviewHook(): { delete(): void } | null {
  if (typeof Blockbench === 'undefined'
      || typeof Blockbench.on !== 'function') return null;
  return Blockbench.on('render_frame', () => applier.applyExternalPose());
}

export const applier = new Applier();
