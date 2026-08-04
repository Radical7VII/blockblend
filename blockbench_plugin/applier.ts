/// <reference types="three" />
/// <reference types="blockbench-types" />
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, KeyframePayload, Diff } from './types.ts';
import { computeDiff, snapshotIndex, type SnapshotIndex } from './diff.ts';

const ROOT_ID = 'bb_root';

class Applier {
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};
  private animNodes: Record<string, Animation> = {};
  private animWarnings: string[] = [];

  // 反向同步反查映射:BB 对象 → Blender 上次推送的 payload id(snapshot 序列化用)
  public boneIds: Map<Group, string> = new Map();
  public cubeIds: Map<Cube, string> = new Map();
  public animIds: Map<Animation, string> = new Map();

  getBoneId(g: Group): string | undefined { return this.boneIds.get(g); }
  getCubeId(c: Cube): string | undefined { return this.cubeIds.get(c); }
  getAnimId(a: Animation): string | undefined { return this.animIds.get(a); }

  private ensureBedrock(): string {
    // 返回空串 = 就绪；否则返回给用户看的错误提示
    if (typeof Format === 'undefined') return 'Blockbench 未就绪'; // 应在 onload 后才有
    if (Format.id !== 'bedrock') {
      Blockbench.showQuickMessage('BlockBlend: 请切换到 Bedrock 格式', 2500);
      return '当前项目格式不是 Bedrock，请在 Blockbench 切换到 Bedrock 格式';
    }
    // Outliner 未初始化（未打开/未新建 Bedrock 工程）时拒绝并给清晰提示。
    // 注意：Outliner 没有 add 方法（blockbench-types 实证，只有 root/nodes/...），
    // 就绪标志用 root 数组而非 add
    if (typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
      // 诊断信息带 Outliner 实际状态，便于远程定位（面板可见）
      return `Blockbench 工程未就绪（Outliner: ${typeof Outliner}, root: ${typeof (typeof Outliner === 'undefined' ? undefined : Outliner.root)}），请打开/新建一个 Bedrock 工程后再同步`;
    }
    return '';
  }

  private clearAll() {
    for (const id in this.cubeNodes) { this.cubeNodes[id]?.remove(); }
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    for (const id in this.animNodes) { this.animNodes[id]?.remove(false, false); }
    this.boneNodes = {}; this.cubeNodes = {}; this.animNodes = {};
    this.boneIds.clear(); this.cubeIds.clear(); this.animIds.clear();
    this.animWarnings = [];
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
    const diff = computeDiff(this.lastPayload, payload);
    const uuidBones = this.indexUuidBones();
    const uuidCubes = this.indexUuidCubes();
    Undo.initEdit({ outliner: true, elements: Cube.all, selection: true });
    try {
      if (diff.sceneChanged) this.clearAll();
      this.applyBones(payload, diff, uuidBones);
      this.applyCubes(diff, uuidCubes);
      this.applyAnimations(diff);
      this.lastPayload = payload;
      Undo.finishEdit('BlockBlend sync');
      Canvas.updateAll();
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

  // 全树索引：payload id == 节点 uuid 时复用既有节点（BB 原生工程 / 插件
  // 重启后内存表为空）。查找顺序：本会话表 → uuid 索引 → 新建。
  // 优先用 Outliner.nodes（引擎维护的扁平全量列表：Project.groups + 
  // Project.elements，含嵌套），单遍过滤即可覆盖所有层级；回退 root 树遍历。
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
    const nodes = Outliner.nodes;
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
    const nodes = Outliner.nodes;
    if (nodes) {
      for (const n of nodes) collect(n);
      return m;
    }
    for (const n of Outliner.root ?? []) collect(n);
    return m;
  }

  private rootGroup(): Group | undefined { return this.boneNodes[ROOT_ID]; }

  private applyBones(payload: SyncPayload, diff: Diff, uuidBones: Map<string, Group>) {
    const byId: Record<string, BonePayload> = {};
    for (const b of payload.bones) byId[b.id] = b;
    for (const id of diff.bones.removed) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
      const g = this.boneNodes[id];
      if (g) this.boneIds.delete(g);
      delete this.boneNodes[id];
    }
    const ordered = this.topoOrder([...diff.bones.added, ...diff.bones.updated], byId);
    for (const b of ordered) {
      if (b.id === ROOT_ID) continue;
      let g = this.boneNodes[b.id];
      if (!g) g = uuidBones.get(b.id);  // BB 原生节点（id == uuid）→ 复用，不复制
      if (!g) {
        g = new Group({
          name: b.name,
          origin: [...b.pivot] as [number, number, number],
          rotation: [...b.rotation] as [number, number, number],
        });
        const parent = b.parent ? this.boneNodes[b.parent] : this.rootGroup();
        // parent 可能为 undefined（顶层 bone 无父 Group）：显式 'root' 走 BB 标准路径
        g.addTo(parent ?? 'root', 0);
        g.init();
      } else {
        g.name = b.name;
        g.origin = [...b.pivot] as [number, number, number];
        g.rotation = [...b.rotation] as [number, number, number];
      }
      this.boneNodes[b.id] = g;
      this.boneIds.set(g, b.id);
    }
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

  private applyCubes(diff: Diff, uuidCubes: Map<string, Cube>) {
    for (const id of diff.cubes.removed) {
      const cube = this.cubeNodes[id];
      if (cube) { cube.remove(); this.cubeIds.delete(cube); }
      delete this.cubeNodes[id];
    }
    for (const c of diff.cubes.added) this.addCube(c, uuidCubes);
    for (const c of diff.cubes.updated) this.updateCube(c);
  }

  private applyAnimations(diff: Diff) {
    for (const id of diff.animations.removed) {
      const anim = this.animNodes[id];
      if (anim) { anim.remove(false, false); this.animIds.delete(anim); }
      delete this.animNodes[id];
    }
    for (const a of diff.animations.added) this.addAnimation(a);
    for (const a of diff.animations.updated) this.updateAnimation(a);
  }

  private addAnimation(a: AnimationPayload) {
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop });
    anim.add(false);
    this.animNodes[a.id] = anim;
    this.animIds.set(anim, a.id);
    this.fillAnimation(anim, a);
  }

  private updateAnimation(a: AnimationPayload) {
    const anim = this.animNodes[a.id];
    if (!anim) { this.addAnimation(a); return; }
    // 重建:清空 animators 后按新数据填充(保持同一 Animation 对象)
    for (const uuid of Object.keys(anim.animators)) anim.removeAnimator(uuid);
    anim.extend({ name: a.name, length: a.length, loop: a.loop });
    this.fillAnimation(anim, a);
  }

  private fillAnimation(anim: Animation, a: AnimationPayload) {
    for (const boneId of Object.keys(a.bones)) {
      const group = this.boneNodes[boneId];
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

  private addCube(c: CubePayload, uuidCubes: Map<string, Cube>) {
    const existing = this.cubeNodes[c.id] ?? uuidCubes.get(c.id);
    if (existing) {
      // BB 原生 cube（id == uuid）→ 复用并走更新路径，不复制
      this.cubeNodes[c.id] = existing;
      this.cubeIds.set(existing, c.id);
      this.updateCube(c);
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
    });
    const parent = this.boneNodes[c.bone] ?? this.rootGroup();
    cube.addTo(parent ?? 'root', 0);
    cube.init();
    this.cubeNodes[c.id] = cube;
    this.cubeIds.set(cube, c.id);
  }

  private updateCube(c: CubePayload) {
    const cube = this.cubeNodes[c.id];
    if (!cube) { this.addCube(c); return; }
    // 用 extend() 批量应用属性，这是 Blockbench 内部标准更新路径，
    // 会触发几何重算；直接逐个赋值 cube.from=... 只改数据不刷新 mesh。
    cube.extend({
      name: c.name,
      from: [...c.origin] as [number, number, number],
      to: [c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2]],
      origin: [...c.pivot] as [number, number, number],
      rotation: [...c.rotation] as [number, number, number],
    });
    const want = this.boneNodes[c.bone];
    if (want && cube.parent !== want) cube.addTo(want, 0);
  }
}

export const applier = new Applier();
