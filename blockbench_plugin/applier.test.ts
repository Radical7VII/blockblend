// 验证 applier 在连续两次同 id 不同位置的 payload 下走 updated 而非 added
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Mock Blockbench 全局
const cubes = new Map();
const groups = new Map();
let cubeSeq = 0, groupSeq = 0;

class MockCube {
  constructor(opts) {
    this.type = 'cube';
    this.uuid = `cube_${++cubeSeq}`;
    this.name = opts.name;
    this.from = opts.from;
    this.to = opts.to;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    this.parent = null;
    this.children = [];
    cubes.set(this.uuid, this);
    if (globalThis.Outliner) { Outliner.root.push(this); Outliner.nodes.push(this); }
  }
  addTo(parent, idx) { this.parent = parent; return this; }
  init() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  remove() { cubes.delete(this.uuid); }
}
class MockGroup {
  constructor(opts) {
    this.type = 'group';
    this.uuid = `group_${++groupSeq}`;
    this.name = opts.name;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    this.children = [];
    groups.set(this.uuid, this);
    if (globalThis.Outliner) { Outliner.root.push(this); Outliner.nodes.push(this); }
  }
  addTo(parent, idx) { return this; }
  init() { return this; }
  remove() { groups.delete(this.uuid); }
}

globalThis.Cube = MockCube;
globalThis.Group = MockGroup;
globalThis.Outliner = { root: [], nodes: [], add() {} };
globalThis.Format = { id: 'bedrock' };
globalThis.Undo = {
  initEdit() {}, finishEdit() {}, cancelEdit() {},
};
globalThis.Canvas = { updateAll() {}, updateView() {} };
globalThis.Blockbench = { showQuickMessage() {} };

// 动画 mock:Animation/BoneAnimator/Keyframe
const animations = new Map();
let animSeq = 0;

class MockBoneAnimator {
  constructor(animation, name) {
    this.animation = animation;
    this.name = name;
    this.keyframes = [];
  }
  addKeyframe(data) {
    this.keyframes.push(data);
    return this;
  }
}

class MockAnimation {
  constructor(opts) {
    this.uuid = `anim_${++animSeq}`;
    this.name = opts.name;
    this.length = opts.length;
    this.loop = opts.loop;
    this.animators = {};
    animations.set(this.uuid, this);
  }
  add() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  getBoneAnimator(node) {
    if (!node) return null;
    if (!this.animators[node.uuid]) {
      this.animators[node.uuid] = new MockBoneAnimator(this, node.name);
    }
    return this.animators[node.uuid];
  }
  removeAnimator(uuid) { delete this.animators[uuid]; }
  remove() { animations.delete(this.uuid); }
}

globalThis.Animation = MockAnimation;

// 清理:每次测试前重置
function resetAnimMocks() { animations.clear(); animSeq = 0; }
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

test('BB 原生 group/cube（id == uuid）→ 复用不复制', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  // 预置原生节点：直接构造 MockGroup/MockCube（自动进 Outliner.root）
  const nativeGroup = new MockGroup({ name: 'Arm', origin: [0, 8, 0], rotation: [0, 0, 0] });
  const nativeCube = new MockCube({
    name: 'C', from: [0, 0, 0], to: [1, 1, 1], origin: [0, 0, 0], rotation: [0, 0, 0],
  });
  const p = {
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 's1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
      { id: nativeGroup.uuid, name: 'Arm', parent: 'bb_root', pivot: [0, 8, 0], rotation: [0, 0, 0] },
    ],
    cubes: [{
      id: nativeCube.uuid, name: 'C', bone: nativeGroup.uuid,
      origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0,
    }],
  };
  const r = applier.apply(p);
  assert.equal(r.applied.bones, 1);
  assert.equal(groups.size, 1, '原生 group 复用，不复制新节点');
  assert.equal(cubes.size, 1, '原生 cube 复用，不复制新节点');
  assert.equal(applier.getBoneId(nativeGroup), nativeGroup.uuid, '反查表已绑定原生节点');
  assert.equal(applier.getCubeId(nativeCube), nativeCube.uuid);
  // 再次 apply：幂等，仍不新建
  applier.apply(p);
  assert.equal(groups.size, 1);
  assert.equal(cubes.size, 1);
});

test('挂在 group 下的原生 cube（id == uuid）→ 复用不复制', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  // group 下嵌 cube（用户场景：empty 下的 cube）
  const g = new MockGroup({ name: 'Arm', origin: [0, 8, 0], rotation: [0, 0, 0] });
  const c = new MockCube({
    name: 'C', from: [0, 0, 0], to: [1, 1, 1], origin: [0, 0, 0], rotation: [0, 0, 0],
  });
  g.children.push(c);
  c.parent = g;
  const p = {
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 's1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
      { id: g.uuid, name: 'Arm', parent: 'bb_root', pivot: [0, 8, 0], rotation: [0, 0, 0] },
    ],
    cubes: [{
      id: c.uuid, name: 'C', bone: g.uuid,
      origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0,
    }],
  };
  applier.apply(p);
  assert.equal(groups.size, 1, '原生 group 复用');
  assert.equal(cubes.size, 1, 'group 下的原生 cube 复用，不复制');
  assert.equal(applier.getCubeId(c), c.uuid);
  applier.apply(p);
  assert.equal(cubes.size, 1, '幂等重放仍不新建');
});

test('动画 added 创建 Animation 与 keyframes', () => {
  resetAnimMocks();
  const p = cubeAt(0);
  p.version = 2;
  p.animations = [{
    id: 'Walk', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: {
      bb_root: {
        rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
        position: [{ time: 0.5, value: [1, 0, 0], interpolation: 'step' }],
        scale: [],
      },
    },
  }];
  applier.apply(p);
  assert.equal(animations.size, 1);
  const anim = [...animations.values()][0];
  assert.equal(anim.name, 'Walk');
  // bb_root 无 Group 节点 → getBoneAnimator(undefined) → null → 跳过(不报错)
});

test('动画引用已存在 bone 时创建 animator 与 keyframe', () => {
  resetAnimMocks();
  // 先建一个 bone 为 bb_root 之外的 Empty(需要 Group 存在)
  const p = cubeAt(0);
  p.version = 2;
  p.bones = [
    { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
    { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
  ];
  // id 用 SwingArm:避免与下面 updated 用例的 Swing(y=45)签名相同,
  // 否则 applier.lastPayload 跨测试残留会让 updated 用例首次 apply 被误判为无变化
  p.animations = [{
    id: 'SwingArm', name: 'Swing', length: 1, loop: 'loop', fps: 24,
    bones: {
      uE: {
        rotation: [{ time: 0, value: [0, 45, 0], interpolation: 'linear' }],
        position: [], scale: [],
      },
    },
  }];
  applier.apply(p);
  const anim = [...animations.values()][0];
  const animator = Object.values(anim.animators)[0];
  assert.ok(animator, 'bone uE 应创建 animator');
  assert.equal(animator.keyframes.length, 1);
  assert.equal(animator.keyframes[0].channel, 'rotation');
  assert.equal(animator.keyframes[0].data_points[0].y, 45);
});

test('动画 updated 重建 keyframes 不新建 Animation', () => {
  resetAnimMocks();
  const mk = (val) => ({
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 's1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
      { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
    ],
    cubes: [],
    animations: [{
      id: 'Swing', name: 'Swing', length: 1, loop: 'loop', fps: 24,
      bones: { uE: { rotation: [{ time: 0, value: [0, val, 0], interpolation: 'linear' }], position: [], scale: [] } },
    }],
  });
  applier.apply(mk(45));
  applier.apply(mk(90));
  assert.equal(animations.size, 1, 'updated 不应新建 Animation');
  const anim = [...animations.values()][0];
  const animator = Object.values(anim.animators)[0];
  assert.equal(animator.keyframes[0].data_points[0].y, 90, 'keyframe 值应更新');
});

test('动画 removed 删除 Animation', () => {
  resetAnimMocks();
  const p1 = cubeAt(0);
  p1.version = 2;
  p1.animations = [{ id: 'Walk', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } } }];
  applier.apply(p1);
  assert.equal(animations.size, 1);
  const p2 = cubeAt(0);
  p2.version = 2;
  p2.animations = [];
  applier.apply(p2);
  assert.equal(animations.size, 0, 'removed 应删除 Animation');
});

test('Outliner 未就绪时 apply 返回清晰错误而非崩溃', () => {
  resetAnimMocks();
  const saved = globalThis.Outliner;
  try {
    globalThis.Outliner = undefined;
    const p = cubeAt(0);
    p.version = 2;
    const r = applier.apply(p);
    assert.equal(r.ok, false);
    assert.match(r.error, /工程未就绪/);
  } finally {
    globalThis.Outliner = saved;
  }
});

test('动画引用不存在的 bone → apply 返回 warnings 且下次清空', () => {
  resetAnimMocks();
  const p = cubeAt(0);
  p.version = 2;
  p.animations = [{
    id: 'Ghost', name: 'Ghost', length: 1, loop: 'once', fps: 24,
    bones: {
      missingBone: {
        rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
        position: [], scale: [],
      },
    },
  }];
  const r = applier.apply(p);
  assert.equal(r.ok, true);
  assert.equal(r.warnings.length, 1, '应返回一条跳过警告');
  assert.match(r.warnings[0], /missingBone/);
  // 下次 apply 无跳过 → warnings 清空（不跨测试残留）
  const p2 = cubeAt(0);
  p2.version = 2;
  p2.animations = [];
  const r2 = applier.apply(p2);
  assert.deepEqual(r2.warnings, []);
});
