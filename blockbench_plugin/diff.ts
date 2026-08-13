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
  // uv/texture/texture_size/visibility 必须进签名：只改 UV 或只切可见性时
  // 几何字段一个都没变，漏了就会被 diffSet 判成「未变化」→ 既不进 added
  // 也不进 updated → updateCube 从不被调用，编辑静默丢失（2026-08-13）。
  // uv 是小对象（至多 6 面），stringify 成本可忽略。
  return [c.name, c.bone, c.origin.join(','), c.size.join(','), c.pivot.join(','),
          c.rotation.join(','), c.inflate,
          JSON.stringify(c.uv ?? null), c.texture ?? '',
          (c.texture_size ?? []).join(','), c.visibility !== false].join('|');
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

// FNV-1a 32 位哈希：动画签名避免全量 JSON 字符串参与比较（大动画时
// stringify 产物只用于算 hash，不驻留内存）。碰撞概率 2^-32，最坏后果是
// 动画被误判 updated 重建一次，无害。
export function fnv1a(str: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(16);
}

export function animationSig(a: AnimationPayload): string {
  return fnv1a(JSON.stringify(a));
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
