import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, Diff } from './types.js';

export interface SnapshotIndex {
  scene_id: string;
  bones: Record<string, BonePayload>;
  cubes: Record<string, CubePayload>;
}

export function snapshotIndex(p: SyncPayload): SnapshotIndex {
  const bones: Record<string, BonePayload> = {};
  const cubes: Record<string, CubePayload> = {};
  for (const b of p.bones) bones[b.id] = b;
  for (const c of p.cubes) cubes[c.id] = c;
  return { scene_id: p.scene_id, bones, cubes };
}

function boneSig(b: BonePayload): string {
  return [b.name, b.parent ?? '', b.pivot.join(','), b.rotation.join(',')].join('|');
}
function cubeSig(c: CubePayload): string {
  return [c.name, c.bone, c.origin.join(','), c.size.join(','), c.pivot.join(','), c.rotation.join(','), c.inflate].join('|');
}

function diffSet<T extends { id: string }>(
  prevMap: Record<string, T>,
  nextMap: Record<string, T>,
  sig: (x: T) => string,
): { added: T[]; removed: string[]; updated: T[] } {
  const added: T[] = [], updated: T[] = [];
  for (const id in nextMap) {
    if (!(id in prevMap)) added.push(nextMap[id]);
    else if (sig(prevMap[id]) !== sig(nextMap[id])) updated.push(nextMap[id]);
  }
  const removed: string[] = [];
  for (const id in prevMap) if (!(id in nextMap)) removed.push(id);
  return { added, removed, updated };
}

export function animationSig(a: AnimationPayload): string {
  return JSON.stringify(a);
}

export function computeDiff(prevPayload: SyncPayload | null, next: SyncPayload): Diff {
  if (prevPayload === null || prevPayload.scene_id !== next.scene_id) {
    return {
      sceneChanged: true,
      bones: { added: next.bones, removed: [], updated: [] },
      cubes: { added: next.cubes, removed: [], updated: [] },
      animations: { added: next.animations ?? [], removed: [], updated: [] },
    };
  }
  const prev = snapshotIndex(prevPayload);
  const nextIdx = snapshotIndex(next);
  const prevAnims: Record<string, AnimationPayload> = {};
  for (const a of prevPayload.animations ?? []) prevAnims[a.id] = a;
  const nextAnims: Record<string, AnimationPayload> = {};
  for (const a of next.animations ?? []) nextAnims[a.id] = a;
  const anims = diffSet(prevAnims, nextAnims, animationSig);
  return {
    sceneChanged: false,
    bones: diffSet(prev.bones, nextIdx.bones, boneSig),
    cubes: diffSet(prev.cubes, nextIdx.cubes, cubeSig),
    animations: anims,
  };
}
