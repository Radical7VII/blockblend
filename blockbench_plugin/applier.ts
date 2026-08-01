/// <reference types="three" />
/// <reference types="blockbench-types" />
import type { SyncPayload, BonePayload, CubePayload, Diff } from './types.ts';
import { computeDiff, snapshotIndex, type SnapshotIndex } from './diff.ts';

const ROOT_ID = 'bb_root';

class Applier {
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};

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
    this.boneNodes = {}; this.cubeNodes = {};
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
