import { test } from 'node:test';
import assert from 'node:assert/strict';
import { computeDiff, snapshotIndex } from './diff.ts';
import type { SyncPayload, CubePayload, BonePayload } from './types.ts';

const rootBone: BonePayload = {
  id: 'bb_root', name: 'bb_root', parent: null,
  pivot: [0, 0, 0], rotation: [0, 0, 0],
};

function payload(bones: BonePayload[], cubes: CubePayload[], scene_id = 's1'): SyncPayload {
  return { protocol: 'blockblend', version: 1, source: 'blender', scene_id, scale: 1, bones, cubes };
}

function cube(id: string, over: Partial<CubePayload> = {}): CubePayload {
  return { id, name: id, bone: 'bb_root', origin: [0, 0, 0], size: [1, 1, 1], pivot: [0, 0, 0], rotation: [0, 0, 0], inflate: 0, ...over };
}

test('snapshotIndex maps ids to items', () => {
  const idx = snapshotIndex(payload([rootBone], [cube('a'), cube('b')]));
  assert.ok(idx.cubes.a);
  assert.ok(idx.cubes.b);
});

test('null prev → all added, sceneChanged true', () => {
  const next = payload([rootBone], [cube('a')]);
  const diff = computeDiff(null, next);
  assert.equal(diff.sceneChanged, true);
  assert.equal(diff.cubes.added.length, 1);
  assert.equal(diff.bones.added.length, 1);
});

test('same scene: detect added/removed/updated cube', () => {
  const prev = payload([rootBone], [cube('a'), cube('b')]);
  const next = payload([rootBone], [cube('b', { origin: [1, 1, 1] }), cube('c')]);
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.cubes.added.map(c => c.id), ['c']);
  assert.deepEqual(diff.cubes.removed, ['a']);
  assert.deepEqual(diff.cubes.updated.map(c => c.id), ['b']);
});

test('scene change flips sceneChanged', () => {
  const prev = payload([rootBone], [cube('a')], 'sceneA');
  const next = payload([rootBone], [cube('a')], 'sceneB');
  const diff = computeDiff(prev, next);
  assert.equal(diff.sceneChanged, true);
});

test('bone parent change detected as updated', () => {
  const bone2: BonePayload = { id: 'x', name: 'x', parent: 'bb_root', pivot: [0, 0, 0], rotation: [0, 0, 0] };
  const prev = payload([rootBone, bone2], []);
  const changed = { ...bone2, parent: null };
  const next = payload([rootBone, changed], []);
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.bones.updated.map(b => b.id), ['x']);
});

test('unchanged cube not in updated', () => {
  const prev = payload([rootBone], [cube('a')]);
  const next = payload([rootBone], [cube('a')]);
  const diff = computeDiff(prev, next);
  assert.equal(diff.cubes.added.length, 0);
  assert.equal(diff.cubes.updated.length, 0);
  assert.equal(diff.cubes.removed.length, 0);
});
