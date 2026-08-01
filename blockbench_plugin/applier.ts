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

  private ensureBedrock(): boolean {
    if (typeof Format === 'undefined') return false;
    if (Format.id !== 'bedrock') {
      Blockbench.showQuickMessage('BlockBlend: 请切换到 Bedrock 格式', 2500);
      return false;
    }
    return true;
  }

  private clearAll() {
    for (const id in this.cubeNodes) { this.cubeNodes[id]?.remove(); }
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    for (const id in this.animNodes) { this.animNodes[id]?.remove(false, false); }
    this.boneNodes = {}; this.cubeNodes = {}; this.animNodes = {};
    this.animWarnings = [];
  }

  apply(payload: SyncPayload): { ok: boolean; error?: string; applied: { bones: number; cubes: number } } {
    if (!this.ensureBedrock()) {
      return {
        ok: false,
        error: '当前项目格式不是 Bedrock，请在 Blockbench 切换到 Bedrock 格式',
        applied: { bones: 0, cubes: 0 },
      };
    }
    const diff = computeDiff(this.lastPayload, payload);
    Undo.initEdit({ outliner: true, elements: Cube.all, selection: true });
    try {
      if (diff.sceneChanged) this.clearAll();
      this.applyBones(payload, diff);
      this.applyCubes(diff);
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
      };
    } catch (e) {
      Undo.cancelEdit();
      const msg = e instanceof Error ? e.message : String(e);
      return { ok: false, error: msg, applied: { bones: 0, cubes: 0 } };
    }
  }

  private rootGroup(): Group | undefined { return this.boneNodes[ROOT_ID]; }

  private applyBones(payload: SyncPayload, diff: Diff) {
    const byId: Record<string, BonePayload> = {};
    for (const b of payload.bones) byId[b.id] = b;
    for (const id of diff.bones.removed) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
      delete this.boneNodes[id];
    }
    const ordered = this.topoOrder([...diff.bones.added, ...diff.bones.updated], byId);
    for (const b of ordered) {
      if (b.id === ROOT_ID) continue;
      let g = this.boneNodes[b.id];
      if (!g) {
        g = new Group({
          name: b.name,
          origin: [...b.pivot] as [number, number, number],
          rotation: [...b.rotation] as [number, number, number],
        });
        const parent = b.parent ? this.boneNodes[b.parent] : this.rootGroup();
        g.addTo(parent, 0);
        g.init();
        this.boneNodes[b.id] = g;
      } else {
        g.name = b.name;
        g.origin = [...b.pivot] as [number, number, number];
        g.rotation = [...b.rotation] as [number, number, number];
      }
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

  private applyCubes(diff: Diff) {
    for (const id of diff.cubes.removed) { this.cubeNodes[id]?.remove(); delete this.cubeNodes[id]; }
    for (const c of diff.cubes.added) this.addCube(c);
    for (const c of diff.cubes.updated) this.updateCube(c);
  }

  private applyAnimations(diff: Diff) {
    for (const id of diff.animations.removed) {
      this.animNodes[id]?.remove(false, false);
      delete this.animNodes[id];
    }
    for (const a of diff.animations.added) this.addAnimation(a);
    for (const a of diff.animations.updated) this.updateAnimation(a);
  }

  private addAnimation(a: AnimationPayload) {
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop });
    anim.add(false);
    this.animNodes[a.id] = anim;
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

  private addCube(c: CubePayload) {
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
    cube.addTo(parent, 0);
    cube.init();
    this.cubeNodes[c.id] = cube;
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
