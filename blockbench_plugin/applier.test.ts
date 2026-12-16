// 验证 applier 在连续两次同 id 不同位置的 payload 下走 updated 而非 added
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Mock Blockbench 全局
const cubes = new Map();
const groups = new Map();
let cubeSeq = 0, groupSeq = 0;

// 真实 CubeFace：uv 是纹理像素矩形，rotation/enabled/texture 逐面独立，
// 只能通过 extend() 局部覆盖（未传的键保持原值）——applier 依赖这个语义
// 来「找不到纹理时不动原纹理」。
const FACE_DIRS = ['north', 'east', 'south', 'west', 'up', 'down'];
class MockCubeFace {
  constructor(direction) {
    this.direction = direction;
    this.uv = [0, 0, 0, 0];
    this.rotation = 0;
    this.enabled = true;
    this.texture = false;
  }
  extend(data) { Object.assign(this, data); }
}

class MockCube {
  constructor(opts) {
    this.type = 'cube';
    this.uuid = `cube_${++cubeSeq}`;
    this.name = opts.name;
    this.from = opts.from;
    this.to = opts.to;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    // 真实 Cube 构造接受 inflate/visibility（CubeOptions）。桩不复制的话
    // 「applier 是否真的应用了它们」永远测不出来——桩比现实宽松正是同类
    // bug 的藏身处（2026-08-13）。
    this.inflate = opts.inflate ?? 0;
    this.visibility = opts.visibility !== false;
    if (opts.mirror_uv !== undefined) this.mirror_uv = opts.mirror_uv;
    if (opts.box_uv !== undefined) this.box_uv = opts.box_uv;
    if (opts.autouv !== undefined) this.autouv = opts.autouv;
    this.parent = null;
    this.children = [];
    // 真实 Cube 构造时六面齐全（默认启用、UV 全 0）
    this.faces = {};
    for (const dir of FACE_DIRS) this.faces[dir] = new MockCubeFace(dir);
    cubes.set(this.uuid, this);
    // 只 push root：真实 Outliner.nodes 是 getter（Project.groups.concat(...)）
    // 可能崩，applier 走 outlinerNodes()/root 树遍历，不读 nodes。
    if (globalThis.Outliner) { Outliner.root.push(this); }
  }
  addTo(parent, idx) { this.parent = parent; return this; }
  init() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  remove() { cubes.delete(this.uuid); Outliner.root = Outliner.root.filter(n => n !== this); }
}
// pose 预览（2026-08-23）：applyExternalPose 写 group.mesh 的
// rotation/position/scale（fix + delta）。真实 mesh 是 THREE.Mesh。
class MockMesh {
  constructor() {
    this.fix_rotation = { x: 0, y: 0, z: 0 };
    this.fix_position = { x: 0, y: 0, z: 0 };
    this.rotation = { x: 0, y: 0, z: 0, set(x, y, z) { this.x = x; this.y = y; this.z = z; } };
    this.position = { x: 0, y: 0, z: 0, set(x, y, z) { this.x = x; this.y = y; this.z = z; } };
    this.scale = { x: 1, y: 1, z: 1, set(x, y, z) { this.x = x; this.y = y; this.z = z; } };
  }
}

class MockGroup {
  constructor(opts) {
    this.type = 'group';
    this.uuid = `group_${++groupSeq}`;
    this.name = opts.name;
    this.origin = opts.origin;
    this.rotation = opts.rotation;
    this.visibility = opts.visibility !== false;
    this.children = [];
    this.mesh = new MockMesh();
    groups.set(this.uuid, this);
    // 只 push root：真实 Outliner.nodes 是 getter（Project.groups.concat(...)）
    // 可能崩，applier 走 outlinerNodes()/root 树遍历，不读 nodes。
    if (globalThis.Outliner) { Outliner.root.push(this); }
  }
  addTo(parent, idx) { this.parent = parent; return this; }
  init() { return this; }
  remove() { groups.delete(this.uuid); Outliner.root = Outliner.root.filter(n => n !== this); }
}

globalThis.Cube = MockCube;
const polyMeshes = new Map();
class MockPolyMesh {
  static get all() { return [...polyMeshes.values()]; }
  constructor(opts) {
    this.type = 'mesh'; this.uuid = `poly_${polyMeshes.size + 1}`;
    this.name = opts.name; this.origin = opts.origin;
    this.rotation = opts.rotation; this.vertices = {}; this.faces = {};
    this.parent = null; this.children = [];
    polyMeshes.set(this.uuid, this); Outliner.root.push(this);
  }
  addTo(parent) { this.parent = parent; return this; }
  init() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  remove() { polyMeshes.delete(this.uuid); Outliner.root = Outliner.root.filter(n => n !== this); }
}
class MockPolyFace { constructor(mesh, data) { Object.assign(this, data); this.mesh = mesh; } }
globalThis.Mesh = MockPolyMesh;
globalThis.MeshFace = MockPolyFace;
globalThis.Group = MockGroup;
globalThis.Outliner = { root: [], nodes: [], add() {} };
globalThis.Format = { id: 'bedrock' };
globalThis.Undo = {
  initEdit() {}, finishEdit() {}, cancelEdit() {},
};
globalThis.Canvas = { updateAll() {}, updateView() {} };
globalThis.Blockbench = { showQuickMessage() {} };
// Project.textures：applier 按 name 查找纹理（Blender 只发材质名）
globalThis.Project = { textures: [] };

// localStorage mock：跨"重启"持久化反查绑定（模拟插件重载后存储仍保留）
const lsStore = new Map();
(globalThis as unknown as { localStorage: unknown }).localStorage = {
  getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
  setItem: (k, v) => void lsStore.set(k, String(v)),
  removeItem: (k) => void lsStore.delete(k),
};

// 动画 mock:Animation/BoneAnimator/Keyframe
const animations = new Map();
let animSeq = 0;

class MockKeyframe {
  constructor(data) {
    this.channel = data.channel;
    this.time = data.time;
    this.interpolation = data.interpolation;
    this.bezier_right_value = data.bezier_right_value;
    this.data_points = data.data_points ?? [{ x: 0, y: 0, z: 0 }];
  }
  set(axis, value) {
    this.data_points[0][axis] = value;
    return this;
  }
}

class MockBoneAnimator {
  constructor(animation, name) {
    this.animation = animation;
    this.name = name;
    this.keyframes = [];
    this.rotation = [];
    this.position = [];
    this.scale = [];
  }
  addKeyframe(data) {
    const kf = data.set ? data : new MockKeyframe(data);
    this.keyframes.push(kf);
    const ch = kf.channel;
    if (ch && this[ch]) this[ch].push(kf);
    return kf;
  }
  addToTimeline() { this.onTimeline = true; return this; }
}

class MockAnimation {
  static selected = null;
  constructor(opts) {
    this.uuid = `anim_${++animSeq}`;
    this.name = opts.name;
    this.length = opts.length;
    this.loop = opts.loop;
    this.snapping = opts.snapping ?? 24;
    this.animators = {};
    animations.set(this.uuid, this);
  }
  add() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  select() { this.selected = true; MockAnimation.selected = this; return this; }
  setLength(len) { this.length = len; }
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
// AnimationItem.all 供 applier.findAnimById 遍历(重启后动画复用持久化绑定)
globalThis.AnimationItem = { get all() { return [...animations.values()]; } };

// 清理:每次测试前重置
function resetAnimMocks() {
  animations.clear();
  animSeq = 0;
  MockAnimation.selected = null;
}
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

test('v4 Mesh 新建与逐角 UV 更新复用同一元素', () => {
  cubes.clear(); groups.clear(); polyMeshes.clear(); Outliner.root = [];
  lsStore.clear(); simulatePluginRestart();
  Format.meshes = true; // MesHY 启用时设 Format.meshes=true
  const item = { id: 'poly1', name: 'Poly', bone: 'bb_root',
    pivot: [0, 0, 0], rotation: [0, 0, 0],
    vertices: { a: [0, 0, 0], b: [1, 0, 0], c: [0, 1, 0] },
    faces: { f0: { vertices: ['a', 'b', 'c'], uv: {
      a: [0, 0], b: [16, 0], c: [0, 16] }, texture: null } },
  };
  const payload = { ...cubeAt(0), scene_id: 'poly-test', version: 4,
    cubes: [], meshes: [item] };
  assert.equal(applier.apply(payload).ok, true);
  const mesh = [...polyMeshes.values()][0];
  assert.deepEqual(mesh.faces.f0.uv.c, [0, 16]);
  const updated = { ...item, faces: { f0: { ...item.faces.f0,
    uv: { ...item.faces.f0.uv, c: [8, 16] } } } };
  assert.equal(applier.apply({ ...payload, meshes: [updated] }).ok, true);
  assert.equal(polyMeshes.size, 1);
  assert.strictEqual([...polyMeshes.values()][0], mesh);
  assert.deepEqual(mesh.faces.f0.uv.c, [8, 16]);
  Format.meshes = false;
});

test('MesHY 未启用时拒绝基岩 Mesh，避免看得见却导不出', () => {
  cubes.clear(); groups.clear(); polyMeshes.clear(); Outliner.root = [];
  lsStore.clear(); simulatePluginRestart();
  Format.meshes = false;
  const payload = { ...cubeAt(0), scene_id: 'poly-no-meshy', version: 4,
    cubes: [], meshes: [{ id: 'm', name: 'M', bone: 'bb_root',
      pivot: [0, 0, 0], rotation: [0, 0, 0],
      vertices: {}, faces: {} }] };
  const r = applier.apply(payload);
  assert.equal(r.ok, false);
  assert.match(r.error, /MesHY/);
});

test('非 Bedrock 格式也能 apply（不要求格式，只要求 Outliner 就绪）', () => {
  // 2026-08-16：去掉 ensureBedrock 的 Format.id==='bedrock' 门禁——apply 用
  // 通用 outliner API（new Group/Cube + addTo('root')），非 Bedrock 工程
  // （Generic 等）开启同步即可连接 BB，无需先切格式。
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear(); simulatePluginRestart();  // 完整重置 applier，避免污染他测
  const saved = globalThis.Format;
  globalThis.Format = { id: 'generic' };
  try {
    const r = applier.apply({ ...cubeAt(0), scene_id: 'nbbedrock-test' });
    assert.equal(r.ok, true, '非 Bedrock 格式不应拒绝 apply');
    assert.equal(cubes.size, 1, '应创建 cube');
  } finally {
    globalThis.Format = saved;
  }
});

// 真实 Blockbench 里 Outliner.nodes 是 getter = Project.groups.concat(
// Project.elements)。非 Bedrock 工程（free/Generic/Image 等）下
// Project.groups/elements 可能不是数组 → getter 内 undefined.concat 抛
// "reading 'concat'"（2026-08-16 实测）。applier 必须不依赖这个 getter，
// 回退 Outliner.root 树遍历。
test('Outliner.nodes getter 崩溃（Project.groups 非数组）时 apply 仍成功', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear(); simulatePluginRestart();
  const savedOutliner = globalThis.Outliner;
  const savedProject = globalThis.Project;
  try {
    (globalThis as any).Outliner = {
      root: [],
      get nodes() {
        throw new TypeError("Cannot read properties of undefined (reading 'concat')");
      },
    };
    (globalThis as any).Project = { groups: undefined, elements: undefined, textures: [] };
    const r = applier.apply({ ...cubeAt(0), scene_id: 'no-groups-test' });
    assert.equal(r.ok, true, 'Outliner.nodes getter 崩溃不应拖垮 apply');
    assert.equal(cubes.size, 1, '回退 root 树遍历应能创建 cube');
  } finally {
    (globalThis as any).Outliner = savedOutliner;
    (globalThis as any).Project = savedProject;
  }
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
  assert.equal(anim.selected, true, 'BB Animation.add(false) 不选中，必须 select');
  assert.equal(animator.onTimeline, true, '必须 addToTimeline 关键帧才上时间轴');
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

test('S2/S3:loop hold + expr/post keyframes + 动画级 Molang 字段落 BB', () => {
  resetAnimMocks();
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const p = cubeAt(0);
  p.version = 2;
  p.scene_id = 's2s3-hold-test';  // 独特 scene_id，避免 lastPayload/animNodes 跨测试残留
  p.bones = [
    { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
    { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
  ];
  p.animations = [{
    id: 'SwingS3', name: 'Swing', length: 1, loop: 'hold', fps: 24,
    anim_time_update: 'query.anim_time + 1',
    bones: { uE: { rotation: [
      { time: 0, value: [0, 45, 0], interpolation: 'linear' },
      { time: 1, expr: { x: 'query.anim_time', y: '0', z: '0' }, post: ['q.speed', 0, 0], interpolation: 'bezier', bezier_right_value: [4, 1, 0] },
      { time: 2, value: [0, 0, 0], post: [0, 90, 0], interpolation: 'step' },
    ], position: [], scale: [] } },
  }];
  applier.apply(p);
  const anim = [...animations.values()][0];
  assert.equal(anim.loop, 'hold', 'BB Animation.loop 三态直通（hold 不再落 once）');
  assert.equal(anim.anim_time_update, 'query.anim_time + 1');
  const animator = Object.values(anim.animators)[0];
  assert.equal(animator.keyframes.length, 3);
  assert.deepEqual(animator.keyframes[0].data_points[0], { x: 0, y: 45, z: 0 });
  const exprKf = animator.keyframes[1];
  assert.equal(exprKf.data_points[0].x, 'query.anim_time', 'molang 表达式原样透传');
  assert.equal(exprKf.data_points[1].x, 'q.speed');
  assert.deepEqual(exprKf.bezier_right_value, [4, 1, 0]);
  const postKf = animator.keyframes[2];
  assert.equal(postKf.data_points.length, 2, '2dp = pre + post 双 data point');
  assert.deepEqual(postKf.data_points[0], { x: 0, y: 0, z: 0 });
  assert.deepEqual(postKf.data_points[1], { x: 0, y: 90, z: 0 });

  // 更新时载荷缺 anim 字段 → 不抹 BB 既有 Molang 字段（旧 BL 兼容）
  const p2 = cubeAt(0);
  p2.version = 2;
  p2.scene_id = p.scene_id;
  p2.bones = p.bones;
  p2.animations = [{
    id: 'SwingS3', name: 'Swing', length: 2, loop: 'loop', fps: 24,
    bones: { uE: { rotation: [
      { time: 0, value: [0, 5, 0], interpolation: 'linear' },
    ], position: [], scale: [] } },
  }];
  applier.apply(p2);
  assert.equal(anim.loop, 'loop');
  assert.equal(anim.anim_time_update, 'query.anim_time + 1',
    '载荷缺省时不清 BB 既有 Molang 字段');
});

test('全量空 animations 不删已有 Animation（关键帧时间轴不同步）', () => {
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
  assert.equal(animations.size, 1, '空 animations 不当全删');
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

test('cube removed 删除 BB cube', () => {
  cubes.clear(); groups.clear();
  const p1 = cubeAt(0);
  p1.scene_id = 'cube-removed-test';  // 独特 scene_id，避免 lastPayload 跨测试残留
  applier.apply(p1);
  assert.equal(cubes.size, 1);
  const p2 = cubeAt(0);
  p2.scene_id = 'cube-removed-test';
  p2.cubes = [];
  applier.apply(p2);
  assert.equal(cubes.size, 0, 'removed cube 应删除');
});

test('bone removed 时 cube 重挂根不丢失', () => {
  cubes.clear(); groups.clear();
  const mk = (withBone) => ({
    protocol: 'blockblend', version: 1, source: 'blender', scene_id: 'bone-removed-test', scale: 1,
    bones: withBone
      ? [
        { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
        { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
      ]
      : [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] }],
    cubes: [{
      id: 'c1', name: 'C', bone: withBone ? 'uE' : 'bb_root',
      origin: [0,0,0], size: [1,1,1], pivot: [0.5,0.5,0.5], rotation: [0,0,0], inflate: 0,
    }],
  });
  applier.apply(mk(true));
  assert.equal(groups.size, 1, 'uE Group 应创建');
  assert.equal(cubes.size, 1);
  const cubeBefore = cubes.values().next().value;
  const ueGroup = [...groups.values()][0];
  assert.equal(cubeBefore.parent, ueGroup, 'cube 应挂在 uE 下');
  // 删除 bone（cube 保留，bone 改 bb_root）
  applier.apply(mk(false));
  assert.equal(groups.size, 0, 'uE Group 应删除');
  assert.equal(cubes.size, 1, 'cube 应保留（不连带丢失）');
  const cubeAfter = cubes.values().next().value;
  assert.equal(cubeAfter.parent, 'root', 'cube 应重挂 outliner 根');
});

// 模拟插件重启：内存节点表/反查表/当前 scene 绑定全清，localStorage 持久化保留。
// 私有字段运行时可直接赋值；用 unknown 索引签名访问，避免 any。
function simulatePluginRestart() {
  const s = applier as unknown as Record<string, unknown>;
  s.lastPayload = null;
  s.cubeNodes = {};
  s.boneNodes = {};
  s.animNodes = {};
  s.cubeIds = new Map();
  s.boneIds = new Map();
  s.animIds = new Map();
  s.idMap = { cubes: {}, bones: {}, anims: {} };
  s.sceneId = null;
  s.persisted = null;
}

// 核心场景：Blender 先建模（payload id = Blender 自动生成的 blockblend_id，
// ≠ BB 节点 uuid）→ 同步一次 → 重启插件 → 再同步。旧实现靠内存反查表连接
// id 与节点，重启后断裂 → 每次重启后第一次同步复制一份。持久化后应复用。
test('重启后 Blender id ≠ 节点 uuid 的正向同步仍复用既有节点', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const p = {
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 'restart-s1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
      { id: 'blenderBone1', name: 'Arm', parent: 'bb_root', pivot: [0, 8, 0], rotation: [0, 0, 0] },
    ],
    cubes: [{
      id: 'blenderCube1', name: 'C', bone: 'blenderBone1',
      origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0,
    }],
  };
  applier.apply(p);
  assert.equal(cubes.size, 1);
  assert.equal(groups.size, 1);
  const firstCube = [...cubes.values()][0];
  assert.notEqual(firstCube.uuid, 'blenderCube1', 'BB 新建节点 uuid 与 Blender id 不同');

  simulatePluginRestart();
  applier.apply(p);
  assert.equal(cubes.size, 1, '重启后复用既有 cube，不复制');
  assert.equal(groups.size, 1, '重启后复用既有 bone，不复制');
  assert.equal(applier.getCubeId(firstCube), 'blenderCube1', '持久化恢复反向绑定');
  assert.equal(applier.getBoneId([...groups.values()][0]), 'blenderBone1');
  // 幂等重放
  applier.apply(p);
  assert.equal(cubes.size, 1);
  assert.equal(groups.size, 1);
});

test('重启后不 apply 直接反向拉取：getCubeId/getBoneId 从持久化恢复', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const p = {
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 'restart-pull-s1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
      { id: 'pullBone1', name: 'Arm', parent: 'bb_root', pivot: [0, 8, 0], rotation: [0, 0, 0] },
    ],
    cubes: [{
      id: 'pullCube1', name: 'C', bone: 'pullBone1',
      origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0,
    }],
  };
  applier.apply(p);
  const cubeA = [...cubes.values()][0];
  const boneA = [...groups.values()][0];
  simulatePluginRestart();
  // 未再 apply（内存表全空）：快照序列化路径直接读 localStorage 恢复绑定
  assert.equal(applier.getCubeId(cubeA), 'pullCube1');
  assert.equal(applier.getBoneId(boneA), 'pullBone1');
});

test('重启后动画复用持久化绑定，不重建 Animation', () => {
  resetAnimMocks();
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const p = cubeAt(0);
  p.scene_id = 'anim-restart-s1';
  p.version = 2;
  p.animations = [{
    id: 'animBlenderId1', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } },
  }];
  applier.apply(p);
  assert.equal(animations.size, 1);
  const animA = [...animations.values()][0];
  assert.equal(applier.getAnimId(animA), 'animBlenderId1');
  simulatePluginRestart();
  applier.apply(p);
  assert.equal(animations.size, 1, '重启后复用既有 Animation，不复制');
  assert.equal(applier.getAnimId(animA), 'animBlenderId1', '重启后反向拉取 id 从持久化恢复');
});

test('动画 id == Animation uuid（BB 原生/拉取后）→ 复用不复制', () => {
  // 清持久化 + applier 状态，避免上个测试的 animNodes/uuid 残留干扰
  lsStore.clear();
  simulatePluginRestart();
  resetAnimMocks();
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  // BB 原生动画：AnimationItem.all 已存在 uuid 节点（M2 动画 id 统一后
  // Blender 推送 id == 拉取时写入的 uuid，必须复用而非新建）
  const native = new MockAnimation({ name: 'Native', length: 1, loop: 'once' });
  const p = cubeAt(0);
  p.scene_id = 'anim-uuid-reuse';
  p.version = 2;
  p.animations = [{
    id: native.uuid, name: 'Native', length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } },
  }];
  applier.apply(p);
  assert.equal(animations.size, 1, 'id == uuid 复用原生 Animation，不复制');
  assert.equal(applier.getAnimId(native), native.uuid, '反查表绑定原生动画');
  applier.apply(p);
  assert.equal(animations.size, 1, '幂等重放仍不新建');
});

test('scene 切换 = 全清重建，不累积复制', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const mk = (sceneId) => ({
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: sceneId, scale: 1,
    bones: [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }],
    cubes: [{
      id: 'sameBlenderId', name: 'C', bone: 'bb_root',
      origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0,
    }],
  });
  applier.apply(mk('iso-a'));
  const cubeA = [...cubes.values()][0];
  applier.apply(mk('iso-b'));
  assert.equal(cubes.size, 1, 'scene 切换 clearAll 重建，不累积');
  const cubeB = [...cubes.values()][0];
  assert.notEqual(cubeB.uuid, cubeA.uuid, '切换后重建出新节点');
  applier.apply(mk('iso-b'));
  assert.equal(cubes.size, 1, '同 scene 幂等，不再新建');
  applier.apply(mk('iso-a'));
  assert.equal(cubes.size, 1, '回切 iso-a 同样重建一次，不累积');
});

// ── BL→BB 增量 payload（deleted 字段存在）────────────────────────────

function fullPayload() {
  return {
    protocol: 'blockblend', version: 3, source: 'blender', scene_id: 's1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
      { id: 'b1', name: 'B', parent: 'bb_root', pivot: [0, 8, 0], rotation: [0, 0, 0] },
      { id: 'b2', name: 'B2', parent: 'bb_root', pivot: [0, 16, 0], rotation: [0, 0, 0] },
    ],
    cubes: [
      { id: 'c1', name: 'C', bone: 'b1', origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0 },
      { id: 'c2', name: 'C2', bone: 'b2', origin: [0, 0, 0], size: [1, 1, 1], pivot: [0.5, 0.5, 0.5], rotation: [0, 0, 0], inflate: 0 },
    ],
    animations: [],
  };
}

test('locator edits reuse the child; empty collection removes it, absent preserves it', () => {
  cubes.clear(); groups.clear(); Outliner.root = [];
  globalThis.Locator = class {
    type = 'locator';
    constructor(props, uuid) { this.uuid = uuid; this.extend(props); }
    extend(props) { Object.assign(this, props); }
    addTo(group) { this.parent = group; group.children.push(this); return this; }
    init() { return this; }
    remove() { this.parent.children = this.parent.children.filter(n => n !== this); }
  };
  try {
    function send(position) {
      const p = fullPayload();
      p.scene_id = 'locator-test';
      if (position !== undefined) p.bones[1].locators = position === null ? [] :
        [{id: 'marker', name: 'tip', position, rotation: [10, 20, 30]}];
      assert.equal(applier.apply(p).ok, true);
    }
    send([1, 2, 3]);
    const g = [...groups.values()].find(g => g.name === 'B');
    const child = g.children[0];
    send([4, 5, 6]);
    assert.deepEqual(child.position, [4, 5, 6]);
    send(undefined);
    assert.equal(g.children[0], child);
    send(null);
    assert.equal(g.children.length, 0);
  } finally {
    delete globalThis.Locator;
  }
});

test('增量 payload：只 upsert 变化对象 + 删 deleted，不差集删除未发送对象', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const full = fullPayload(); full.scene_id = 'inc1';
  applier.apply(full);
  assert.equal(cubes.size, 2, '全量首推创建 2 个 cube');
  assert.equal(groups.size, 2, '2 个 bone');

  // 增量：只移动 c1（b2/c2 未发送），deleted 显式删 b2
  const inc = fullPayload(); inc.scene_id = 'inc1';
  inc.cubes = [{
    id: 'c1', name: 'C', bone: 'b1', origin: [5, 5, 5], size: [1, 1, 1],
    pivot: [5.5, 5.5, 5.5], rotation: [0, 0, 0], inflate: 0,
  }];
  inc.bones = [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }];
  inc.deleted = ['b2', 'c2'];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(cubes.size, 1, 'c2 被显式删除');
  assert.equal(groups.size, 1, 'b2 被显式删除');
  // c1 更新成功（from/to 已按新 origin/size 更新，未被误删）
  const remaining = [...cubes.values()][0];
  assert.deepEqual(remaining.from, [5, 5, 5], 'c1 被更新（upsert 生效）');
});

test('增量 payload 未变化对象不被误删（无差集删除）', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const full = fullPayload(); full.scene_id = 'inc2';
  applier.apply(full);
  assert.equal(cubes.size, 2);

  // 增量只发 c1 变化，b2/c2 不在 payload 也不在 deleted → 必须保留
  const inc = fullPayload(); inc.scene_id = 'inc2';
  inc.cubes = [{
    id: 'c1', name: 'C', bone: 'b1', origin: [2, 2, 2], size: [1, 1, 1],
    pivot: [2.5, 2.5, 2.5], rotation: [0, 0, 0], inflate: 0,
  }];
  inc.bones = [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }];
  inc.deleted = [];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(cubes.size, 2, 'deleted 空 → 未发送对象保留');
  assert.equal(groups.size, 2, 'bone 保留');
});

test('bone 换父（复用路径）→ BB Group 重挂新父，不留在旧父下', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const full = fullPayload(); full.scene_id = 'reparent-test';
  applier.apply(full);
  assert.equal(groups.size, 2);
  const b1 = applier.boneNodes['b1'];
  const b2 = applier.boneNodes['b2'];
  assert.ok(b1 && b2, '两个 bone 都应存在');
  assert.equal(b1.parent, 'root', '初始 b1 挂在根');

  // 增量：b1 换父到 b2（b2 未变化，不在 payload——复用路径必须能校正挂载）
  const inc = fullPayload(); inc.scene_id = 'reparent-test';
  inc.bones = [{
    id: 'b1', name: 'B', parent: 'b2', pivot: [0, 8, 0], rotation: [0, 0, 0],
  }];
  inc.cubes = [];
  inc.deleted = [];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(b1.parent, b2, 'b1 应重挂到 b2 下');
});

test('cube 换父（更新路径）→ BB Cube 重挂新 bone，origin/pivot 应用新值', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const full = fullPayload(); full.scene_id = 'cube-reparent-test';
  applier.apply(full);
  assert.equal(cubes.size, 2);
  const c1 = applier.cubeNodes['c1'];
  const b1 = applier.boneNodes['b1'];
  const b2 = applier.boneNodes['b2'];
  assert.ok(c1 && b1 && b2, 'cube 与两个 bone 都应存在');
  assert.equal(c1.parent, b1, '初始 c1 挂在 b1');

  // 增量：c1 换父到 b2（b2 未变化不在 payload）——pivot/origin 已是 b2 空间
  // 值（BL 端标准 parent 重挂后发新父空间局部坐标），BB 端直接应用不用补偿
  const inc = fullPayload(); inc.scene_id = 'cube-reparent-test';
  inc.cubes = [{
    id: 'c1', name: 'C', bone: 'b2', origin: [5, 5, 5], size: [2, 2, 2],
    pivot: [6, 6, 6], rotation: [10, 0, 0], inflate: 0,
  }];
  inc.bones = [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }];
  inc.deleted = [];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(c1.parent, b2, 'c1 应重挂到 b2 下（不留在旧父）');
  assert.deepEqual(c1.from, [5, 5, 5], 'from = 新 origin');
  assert.deepEqual(c1.to, [7, 7, 7], 'to = origin + size');
  assert.deepEqual(c1.origin, [6, 6, 6], 'pivot 应用新父空间值');
  assert.deepEqual(c1.rotation, [10, 0, 0], 'rotation 应用新父空间值');
  assert.equal(cubes.size, 2, '复用更新路径，不复制新 cube');
});

test('scoped pose preserves animation on untouched bones and clears on playback, edit and sync', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  resetAnimMocks();
  const full = fullPayload(); full.scene_id = 'pose-test';
  applier.apply(full);
  const bone = applier.boneNodes.b1;
  const hat = applier.boneNodes.b2;
  const saved = { Animator: globalThis.Animator, Modes: globalThis.Modes, Timeline: globalThis.Timeline };
  globalThis.Modes = { animate: true };
  globalThis.Timeline = { time: 0, playing: false, setTime(time) { this.time = time; } };
  globalThis.Animator = { open: false, preview() {
    bone.mesh.rotation.set(0, 0, 0);
    hat.mesh.scale.set(0, 0, 0);
  } };
  const pose = {
    frame: 30, time: 1.25,
    bones: { b1: { rotation: [0, 90, 0], position: [1, 2, 3], scale: [1, 2, 1] } },
  };
  const assertCleared = () => {
    Animator.preview();
    applier.applyExternalPose();
    assert.equal(bone.mesh.rotation.y, 0);
    assert.equal(hat.mesh.scale.x, 0);
  };
  try {
    assert.ok(applier.applyPose(pose).ok);
    assert.equal(Timeline.time, 1.25);
    assert.equal(bone.mesh.rotation.y, Math.PI / 2);
    assert.equal(bone.mesh.position.x, 1);
    assert.equal(hat.mesh.scale.x, 0);
    Animator.preview();
    applier.applyExternalPose();
    assert.equal(bone.mesh.rotation.y, Math.PI / 2);
    assert.equal(hat.mesh.scale.x, 0);
    assert.equal(animations.size, 0);

    applier.applyPose({ ...pose, clear: true });
    assertCleared();
    applier.applyPose(pose);
    Timeline.playing = true;
    assertCleared();
    applier.applyTimeline(2);
    assert.equal(Timeline.time, 1.25);
    Timeline.playing = false;
    assertCleared();

    applier.applyPose(pose);
    Modes.animate = false;
    assertCleared();
    Modes.animate = true;
    assertCleared();

    applier.applyPose(pose);
    assert.ok(applier.apply(full).ok);
    assertCleared();
    applier.applyTimeline(2);
    assert.equal(Timeline.time, 2);
  } finally {
    Object.assign(globalThis, saved);
    resetAnimMocks();
  }
});

test('selection resolves stable ids, opens parents and refreshes the transformer', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const full = fullPayload(); full.scene_id = 'selection-test';
  assert.ok(applier.apply(full).ok);
  const bone = applier.boneNodes.b1;
  const cube = applier.cubeNodes.c1;
  const mesh = new MockPolyMesh({ name: 'poly', origin: [0, 0, 0], rotation: [0, 0, 0] });
  applier.meshIds.set(mesh, 'stable-mesh');
  applier.meshNodes['stable-mesh'] = mesh;
  mesh.parent = bone;
  let opened = 0;
  let updates = 0;
  bone.openUp = () => opened++;
  const oldTransformer = globalThis.Transformer;
  Outliner.selected = [];
  MockGroup.multi_selected = [];
  globalThis.Transformer = { updateSelection() { updates++; } };
  try {
    assert.ok(applier.applySelection({ bones: ['b1'], cubes: ['c1'], meshes: ['stable-mesh'] }).ok);
    assert.deepEqual(Outliner.selected, [cube, mesh]);
    assert.deepEqual(MockGroup.multi_selected, [bone]);
    assert.deepEqual(applier.getStateSnapshot().selection,
      { bones: ['b1'], cubes: ['c1'], meshes: ['stable-mesh'] });
    assert.equal(opened, 3);
    applier.applySelection({});
    assert.deepEqual(Outliner.selected, []);
    assert.equal(bone.selected, false);
    assert.equal(cube.selected, false);
    assert.equal(mesh.selected, false);
    assert.equal(updates, 2);
  } finally {
    delete Outliner.selected;
    delete MockGroup.multi_selected;
    globalThis.Transformer = oldTransformer;
    polyMeshes.clear();
  }
});

test('applyPose 非法 bone 不报错', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  const r = applier.applyPose({
    frame: 1, time: 0,
    bones: { x: { rotation: [0, 0, 0], position: [0, 0, 0], scale: [1, 1, 1] } },
  });
  assert.equal(r.ok, true);
});

test('增量动画：只有 deleted 里的动画被删，未发送动画保留', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  resetAnimMocks();
  const full = fullPayload(); full.scene_id = 'inc3';
  full.animations = [
    { id: 'a1', name: 'Walk', length: 1, loop: 'once', fps: 24, bones: {} },
    { id: 'a2', name: 'Run', length: 1, loop: 'once', fps: 24, bones: {} },
  ];
  applier.apply(full);
  assert.equal(animations.size, 2);

  const inc = fullPayload(); inc.scene_id = 'inc3';
  inc.animations = [];
  inc.deleted = ['a2'];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(animations.size, 1, 'a2 被删，a1 保留');
});

// ── 插件重载 + 增量：父/子/动画引用的 bone 回退（2026-08-13 回归）──────
//
// BB 插件重载后内存表（boneNodes）清空，但 BL 端不感知（_sent_fps 仍在），
// 继续发**增量**——增量只含变化对象，未变化的父 bone 不在 payload 里。
// 旧实现里父/子引用只查 this.boneNodes（对象自身的复用链有 uuid/idMap 三级
// 回退，父引用没有）→ miss → addTo('root') → 整个层级被摘挂到 outliner 根。

test('重载后增量：cube 的父 bone 不在 payload 里也不摘挂到根', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear();
  simulatePluginRestart();
  const full = fullPayload(); full.scene_id = 'reload-inc-cube';
  applier.apply(full);
  assert.equal(groups.size, 2);
  const boneB1 = [...groups.values()].find((g) => g.name === 'B');
  const cubeC1 = [...cubes.values()].find((c) => c.name === 'C');
  assert.equal(cubeC1.parent, boneB1, '首推后 c1 挂在 b1 下');

  // 插件重载：内存表清空，localStorage 的 idMap 保留
  simulatePluginRestart();
  // Blender 侧只移动了 c1 → 增量只含 c1，父 bone b1 未变化、不在 payload
  const inc = fullPayload(); inc.scene_id = 'reload-inc-cube';
  inc.bones = [];
  inc.cubes = [{
    id: 'c1', name: 'C', bone: 'b1', origin: [7, 7, 7], size: [1, 1, 1],
    pivot: [7.5, 7.5, 7.5], rotation: [0, 0, 0], inflate: 0,
  }];
  inc.deleted = [];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(cubes.size, 2, '重载后增量不复制 cube');
  const c1After = [...cubes.values()].find((c) => c.name === 'C');
  assert.deepEqual(c1After.from, [7, 7, 7], 'c1 已更新');
  assert.equal(c1After.parent, boneB1, 'c1 仍挂在 b1 下，未被摘到 root');
});

test('重载后增量：bone 的父 bone 不在 payload 里也不摘挂到根', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear();
  simulatePluginRestart();
  const full = fullPayload(); full.scene_id = 'reload-inc-bone';
  // b2 挂到 b1 下，构造真正的多级父链
  full.bones[2].parent = 'b1';
  applier.apply(full);
  const boneB1 = [...groups.values()].find((g) => g.name === 'B');
  const boneB2 = [...groups.values()].find((g) => g.name === 'B2');
  assert.equal(boneB2.parent, boneB1, '首推后 b2 挂在 b1 下');

  simulatePluginRestart();
  // 只旋转 b2 → 增量只含 b2，父 b1 未变化、不在 payload
  const inc = fullPayload(); inc.scene_id = 'reload-inc-bone';
  inc.bones = [{ id: 'b2', name: 'B2', parent: 'b1', pivot: [0, 16, 0], rotation: [0, 45, 0] }];
  inc.cubes = [];
  inc.deleted = [];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.equal(groups.size, 2, '重载后增量不复制 bone');
  const b2After = [...groups.values()].find((g) => g.name === 'B2');
  assert.deepEqual(b2After.rotation, [0, 45, 0], 'b2 已更新');
  assert.equal(b2After.parent, boneB1, 'b2 仍挂在 b1 下，未被摘到 root');
});

test('重载后增量：动画引用未变化 bone 的通道不丢 keyframe', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear();
  resetAnimMocks();
  simulatePluginRestart();
  const full = fullPayload(); full.scene_id = 'reload-inc-anim';
  applier.apply(full);
  const boneB1 = [...groups.values()].find((g) => g.name === 'B');

  simulatePluginRestart();
  // 纯动画编辑：增量 bones 为空，但动画通道引用 b1（BL 端动画全量序列化）
  const inc = fullPayload(); inc.scene_id = 'reload-inc-anim';
  inc.bones = [];
  inc.cubes = [];
  inc.deleted = [];
  inc.animations = [{
    id: 'a1', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: {
      b1: {
        rotation: [{ time: 0, value: [0, 30, 0], interpolation: 'linear' }],
        position: [], scale: [],
      },
    },
  }];
  const r = applier.apply(inc);
  assert.equal(r.ok, true);
  assert.deepEqual(r.warnings, [], 'bone 经持久化反查命中，不应报「bone 不存在」');
  assert.equal(animations.size, 1);
  const anim = [...animations.values()][0];
  const animator = anim.getBoneAnimator(boneB1);
  assert.equal(animator.keyframes.length, 1, 'keyframe 未丢失');
  assert.deepEqual(animator.keyframes[0].data_points[0], { x: 0, y: 30, z: 0 });
});

// ── BL→BB 正向 UV / 纹理（协议 cube.uv / texture / texture_size）────────
//
// 旧实现完全忽略这三个字段：用户在 Blender 展好的 UV、指定的材质，一个字节
// 都到不了 Blockbench。以下测试锁定新语义，其中「uv 为 null 不碰面数据」是
// 最关键的一条（否则纯几何同步会抹掉 BB 侧已展好的 UV）。

function uvPayload(sceneId, uv, texture = null, x = 0) {
  return {
    protocol: 'blockblend', version: 3, source: 'blender', scene_id: sceneId, scale: 1,
    bones: [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }],
    cubes: [{
      id: 'uvCube', name: 'Cube', bone: 'bb_root',
      origin: [x, 0, 0], size: [1, 1, 1], pivot: [0, 0, 0], rotation: [0, 0, 0], inflate: 0,
      uv, texture, texture_size: texture ? [64, 64] : null,
    }],
    animations: [],
  };
}

const fullUV = () => ({
  north: { uv: [0, 0, 4, 4], rotation: 0 },
  east: { uv: [4, 0, 8, 4], rotation: 90 },
  south: { uv: [8, 0, 12, 4], rotation: 0 },
  west: { uv: [12, 0, 16, 4], rotation: 180 },
  up: { uv: [0, 4, 4, 8], rotation: 0 },
  down: { uv: [4, 4, 8, 8], rotation: 270 },
});

function resetUvEnv() {
  cubes.clear(); groups.clear(); resetAnimMocks();
  Outliner.root = []; Outliner.nodes = [];
  Project.textures = [];
}

test('新建 cube：payload uv 写入六面 uv/rotation 且全部启用', () => {
  resetUvEnv();
  const r = applier.apply(uvPayload('uv-add', fullUV()));
  assert.equal(r.ok, true);
  const cube = [...cubes.values()][0];
  assert.deepEqual(cube.faces.north.uv, [0, 0, 4, 4]);
  assert.equal(cube.faces.north.rotation, 0);
  assert.deepEqual(cube.faces.east.uv, [4, 0, 8, 4]);
  assert.equal(cube.faces.east.rotation, 90);
  assert.deepEqual(cube.faces.down.uv, [4, 4, 8, 8]);
  assert.equal(cube.faces.down.rotation, 270);
  for (const dir of FACE_DIRS) assert.equal(cube.faces[dir].enabled, true, `${dir} 应启用`);
});

test('payload uv 缺少某面 → 该面 enabled=false，其余面照常写入', () => {
  resetUvEnv();
  const uv = fullUV();
  delete uv.up; delete uv.down;
  applier.apply(uvPayload('uv-partial', uv));
  const cube = [...cubes.values()][0];
  assert.equal(cube.faces.up.enabled, false, '未出现在 uv 里的面 = 禁用');
  assert.equal(cube.faces.down.enabled, false);
  assert.deepEqual(cube.faces.up.uv, [0, 0, 0, 0], '禁用面不写 UV');
  assert.equal(cube.faces.north.enabled, true);
  assert.deepEqual(cube.faces.north.uv, [0, 0, 4, 4]);
});

test('uv 为 null → BB 已有面数据完全不变（不清空用户在 BB 展好的 UV）', () => {
  resetUvEnv();
  applier.apply(uvPayload('uv-null', fullUV()));
  const cube = [...cubes.values()][0];
  // 模拟用户随后在 BB 里手工展 UV / 关掉一面 / 挂了张贴图
  cube.faces.north.extend({ uv: [1, 2, 3, 4], rotation: 180, texture: 'tex_manual' });
  cube.faces.up.extend({ enabled: false });
  const before = JSON.parse(JSON.stringify(cube.faces));

  // 纯几何同步：Blender 对象没有 UV 层 → uv/texture 均为 null，位置变了走 updated
  const r = applier.apply(uvPayload('uv-null', null, null, 5));
  assert.equal(r.ok, true);
  assert.deepEqual(cube.from, [5, 0, 0], '几何仍然应用（确认确实走了 updateCube）');
  assert.deepEqual(JSON.parse(JSON.stringify(cube.faces)), before, 'uv 为 null 时面数据必须一字不动');
});

test('纯平移 push（uv 没变）→ 面数据一字不动（几何-only 幂等，2026-09-06）', () => {
  resetUvEnv();
  applier.apply(uvPayload('uv-move-idem', fullUV()));
  const cube = [...cubes.values()][0];
  // 用户在 BB 手工 per-face 编辑（uv/rotation/启用）——BB 私产，同步不得复位
  cube.faces.north.extend({ uv: [9, 9, 10, 10], rotation: 45 });
  cube.faces.west.extend({ enabled: false });
  const before = JSON.parse(JSON.stringify(cube.faces));

  // BL 只平移 cube（origin/pivot x+5），uv 一字节没变 → 跳过面数据
  const r = applier.apply(uvPayload('uv-move-idem', fullUV(), null, 5));
  assert.equal(r.ok, true);
  assert.deepEqual(cube.from, [5, 0, 0], '几何仍应用');
  assert.deepEqual(JSON.parse(JSON.stringify(cube.faces)), before,
    '平移同步不得复位 BB 手工 per-face UV/启用（移动不该动 UV）');
});

test('texture 名在 Project.textures 里找得到 → 指派给启用面', () => {
  resetUvEnv();
  Project.textures = [{ name: 'skin', uuid: 'tex_skin', width: 64, height: 64 }];
  const uv = fullUV();
  delete uv.down;
  const r = applier.apply(uvPayload('uv-tex-hit', uv, 'skin'));
  const cube = [...cubes.values()][0];
  assert.equal(cube.faces.north.texture, 'tex_skin');
  assert.equal(cube.faces.up.texture, 'tex_skin');
  assert.equal(cube.faces.down.enabled, false, '禁用面 enabled=false');
  assert.equal(cube.faces.down.texture, null, '禁用面设 texture=null 供 Blockbench updateFaces 剔除');
  assert.deepEqual(r.warnings, [], '命中不应有 warning');
});

test('Blender material switches update assigned faces without overwriting a manual BB face', () => {
  resetUvEnv();
  Project.textures = [{name: 'a', uuid: 'first'}, {name: 'b', uuid: 'next'}];
  applier.apply(uvPayload('switch', fullUV(), 'a'));
  const cube = [...cubes.values()][0];
  cube.faces.north.extend({texture: 'manual'});
  applier.apply(uvPayload('switch', fullUV(), 'b'));
  assert.equal(cube.faces.north.texture, 'manual');
  assert.equal(cube.faces.south.texture, 'next');
});

test('texture 名找不到 → 保留原有纹理，不清空不报错，只给一条 warning', () => {
  resetUvEnv();
  Project.textures = [{ name: 'other', uuid: 'tex_other', width: 64, height: 64 }];
  applier.apply(uvPayload('uv-tex-miss', fullUV(), 'skin'));
  const cube = [...cubes.values()][0];
  cube.faces.north.extend({ texture: 'tex_manual' });

  // 第二次 payload 必须带真实的 uv 变化才会重走面写入（2026-09-06 幂等
  // 跳过：几何-only push 不重写面数据）——这里 north uv 变了 = BL 真编辑过 UV。
  const next = fullUV();
  next.north = { uv: [16, 16, 20, 20], rotation: 90 };
  const r = applier.apply(uvPayload('uv-tex-miss', next, 'skin', 5));
  assert.equal(r.ok, true, '找不到纹理不应报错');
  assert.equal(cube.faces.north.texture, 'tex_manual', '面自带纹理必须保留（不覆盖）');
  assert.deepEqual(cube.faces.north.uv, [16, 16, 20, 20], 'uv 真变 → 照常应用');
  assert.equal(r.warnings.length, 1, '每个缺失纹理名只提示一次（重写时去重）');
  assert.match(r.warnings[0], /skin/);
});

test('更新路径同样应用 uv（第二次 payload 改 UV 生效）', () => {
  resetUvEnv();
  applier.apply(uvPayload('uv-update', fullUV()));
  const cube = [...cubes.values()][0];
  const next = fullUV();
  next.north = { uv: [16, 16, 20, 20], rotation: 90 };
  delete next.south;
  applier.apply(uvPayload('uv-update', next, null, 5));
  assert.equal(cubes.size, 1, '不应新建 cube');
  assert.deepEqual(cube.faces.north.uv, [16, 16, 20, 20]);
  assert.equal(cube.faces.north.rotation, 90);
  assert.equal(cube.faces.south.enabled, false, '本次未发送的面被禁用');
});

// ── inflate / visibility（Blender 原生属性 → BB）─────────────────────

function cubeWith(extra) {
  return {
    protocol: 'blockblend', version: 3, source: 'blender',
    scene_id: 'nativeprops', scale: 1,
    bones: [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }],
    cubes: [Object.assign({
      id: 'np1', name: 'C', bone: 'bb_root', origin: [0, 0, 0], size: [8, 8, 8],
      pivot: [4, 4, 4], rotation: [0, 0, 0], inflate: 0, uv: null,
      texture: null, texture_size: null,
    }, extra)],
    animations: [],
  };
}

test('inflate 应用到新建与更新两条路径', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear(); simulatePluginRestart();
  applier.apply(cubeWith({ inflate: 2.5 }));
  let cube = [...cubes.values()][0];
  assert.equal(cube.inflate, 2.5, '新建路径应用 inflate');
  applier.apply(cubeWith({ inflate: -1 }));
  cube = [...cubes.values()][0];
  assert.equal(cube.inflate, -1, '更新路径应用 inflate（负值 = 内缩）');
});

test('visibility 应用；字段缺失按可见处理（旧端兼容）', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear(); simulatePluginRestart();
  applier.apply(cubeWith({ visibility: false }));
  let cube = [...cubes.values()][0];
  assert.equal(cube.visibility, false, 'Blender 里隐藏 → BB 不可见');

  applier.apply(cubeWith({ visibility: true }));
  cube = [...cubes.values()][0];
  assert.equal(cube.visibility, true, '取消隐藏 → BB 可见');

  // 旧端不发 visibility：绝不能当成 false 把所有 cube 藏起来
  applier.apply(cubeWith({}));
  cube = [...cubes.values()][0];
  assert.equal(cube.visibility, true, 'visibility 缺失必须按可见处理');
});

test('reload: explicit deletion resolves persisted cube and animation IDs', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0);
  p.scene_id = 'reload-deletion-regression';
  p.animations = [{ id: 'anim-delete', name: 'Walk', length: 1, loop: 'once', fps: 24, bones: {} }];
  assert.equal(applier.apply(p).ok, true);
  assert.equal(cubes.size, 1);
  assert.equal(animations.size, 1);
  simulatePluginRestart();
  assert.equal(applier.apply({ ...p, bones: [], cubes: [], animations: [], deleted: ['pCube1', 'anim-delete'] }).ok, true);
  assert.equal(cubes.size, 0);
  assert.equal(animations.size, 0);
});

test('full alignment after incremental retains the complete deletion baseline', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0);
  p.scene_id = 'full-after-incremental';
  p.cubes.push({ ...p.cubes[0], id: 'other-cube' });
  applier.apply(p);
  applier.apply({ ...p, bones: [], cubes: [{ ...p.cubes[0], origin: [2,2,2] }], deleted: [] });
  applier.apply({ ...p, cubes: [] });
  assert.equal(cubes.size, 0, 'full delete must include untouched cubes from before incremental');
});

test('animation sync includes animations in both undo snapshots', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const initial = Undo.initEdit, finish = Undo.finishEdit;
  const snapshots = [];
  Undo.initEdit = aspects => snapshots.push(aspects);
  Undo.finishEdit = (_name, aspects) => snapshots.push(aspects);
  try {
    const p = cubeAt(0);
    p.scene_id = 'animation-undo';
    p.animations = [{ id: 'undo-anim', name: 'Walk', length: 1, loop: 'once', fps: 24, bones: {} }];
    assert.equal(applier.apply(p).ok, true);
    assert.equal(snapshots[0].animations.length, 0);
    assert.equal(snapshots[1].animations.length, 1);
  } finally {
    Undo.initEdit = initial; Undo.finishEdit = finish;
  }
});

test('reload: same imported IDs in a new Blender scene reuse current project nodes', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0); p.scene_id = 'before-reimport';
  p.animations = [{ id: 'stable-anim', name: 'Walk', length: 1, loop: 'once', fps: 24, bones: {} }];
  applier.apply(p);
  const cube = [...cubes.values()][0];
  simulatePluginRestart();
  assert.equal(applier.apply({ ...p, scene_id: 'after-reimport' }).ok, true);
  assert.equal(cubes.size, 1);
  assert.equal([...cubes.values()][0], cube);
  assert.equal(animations.size, 1);
});

test('reload: incremental persistence retains untouched object bindings', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0); p.scene_id = 'partial-persistence';
  p.cubes.push({ ...p.cubes[0], id: 'untouched' });
  applier.apply(p);
  simulatePluginRestart();
  applier.apply({ ...p, bones: [], cubes: [p.cubes[0]], deleted: [] });
  simulatePluginRestart();
  applier.apply(p);
  assert.equal(cubes.size, 2);
});


test('incremental scene change never removes geometry omitted from the message', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0); p.scene_id = 'scene-before';
  applier.apply(p);
  const cube = [...cubes.values()][0];
  applier.apply({ ...p, scene_id: 'scene-after', bones: [], cubes: [], deleted: [],
    animations: [{ id: 'new-anim', name: 'Walk', length: 1, loop: 'once', fps: 24, bones: {} }] });
  assert.equal(cubes.size, 1);
  assert.equal([...cubes.values()][0], cube);
});


test('explicit animation duration can grow, shrink below keys, and become zero', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0); p.scene_id = 'animation-duration';
  p.bones.push({ id: 'duration-bone', name: 'Bone', parent: 'bb_root', pivot: [0,0,0], rotation: [0,0,0] });
  p.animations = [{ id: 'duration', name: 'Walk', length: 4, loop: 'once', fps: 24,
    bones: { 'duration-bone': { rotation: [{ time: 2, value: [0,45,0], interpolation: 'linear' }], position: [], scale: [] } } }];
  applier.apply(p);
  const a = [...animations.values()][0];
  a.setLength = length => { a.length = Math.max(2, length); };
  for (const length of [6, 0.5, 0]) {
    applier.apply({ ...p, bones: [], cubes: [], deleted: [], animations: [{ ...p.animations[0], length }] });
    assert.equal(a.length, length);
    assert.equal(Object.values(a.animators)[0].rotation[0].time, 2);
    assert.equal(animations.size, 1);
  }
});

// ── Phase 2 视觉保真 + P0 工程绑定/幂等/多标签回归 ──────────────────────

test('Canvas 刷新序：骨骼变更先 updateAllBones→updateAll→updateVisibility→gizmo→preview；单盒增量走定向 updateView', () => {
  cubes.clear(); groups.clear(); polyMeshes.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const savedCanvas = globalThis.Canvas;
  const savedAnimator = globalThis.Animator;
  const savedTransformer = globalThis.Transformer;
  const events: string[] = [];
  globalThis.Canvas = {
    updateAllBones() { events.push('updateAllBones'); },
    updateAll() { events.push('updateAll'); },
    updateView(opts) { events.push(`updateView:${opts.elements.length}:faces=${opts.element_aspects.faces}`); },
    updateVisibility() { events.push('updateVisibility'); },
  };
  globalThis.Transformer = { updateSelection() { events.push('gizmo'); } };
  globalThis.Animator = { open: true, preview() { events.push('preview'); } };
  try {
    const p = fullPayload();
    p.scene_id = 'canvas-order';
    applier.apply(p);
    assert.deepEqual(events, ['updateAllBones', 'updateAll', 'updateVisibility', 'gizmo', 'preview']);

    // 单盒纯几何增量（附带未变化父骨 b1）：不重算骨骼、不走全量 updateAll，改走定向 updateView
    events.length = 0;
    const inc = {
      ...p,
      bones: [p.bones[1]], // 未变化的 b1 锚点
      cubes: [{ ...p.cubes[0], origin: [3, 0, 0] }],
      deleted: [],
    };
    applier.apply(inc);
    assert.deepEqual(events, ['updateView:1:faces=false', 'updateVisibility', 'gizmo', 'preview']);

    // 删除动画时在动画模式下仍触发 Animator.preview()，不让骨骼冻在已删动作的末帧
    p.animations = [{ id: 'a-del', name: 'Walk', length: 1, loop: 'once', fps: 30, bones: {} }];
    applier.apply({ ...p, bones: [], cubes: [], deleted: [], animations: p.animations });
    events.length = 0;
    applier.apply({ ...p, bones: [], cubes: [], deleted: ['a-del'], animations: [] });
    assert.deepEqual(events, ['preview']);
  } finally {
    globalThis.Canvas = savedCanvas;
    globalThis.Animator = savedAnimator;
    globalThis.Transformer = savedTransformer;
  }
});

test('Cube mirror_uv / box_uv / autouv 与禁用面重启用（texture: null → false）', () => {
  resetUvEnv(); lsStore.clear(); simulatePluginRestart();
  const uv = fullUV();
  delete uv.west;
  const p = uvPayload('uv-box-mirror', uv);
  p.cubes[0].mirror = true;
  applier.apply(p);
  const cube = [...cubes.values()][0];
  assert.equal(cube.mirror_uv, true);
  assert.equal(cube.box_uv, false, '显式 per-face UV 必须关闭 box_uv，防 Bedrock 十字布局覆盖');
  assert.equal(cube.autouv, 0, '显式 per-face UV 关闭 autouv');
  assert.equal(cube.faces.west.enabled, false);
  assert.equal(cube.faces.west.texture, null);

  // 模拟在 BB 里重新打开了 box_uv，随后 BL 修改 UV 并重新启用 west（无匹配纹理）
  cube.box_uv = true;
  const p2 = uvPayload('uv-box-mirror', fullUV());
  p2.cubes[0].mirror = false;
  applier.apply(p2);
  assert.equal(cube.mirror_uv, false);
  assert.equal(cube.box_uv, false);
  assert.equal(cube.faces.west.enabled, true);
  assert.equal(cube.faces.west.texture, false, '重启用原 texture=null 的面必须恢复为 false 才可见');
});

test('PolyMesh 解析纹理名、深拷贝 UV、原地更新容器并清理失效 mesh_selection', () => {
  cubes.clear(); groups.clear(); polyMeshes.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart();
  Format.meshes = true;
  Project.textures = [{ name: 'skin.png', uuid: 'tex_skin_uuid', width: 64, height: 64 }];
  Project.mesh_selection = {};
  try {
    const item = {
      id: 'poly-tex', name: 'Poly', bone: 'bb_root',
      pivot: [0, 0, 0], rotation: [0, 0, 0],
      vertices: { a: [0, 0, 0], b: [2, 0, 0], c: [0, 2, 0], d: [2, 2, 0] },
      faces: { f0: { vertices: ['a', 'b', 'c'], uv: { a: [0, 0], b: [8, 0], c: [0, 8] }, texture: 'skin.png' } },
    };
    const p = { ...cubeAt(0), scene_id: 'poly-safe', version: 4, cubes: [], meshes: [item] };
    assert.equal(applier.apply(p).ok, true);
    const mesh = [...polyMeshes.values()][0];
    assert.equal(mesh.faces.f0.texture, 'tex_skin_uuid', '按纹理名解析到 Project.textures uuid');
    // 深拷贝：修改 mesh.faces.f0.uv 不污染输入载荷
    mesh.faces.f0.uv.a[0] = 99;
    assert.deepEqual(item.faces.f0.uv.a, [0, 0]);
    // 预设 mesh_selection 包含即将被删的顶点 d 与面 f_gone
    Project.mesh_selection[mesh.uuid] = { vertices: ['a', 'd'], faces: ['f0', 'f_gone'], edges: [['a', 'd'], ['a', 'b']] };
    const vertsRef = mesh.vertices;
    const facesRef = mesh.faces;
    const item2 = {
      ...item,
      vertices: { a: [0, 0, 0], b: [2, 0, 0], c: [0, 2, 0] },
      faces: { f0: { vertices: ['a', 'b', 'c'], uv: { a: [1, 1], b: [8, 0], c: [0, 8] }, texture: 'skin.png' } },
    };
    assert.equal(applier.apply({ ...p, meshes: [item2] }).ok, true);
    assert.strictEqual(mesh.vertices, vertsRef, '原地更新 vertices 对象，兼容只读 getter');
    assert.strictEqual(mesh.faces, facesRef, '原地更新 faces 对象，兼容只读 getter');
    assert.deepEqual(Project.mesh_selection[mesh.uuid], {
      vertices: ['a'], faces: ['f0'], edges: [['a', 'b']],
    }, '失效选区键被清理');
  } finally {
    Format.meshes = false;
    delete Project.mesh_selection;
  }
});

test('动画多条推送保留用户当前选中动画并同步 snapping=fps', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const p = cubeAt(0);
  p.scene_id = 'anim-preserve-sel';
  p.animations = [
    { id: 'a1', name: 'Idle', length: 1, loop: 'loop', fps: 30, bones: {} },
    { id: 'a2', name: 'Walk', length: 2, loop: 'once', fps: 60, bones: {} },
  ];
  applier.apply(p);
  const [idle, walk] = [...animations.values()];
  assert.equal(MockAnimation.selected, idle, '初始无选中时选第一条，不跳到最后一条');
  // 用户在 BB 切到 Walk 后再推一次更新
  walk.select();
  p.animations[0] = { ...p.animations[0], length: 1.5 };
  applier.apply(p);
  assert.equal(MockAnimation.selected, walk, '推送其它动画不得劫持用户选中的 Walk');
  assert.equal(applier.selectAnimation('a1').ok, true, 'selectAnimation 支持从 animNodes 直接命中');
  assert.equal(MockAnimation.selected, idle);
});

test('P0 工程绑定：409 project_mismatch / revision_stale / request_id 幂等 / force_rebind / 多标签隔离', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const savedProject = globalThis.Project;
  try {
    globalThis.Project = { uuid: 'proj-A', name: 'ModelA', textures: [] };
    const p1 = { ...cubeAt(0), scene_id: 'bind-s1', request_id: 'req-1' };
    const r1 = applier.apply(p1);
    assert.equal(r1.ok, true);
    assert.equal(r1.project_id, 'proj-A');
    assert.equal(r1.revision, 1);
    assert.ok(r1.session_id);

    // 同一 request_id 超时重试（即使带旧 base_revision=0）→ 200 duplicate:true，revision 不涨
    const dup = applier.apply({ ...p1, base_revision: 0, request_id: 'req-1' });
    assert.equal(dup.ok, true);
    assert.equal(dup.duplicate, true);
    assert.equal(dup.revision, 1);

    // 过期 base_revision（同 session_id）→ 409 revision_stale
    const stale = applier.apply({
      ...cubeAt(2), scene_id: 'bind-s1',
      target_project_id: 'proj-A', target_session_id: r1.session_id,
      base_revision: 0, request_id: 'req-2',
    });
    assert.equal(stale.ok, false);
    assert.equal(stale.status, 409);
    assert.equal(stale.code, 'revision_stale');

    // 不同 target_session_id（模拟 BB 重载）不误报 revision_stale
    const afterRestart = applier.apply({
      ...cubeAt(2), scene_id: 'bind-s1',
      target_project_id: 'proj-A', target_session_id: 'old-session',
      base_revision: 0, request_id: 'req-3',
    });
    assert.equal(afterRestart.ok, true);
    assert.equal(afterRestart.revision, 2);

    // 切到工程 Tab B：旧 target_project_id=proj-A → 409 project_mismatch，且不污染 Tab B
    globalThis.Project = { uuid: 'proj-B', name: 'ModelB', textures: [] };
    cubes.clear(); Outliner.root = [];
    const mismatch = applier.apply({
      ...cubeAt(9), scene_id: 'bind-s1',
      target_project_id: 'proj-A', request_id: 'req-4',
    });
    assert.equal(mismatch.ok, false);
    assert.equal(mismatch.status, 409);
    assert.equal(mismatch.code, 'project_mismatch');
    assert.equal(mismatch.project_id, 'proj-B');
    assert.equal(cubes.size, 0, '工程不匹配时不得写入 Tab B');

    // force_rebind 绕过冲突并绑定到 Tab B
    const forced = applier.apply({
      ...cubeAt(9), scene_id: 'bind-s1',
      target_project_id: 'proj-A', base_revision: 99,
      force_rebind: true, request_id: 'req-5',
    });
    assert.equal(forced.ok, true);
    assert.equal(forced.project_id, 'proj-B');
    assert.equal(forced.revision, 1);
    assert.equal(cubes.size, 1);
  } finally {
    globalThis.Project = savedProject;
  }
});

test('BB 手动删除 cube 后，后续同步自动重建而不静默修改游离对象', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart();
  const p = cubeAt(0); p.scene_id = 'deleted-in-bb';
  applier.apply(p);
  assert.equal(cubes.size, 1);
  const oldCube = [...cubes.values()][0];
  // 用户在 Blockbench 手动删除该 cube
  oldCube.remove();
  assert.equal(cubes.size, 0);
  // Blender 再次推送该 cube 更新
  const r = applier.apply(cubeAt(5));
  assert.equal(r.ok, true);
  assert.equal(cubes.size, 1, '失效缓存节点已被淘汰并重建');
  assert.notStrictEqual([...cubes.values()][0], oldCube);
});

test('Undo 快照包含 groups 与新建后的 elements，且完全无变化时不产生空 Undo 步', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; lsStore.clear();
  simulatePluginRestart(); resetAnimMocks();
  const savedInit = Undo.initEdit, savedFinish = Undo.finishEdit;
  const savedGroupAll = Object.getOwnPropertyDescriptor(MockGroup, 'all');
  Object.defineProperty(MockGroup, 'all', { configurable: true, get: () => [...groups.values()] });
  const records: Array<{ phase: string; aspects: any }> = [];
  Undo.initEdit = (aspects) => records.push({ phase: 'init', aspects });
  Undo.finishEdit = (_name, aspects) => records.push({ phase: 'finish', aspects });
  try {
    const p = fullPayload(); p.scene_id = 'undo-complete';
    applier.apply(p);
    assert.equal(records.length, 2);
    assert.equal(records[0].aspects.elements.length, 0);
    assert.equal(records[0].aspects.groups.length, 0);
    assert.equal(records[1].aspects.elements.length, 2, 'finishEdit 包含新建的 cubes');
    assert.equal(records[1].aspects.groups.length, 2, 'finishEdit 包含新建的 groups');

    // 完全相同全量包再次 apply：无变化 → 跳过 Undo
    records.length = 0;
    applier.apply(p);
    assert.equal(records.length, 0, '无变化幂等重放不污染 Undo 栈');
  } finally {
    Undo.initEdit = savedInit;
    Undo.finishEdit = savedFinish;
    if (savedGroupAll) Object.defineProperty(MockGroup, 'all', savedGroupAll);
    else delete (MockGroup as any).all;
  }
});

test('bone visibility applies on create and update, with a Canvas visibility refresh', () => {
  cubes.clear(); groups.clear(); Outliner.root = []; Outliner.nodes = [];
  lsStore.clear(); simulatePluginRestart();
  const oldCanvas = Canvas;
  let refreshed = 0;
  globalThis.Canvas = { ...oldCanvas, updateVisibility() { refreshed++; } };
  try {
    const payload = cubeWith({});
    const bone = { ...payload.bones[0], id: 'hat', parent: 'bb_root', name: 'Hat' };
    payload.bones.push({ ...bone, visibility: false });
    assert.ok(applier.apply(payload).ok);
    const [group] = groups.values();
    assert.equal(group.visibility, false);
    const before = refreshed;
    assert.ok(applier.apply({ ...payload, bones: [payload.bones[0], bone] }).ok);
    assert.equal(groups.get(group.uuid), group);
    assert.equal(group.visibility, true);
    assert.equal(refreshed, before + 1);
  } finally {
    globalThis.Canvas = oldCanvas;
  }
});

test('applies and reads the selected preview camera', async () => {
  const { applier } = await import('./applier.ts');
  const vec = () => ({ x: 0, y: 0, z: 0, set(x, y, z) { Object.assign(this, { x, y, z }); } });
  const projectionUpdates = [];
  const camOrtho = { position: vec(), zoom: 1, updateProjectionMatrix() { projectionUpdates.push('ortho'); } };
  const camPers = { position: vec(), fov: 45, updateProjectionMatrix() { projectionUpdates.push('persp'); } };
  let controlUpdates = 0;
  const preview = {
    isOrtho: false, camOrtho, camPers,
    controls: { target: vec(), update() { controlUpdates++; } },
    setProjectionMode(ortho) { this.isOrtho = ortho; return this; },
    get camera() { return this.isOrtho ? this.camOrtho : this.camPers; },
  };
  globalThis.Preview = { selected: preview };
  try {
    const camera = { position: [4, 8, 16], target: [1, 2, 3], ortho: true, zoom: 2, fov: 70 };
    assert.deepEqual(applier.applyCamera(camera), { ok: true });
    assert.deepEqual(applier.getCameraSnapshot(), camera);
    assert.deepEqual(projectionUpdates, ['ortho', 'persp']);
    assert.equal(controlUpdates, 1);
  } finally {
    delete globalThis.Preview;
  }
});
