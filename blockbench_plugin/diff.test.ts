import { test } from 'node:test';
import assert from 'node:assert/strict';
import { computeDiff, snapshotIndex } from './diff.ts';
import type { SyncPayload, CubePayload, BonePayload, AnimationPayload, BoneChannel } from './types.ts';

const rootBone: BonePayload = {
  id: 'bb_root', name: 'bb_root', parent: null,
  pivot: [0, 0, 0], rotation: [0, 0, 0],
};

function payload(bones: BonePayload[], cubes: CubePayload[], scene_id = 's1'): SyncPayload {
  return { protocol: 'blockblend', version: 2, source: 'blender', scene_id, scale: 1, bones, cubes, animations: [] };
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

function animation(id: string, over: Partial<AnimationPayload> = {}): AnimationPayload {
  return {
    id, name: id, length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } },
    ...over,
  };
}

test('animations added when new', () => {
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk')];
  const diff = computeDiff(null, next);
  assert.equal(diff.animations.added.length, 1);
  assert.equal(diff.animations.removed.length, 0);
  assert.equal(diff.animations.updated.length, 0);
});

test('animations removed', () => {
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk')];
  const next = payload([rootBone], [], 's1');
  next.animations = [];
  const diff = computeDiff(prev, next);
  assert.equal(diff.animations.removed.length, 1);
  assert.equal(diff.animations.added.length, 0);
  assert.equal(diff.animations.updated.length, 0);
});

test('animation keyframe change detected as updated', () => {
  const ch: BoneChannel = {
    rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
    position: [], scale: [],
  };
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk', { bones: { bb_root: ch } })];
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk', {
    bones: { bb_root: { ...ch, rotation: [{ time: 0.5, value: [1, 0, 0], interpolation: 'step' }] } },
  })];
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.animations.updated.map(a => a.id), ['Walk']);
});

test('identical animations not updated', () => {
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk')];
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk')];
  const diff = computeDiff(prev, next);
  assert.equal(diff.animations.updated.length, 0);
});

test('non-keyframe field change (loop) detected as updated', () => {
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk', { loop: 'once' })];
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk', { loop: 'loop' })];
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.animations.updated.map(a => a.id), ['Walk']);
});

test('missing animations field tolerated (legacy payload)', () => {
  // v1 风格 payload 无 animations 键:?? [] 兜底,不抛错
  const prev = payload([rootBone], [], 's1') as any;
  delete prev.animations;
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk')];
  const diff = computeDiff(prev, next);
  assert.equal(diff.animations.added.length, 1);
  assert.equal(diff.animations.removed.length, 0);
  assert.equal(diff.animations.updated.length, 0);
});

test('mixed animations added+removed+updated in one diff', () => {
  const ch: BoneChannel = {
    rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
    position: [], scale: [],
  };
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Old'), animation('Keep', { bones: { bb_root: ch } })];
  const next = payload([rootBone], [], 's1');
  next.animations = [
    animation('Keep', { bones: { bb_root: { ...ch, rotation: [{ time: 1, value: [0, 1, 0], interpolation: 'linear' }] } } }),
    animation('New'),
  ];
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.animations.added.map(a => a.id), ['New']);
  assert.deepEqual(diff.animations.removed, ['Old']);
  assert.deepEqual(diff.animations.updated.map(a => a.id), ['Keep']);
});

test('scene change marks animations all added', () => {
  const next = payload([rootBone], [], 'sceneB');
  next.animations = [animation('Walk')];
  const diff = computeDiff(null, next);
  assert.equal(diff.sceneChanged, true);
  assert.equal(diff.animations.added.length, 1);
});
