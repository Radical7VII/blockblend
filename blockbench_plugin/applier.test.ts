// 验证 applier 在连续两次同 id 不同位置的 payload 下走 updated 而非 added
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Mock Blockbench 全局
const cubes = new Map();
const groups = new Map();
let cubeSeq = 0, groupSeq = 0;

class MockCube {
  constructor(opts) {
    this.uuid = `cube_${++cubeSeq}`;
    this.name = opts.name;
    this.from = opts.from;
    this.to = opts.to;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    this.parent = null;
    cubes.set(this.uuid, this);
  }
  addTo(parent, idx) { this.parent = parent; return this; }
  init() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  remove() { cubes.delete(this.uuid); }
}
class MockGroup {
  constructor(opts) {
    this.uuid = `group_${++groupSeq}`;
    this.name = opts.name;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    groups.set(this.uuid, this);
  }
  addTo(parent, idx) { return this; }
  init() { return this; }
  remove() { groups.delete(this.uuid); }
}

globalThis.Cube = MockCube;
globalThis.Group = MockGroup;
globalThis.Format = { id: 'bedrock' };
globalThis.Undo = {
  initEdit() {}, finishEdit() {}, cancelEdit() {},
};
globalThis.Canvas = { updateAll() {}, updateView() {} };
globalThis.Blockbench = { showQuickMessage() {} };
// Cube.all 是 getter
Object.defineProperty(MockCube, 'all', { get: () => [...cubes.values()] });

const { applier } = await import('./applier.ts');

const cubeAt = (x) => ({
  protocol: 'blockblend', version: 1, source: 'blender', scene_id: 's1', scale: 1,
  bones: [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] }],
  cubes: [{
    id: 'pCube1', name: 'Cube', bone: 'bb_root',
    origin: [x, x, x], size: [1,1,1], pivot: [x+0.5, x+0.5, x+0.5],
    rotation: [0,0,0], inflate: 0,
  }],
});

test('连续两次同 id 不同位置 → 第二次应为 updated，不新建', () => {
  cubes.clear(); groups.clear();
  const r1 = applier.apply(cubeAt(0));
  const cubeCountAfter1 = cubes.size;
  assert.equal(cubeCountAfter1, 1, '第一次应创建 1 个 cube');
  assert.equal(r1.applied.cubes, 1);

  const r2 = applier.apply(cubeAt(5));
  const cubeCountAfter2 = cubes.size;
  assert.equal(cubeCountAfter2, 1, '第二次不应新建 cube（应更新已有的）');
  assert.equal(r2.applied.cubes, 1, 'updated 计入 applied.cubes（added+updated）');
});
