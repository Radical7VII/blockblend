// 验证反向同步:serializeProject() 把 Blockbench 工程序列化为 SyncPayload(source:'blockbench')
import { test } from 'node:test';
import assert from 'node:assert/strict';

// ---- Mock Blockbench 全局(节点判别走实例 .type 字段) ----
let uuidSeq = 0;
function nextUuid(prefix: string): string { return `${prefix}_${++uuidSeq}`; }

class MockGroup {
  type = 'group';
  uuid: string;
  name: string;
  children: any[];
  origin: [number, number, number];
  rotation: [number, number, number];
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('g');
    this.name = opts.name ?? 'Group';
    this.children = opts.children ?? [];
    this.origin = opts.origin ?? [0, 0, 0];
    this.rotation = opts.rotation ?? [0, 0, 0];
  }
}
class MockCube {
  type = 'cube';
  uuid: string;
  name: string;
  children: any[];
  from: [number, number, number];
  to: [number, number, number];
  origin: [number, number, number];
  rotation: [number, number, number];
  inflate: number;
  stretch?: [number, number, number];
  mirror_uv: boolean;
  texture: any;
  faces: any;
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('c');
    this.name = opts.name ?? 'Cube';
    this.children = opts.children ?? [];
    this.from = opts.from ?? [0, 0, 0];
    this.to = opts.to ?? [1, 1, 1];
    this.origin = opts.origin ?? [0, 0, 0];
    this.rotation = opts.rotation ?? [0, 0, 0];
    this.inflate = opts.inflate ?? 0;
    if (opts.stretch !== undefined) this.stretch = opts.stretch;
    this.mirror_uv = opts.mirror_uv ?? false;
    this.texture = opts.texture ?? false;
    this.faces = opts.faces ?? undefined;
  }
}

class MockPolyMesh {
  type = 'mesh'; uuid = nextUuid('m'); name = 'Poly';
  origin: [number, number, number] = [1, 2, 3];
  rotation: [number, number, number] = [0, 0, 0];
  shading = 'flat'; visibility = true; seams = {};
  vertices = { a: [0, 0, 0], b: [2, 0, 0], c: [0, 2, 0] };
  faces = { tri: { vertices: ['a', 'b', 'c'], uv: {
    a: [0, 0], b: [32, 0], c: [0, 16],
  }, texture: null } };
}
class MockTexture {
  uuid: string;
  name: string;
  width: number;
  height: number;
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('tex');
    this.name = opts.name ?? 'Tex';
    this.width = opts.width ?? 16;
    this.height = opts.height ?? 16;
  }
}
class MockLocator {
  type = 'locator';
  uuid: string;
  name: string;
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('l');
    this.name = opts.name ?? 'Locator';
  }
}
class MockTextureMesh {
  type = 'texture_mesh';
  uuid: string;
  name: string;
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('t');
    this.name = opts.name ?? 'TexMesh';
  }
}

class MockKeyframe {
  time: number;
  interpolation: string;
  values: [number, number, number];
  molang: boolean;
  /** BB data_points 形态（S2 2dp pre/post、S3 表达式轴用）。存在时 get 优先。 */
  data_points?: { x: number | string; y: number | string; z: number | string }[];
  constructor(opts: any = {}) {
    this.time = opts.time ?? 0;
    this.interpolation = opts.interpolation ?? 'linear';
    this.values = opts.values ?? [0, 0, 0];
    this.molang = opts.molang ?? false;
    if (opts.data_points) this.data_points = opts.data_points;
  }
  get(axis: string, data_point = 0): number | string {
    if (this.molang) return 'query.anim_time';
    const idx = { x: 0, y: 1, z: 2 }[axis];
    if (this.data_points && this.data_points.length > data_point) {
      const dp = this.data_points[data_point];
      return [dp.x, dp.y, dp.z][idx];
    }
    return this.values[idx];
  }
}
class MockBoneAnimator {
  group: any;
  rotation: any[];
  position: any[];
  scale: any[];
  constructor(opts: any = {}) {
    this.group = opts.group ?? null;
    this.rotation = opts.rotation ?? [];
    this.position = opts.position ?? [];
    this.scale = opts.scale ?? [];
  }
  getGroup() { return this.group; }
}
// 无 getGroup 的 animator(模拟 EffectAnimator 等)
class MockEffectAnimator {
  rotation: any[];
  position: any[];
  scale: any[];
  constructor(opts: any = {}) {
    this.rotation = opts.rotation ?? [];
    this.position = opts.position ?? [];
    this.scale = opts.scale ?? [];
  }
}
class MockAnimation {
  uuid: string;
  name: string;
  length: number;
  loop: string;
  animators: Record<string, any>;
  /** S3：动画级 Molang 字段（BB Animation 属性名，BB 内部空串 = 无） */
  anim_time_update: string;
  blend_weight: string;
  start_delay: string;
  loop_delay: string;
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('a');
    this.name = opts.name ?? 'Anim';
    this.length = opts.length ?? 1;
    this.loop = opts.loop ?? 'once';
    this.animators = opts.animators ?? {};
    this.anim_time_update = opts.anim_time_update ?? '';
    this.blend_weight = opts.blend_weight ?? '';
    this.start_delay = opts.start_delay ?? '';
    this.loop_delay = opts.loop_delay ?? '';
  }
}

globalThis.Outliner = { root: [] as any[] };
globalThis.Project = { name: 'TestProject' };
globalThis.Format = { id: 'bedrock' };
globalThis.AnimationItem = { all: [] as any[] };

const { serializeProject, projectFingerprint, decidePush, objectFingerprints, serializeIncremental, QUIET_MS } = await import('./snapshot.ts');
const { applier } = await import('./applier.ts');

test('贴图面向改变也应触发负尺寸外壳刷新', async () => {
  const { serializeTextures } = await import('./snapshot.ts');
  const previous = Project.textures;
  const image = { name: 'shell.png', width: 16, height: 16, source: 'data:image/png;base64,AAAA', render_sides: 'double' };
  try {
    Project.textures = [image as any];
    const [outer] = serializeTextures();
    assert.equal(outer.render_sides, 'double');
    image.render_sides = 'front';
    const [inner] = serializeTextures();
    assert.equal(inner.render_sides, 'front');
    assert.notEqual(inner.fingerprint, outer.fingerprint);
  } finally {
    Project.textures = previous;
  }
});

// 清理:每次测试前重置工程与 applier 反查映射(避免跨测试串扰)
function reset() {
  Outliner.root = [];
  AnimationItem.all = [];
  (Project as any).textures = [];
  applier.boneIds.clear();
  applier.cubeIds.clear();
  applier.animIds.clear();
}

test('bone snapshots and incremental fingerprints include locator transforms', () => {
  reset();
  const marker = Object.assign(new MockLocator({name: 'tip'}), {
    position: [1, 2, 3], rotation: [0, 15, 0], ignore_inherited_scale: true,
  });
  const bone = new MockGroup({children: [marker]});
  Outliner.root = [bone];
  const before = objectFingerprints();
  const result = serializeProject();
  assert.ok(result.ok);
  assert.deepEqual(result.payload.bones[1].locators, [{
    id: marker.uuid, name: 'tip', position: [1, 2, 3], rotation: [0, 15, 0],
    ignore_inherited_scale: true,
  }]);
  marker.position[0] = 9;
  const key = `b:${bone.uuid}`;
  assert.notEqual(objectFingerprints().get(key), before.get(key));
});

test('根 cube 直接挂 bb_root,scene_id 取工程名', () => {
  reset();
  Outliner.root = [
    new MockCube({ name: 'C1', from: [-8, -8, -8], to: [8, 8, 8], origin: [0, 0, 0], rotation: [0, 0, 0] }),
  ];
  const r = serializeProject();
  assert.equal(r.ok, true);
  const p = (r as { ok: true; payload: any }).payload;
  assert.equal(p.scene_id, 'TestProject');
  assert.equal(p.scale, 1.0);
  assert.equal(p.source, 'blockbench');
  assert.equal(p.protocol, 'blockblend');
  assert.equal(p.version, 3);
  // bones 首项恒为合成根
  assert.equal(p.bones.length, 1);
  assert.deepEqual(p.bones[0], { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] });
  assert.equal(p.cubes.length, 1);
  const c = p.cubes[0];
  assert.equal(c.bone, 'bb_root');
  assert.deepEqual(c.origin, [-8, -8, -8]);
  assert.deepEqual(c.size, [16, 16, 16]);
  assert.equal(c.inflate, 0);
  assert.deepEqual(p.animations, []);
});

test('group 层级 parent 链', () => {
  reset();
  const inner = new MockGroup({ name: 'Inner', origin: [1, 2, 3], rotation: [10, 20, 30] });
  const outer = new MockGroup({ name: 'Outer', origin: [0, 4, 0], rotation: [0, 0, 0], children: [inner] });
  Outliner.root = [outer];
  const p = (serializeProject() as { ok: true; payload: any }).payload;
  assert.equal(p.bones.length, 3, 'bb_root + Outer + Inner');
  const byName: Record<string, any> = {};
  for (const b of p.bones) byName[b.name] = b;
  assert.equal(byName['Outer'].parent, 'bb_root');
  assert.equal(byName['Inner'].parent, byName['Outer'].id, '子 group 的 parent 指向父 group 的 id');
  assert.deepEqual(byName['Inner'].pivot, [1, 2, 3]);
  assert.deepEqual(byName['Inner'].rotation, [10, 20, 30]);
});

test('Mesh 逐角 UV/拓扑进入 v4 快照，UV 编辑进入增量', () => {
  reset();
  const mesh = new MockPolyMesh();
  Outliner.root = [mesh];
  const payload = (serializeProject() as { ok: true; payload: any }).payload;
  assert.equal(payload.version, 4);
  assert.equal(payload.cubes.length, 0);
  assert.deepEqual(payload.meshes[0].faces.tri.uv.c, [0, 16]);
  const first = serializeIncremental(new Map());
  assert.equal(first.ok, true);
  if (!first.ok) return;
  mesh.faces.tri.uv.c = [8, 16];
  const changed = serializeIncremental(first.nextFps);
  assert.equal(changed.ok, true);
  if (changed.ok) {
    assert.equal(changed.payload.version, 4);
    assert.deepEqual(changed.payload.meshes[0].faces.tri.uv.c, [8, 16]);
  }
});

test('cube inflate 烘焙进 origin/size', () => {
  reset();
  Outliner.root = [
    new MockCube({ from: [0, 0, 0], to: [8, 8, 8], inflate: 2, origin: [0, 4, 0], rotation: [0, 0, 0] }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.deepEqual(c.origin, [-2, -2, -2]);
  assert.deepEqual(c.size, [12, 12, 12]);
  assert.equal(c.inflate, 0, 'inflate 恒发 0');
  assert.deepEqual(c.pivot, [0, 4, 0]);
});

test('cube stretch 参与 origin/size（BB 源码 adjustFromAndToForInflateAndStretch）', () => {
  reset();
  // 无 inflate、stretch [2,1,1]：盒中心 [4,4,4]（from 0,0,0 / to 8,8,8）
  // 显示盒 = center ± half·stretch → from' = 4−4·2 = −4（x 轴翻倍）
  Outliner.root = [
    new MockCube({ from: [0, 0, 0], to: [8, 8, 8], stretch: [2, 1, 1], origin: [0, 4, 0], rotation: [0, 0, 0] }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.deepEqual(c.origin, [-4, 0, 0]);
  assert.deepEqual(c.size, [16, 8, 8]);
  assert.equal(c.inflate, 0);
});

test('cube stretch + inflate 组合（BB 源码同式）', () => {
  reset();
  // half=4, inflate=2, stretch x=2：x 半宽 = (4+2)·2 = 12 → 盒 x 跨 [4−12, 4+12]
  Outliner.root = [
    new MockCube({ from: [0, 0, 0], to: [8, 8, 8], inflate: 2, stretch: [2, 1, 1], origin: [0, 4, 0], rotation: [0, 0, 0] }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.deepEqual(c.origin, [-8, -2, -2]);
  assert.deepEqual(c.size, [24, 12, 12]);
  assert.equal(c.inflate, 0);
});

test('UV/纹理变化改变对象指纹', () => {
  type FaceLike = { uv: number[]; rotation: number; enabled: boolean };
  const fp = (faces?: Record<string, FaceLike>, texture?: string | false) => {
    reset();
    Outliner.root = [
      new MockCube({ from: [0, 0, 0], to: [8, 8, 8], faces, texture, origin: [0, 4, 0], rotation: [0, 0, 0] }),
    ];
    return [...objectFingerprints().values()][0];
  };
  const f0 = fp(undefined, false);
  const faces = { north: { uv: [0, 0, 8, 8], rotation: 0, enabled: true } };
  assert.notEqual(fp(faces, false), f0, '新增 UV 面必须使指纹变化（否则增量同步漏推 UV）');
  const faces2 = { north: { uv: [0, 0, 16, 8], rotation: 0, enabled: true } };
  assert.notEqual(fp(faces2, false), fp(faces, false), 'UV 矩形变化必须使指纹变化');
  assert.notEqual(fp(faces, 'skin'), fp(faces, false), '纹理变化必须使指纹变化');
  const faces3 = { north: { uv: [0, 0, 8, 8], rotation: 0, enabled: false } };
  assert.notEqual(fp(faces3, false), fp(faces, false), '面启用状态变化必须使指纹变化');
});

test('face 级 texture 为 Texture 对象 → 指纹可计算且与 uuid 字符串等价', () => {
  // 回归（2026-08-07）：facesSig 曾用 JSON.stringify(c.faces)——face.texture
  // 是 Texture 对象时递归序列化 canvas/image 大字段、键序不稳，极端循环引用
  // 抛 TypeError 让 objectFingerprints 挂掉 → detectAndPush catch 吞异常 →
  // 同步静默失效。改为显式字段（FACE_DIRS 固定序 + uv/rotation/enabled/uuid）。
  const tex = new MockTexture({ name: 'skin' });
  type FaceLike = { uv: number[]; rotation: number; enabled: boolean; texture?: string | MockTexture };
  const make = (faces: Record<string, FaceLike> | undefined) => {
    reset();
    // 真实 BB 语义：纹理必在 Project.textures（resolveTexture 按 uuid 解析
    // name/尺寸进 texSig——对象与 uuid 字符串必须解析到同一纹理才等价）
    (Project as any).textures = [tex];
    Outliner.root = [new MockCube({ from: [0, 0, 0], to: [8, 8, 8], faces })];
    return [...objectFingerprints().values()][0];
  };
  const fObj = make({ north: { uv: [0, 0, 8, 8], rotation: 0, enabled: true, texture: tex } });
  assert.ok(fObj, 'Texture 对象参与签名不抛异常');
  const fStr = make({ north: { uv: [0, 0, 8, 8], rotation: 0, enabled: true, texture: tex.uuid } });
  assert.equal(fObj, fStr, 'Texture 对象与 uuid 字符串引用同一纹理 → 签名一致');
});

test('纹理改名/改尺寸改变对象指纹', () => {
  // 回归（2026-08-07）：texSig 曾只用 uuid——纹理改名/改尺寸时 uuid 不变
  // → 指纹不变 → 增量同步漏推 → BL 端材质名/纹理尺寸不更新。
  // 现在 name/width/height 进签名，改名或改尺寸都必须触发推送。
  const make = (opts: any) => {
    reset();
    (Project as any).textures = [new MockTexture(opts)];
    Outliner.root = [new MockCube({
      from: [0, 0, 0], to: [8, 8, 8], texture: (Project as any).textures[0].uuid,
      origin: [0, 4, 0], rotation: [0, 0, 0],
    })];
    return [...objectFingerprints().values()][0];
  };
  const base = make({ name: 'skin', width: 64, height: 32 });
  assert.notEqual(make({ name: 'skin2', width: 64, height: 32 }), base,
                  '纹理改名必须使指纹变化（否则 BL 端材质名不更新）');
  assert.notEqual(make({ name: 'skin', width: 128, height: 32 }), base,
                  '纹理尺寸变化必须使指纹变化（否则 BL 端 UV 归一化错）');
});

test('stretch 变化改变对象指纹', () => {
  const fp = (stretch?: [number, number, number]) => {
    reset();
    Outliner.root = [
      new MockCube({ from: [0, 0, 0], to: [8, 8, 8], stretch, origin: [0, 4, 0], rotation: [0, 0, 0] }),
    ];
    return [...objectFingerprints().values()][0];
  };
  assert.equal(fp(), fp([1, 1, 1]), 'undefined ≡ 默认 stretch [1,1,1]');
  assert.notEqual(fp(), fp([2, 1, 1]), 'stretch 变化必须使指纹变化（否则增量同步漏推）');
});

test('cube 带纹理 → 六面 uv 矩形 + 材质名 + 纹理尺寸', () => {
  reset();
  const tex = new MockTexture({ name: 'skin', width: 64, height: 32 });
  (Project as any).textures = [tex];
  Outliner.root = [
    new MockCube({
      from: [0, 0, 0], to: [8, 8, 8], texture: tex.uuid,
      faces: {
        north: { uv: [0, 0, 8, 8], enabled: true },
        south: { uv: [8, 0, 16, 8], enabled: true },
        east: { uv: [16, 0, 24, 8], enabled: true },
        west: { uv: [24, 0, 32, 8], enabled: true },
        up: { uv: [32, 0, 40, 8], enabled: true },
        down: { uv: [40, 0, 48, 8], enabled: true },
      },
    }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.texture, 'skin');
  assert.deepEqual(c.texture_size, [64, 32]);
  assert.deepEqual(c.uv.north, { uv: [0, 0, 8, 8], rotation: 0 });
  assert.deepEqual(c.uv.down, { uv: [40, 0, 48, 8], rotation: 0 });
  assert.equal(Object.keys(c.uv).length, 6);
});

test('cube 面级纹理进入对应 UV 面载荷', () => {
  reset();
  const a = new MockTexture({ name: 'skin' });
  const b = new MockTexture({ name: 'overlay' });
  (Project as any).textures = [a, b];
  Outliner.root = [new MockCube({
    from: [0, 0, 0], to: [8, 8, 8], texture: a.uuid,
    faces: {
      north: { uv: [0, 0, 8, 8], enabled: true, texture: b.uuid },
      south: { uv: [8, 0, 16, 8], enabled: true, texture: a.uuid },
    },
  })];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.uv.north.texture, 'overlay');
  assert.equal(c.uv.south.texture, 'skin');
});

test('enabled=false 的面不进 uv', () => {
  reset();
  const tex = new MockTexture({ name: 't' });
  (Project as any).textures = [tex];
  Outliner.root = [
    new MockCube({
      from: [0, 0, 0], to: [8, 8, 8], texture: tex.uuid,
      faces: {
        north: { uv: [0, 0, 8, 8], enabled: false },
        east: { uv: [0, 0, 8, 8], enabled: true },
        south: { uv: [0, 0, 8, 8], enabled: true },
        west: { uv: [0, 0, 8, 8], enabled: true },
        up: { uv: [8, 0, 16, 8], enabled: true },
        down: { uv: [0, 0, 8, 8], enabled: true },
      },
    }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.deepEqual(Object.keys(c.uv).sort(), ['down', 'east', 'south', 'up', 'west']);
  assert.equal(c.uv.north, undefined, 'enabled=false 的面被剔除');
});

test('cube 无纹理无 faces → uv/texture/texture_size 为 null', () => {
  reset();
  Outliner.root = [new MockCube({ from: [0, 0, 0], to: [8, 8, 8] })];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.uv, null, '无显式 faces → 无 uv（jsonimport 默认 box UV 兜底）');
  assert.equal(c.texture, null);
  assert.equal(c.texture_size, null);
});

test('cube 无纹理但有显式 faces → uv 发送（与 .bbmodel 路径一致）', () => {
  reset();
  Outliner.root = [
    new MockCube({
      from: [0, 0, 0], to: [8, 8, 8],
      faces: {
        north: { uv: [0, 0, 8, 8], enabled: true },
        east: { uv: [8, 0, 16, 8], enabled: true },
      },
    }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.texture, null, '无纹理 → texture 为 null');
  assert.deepEqual(c.uv.north, { uv: [0, 0, 8, 8], rotation: 0 },
                   '无纹理也带显式 UV（jsonimport/loader 与 _bbmodel_to_geometry 同构）');
  assert.equal(c.uv.south, undefined, '无 faces 数据的面不进 uv');
});

test('退化 UV 矩形（全 0）不进 uv → jsonimport 默认 box UV 兜底', () => {
  reset();
  Outliner.root = [
    new MockCube({
      from: [0, 0, 0], to: [8, 8, 8],
      faces: { north: { uv: [0, 0, 0, 0], enabled: true } },
    }),
  ];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.uv, null, '退化矩形跳过（与 loader 零尺寸跳过对齐）');
});

test('cube mirror_uv → payload mirror 字段', () => {
  reset();
  Outliner.root = [
    new MockCube({ from: [0, 0, 0], to: [8, 8, 8], mirror_uv: true }),
    new MockCube({ from: [0, 0, 0], to: [4, 4, 4], mirror_uv: false }),
  ];
  const cubes = (serializeProject() as { ok: true; payload: any }).payload.cubes;
  assert.equal(cubes[0].mirror, true, 'mirror_uv=true → mirror=true');
  assert.equal(cubes[1].mirror, false, 'mirror_uv=false → mirror=false');
});

test('mirror_uv 变化改变对象指纹', () => {
  const fp = (mirror: boolean) => {
    reset();
    Outliner.root = [new MockCube({ from: [0, 0, 0], to: [8, 8, 8], mirror_uv: mirror })];
    return [...objectFingerprints().values()][0];
  };
  assert.notEqual(fp(true), fp(false), 'mirror_uv 变化必须使指纹变化（否则增量同步漏推）');
});

test('bone/cube/动画 id 反查优先于 uuid', () => {
  reset();
  const g = new MockGroup({ name: 'Arm' });
  const c = new MockCube({ name: 'C' });
  Outliner.root = [g, c];
  const anim = new MockAnimation({ name: 'Walk' });
  AnimationItem.all = [anim];
  applier.boneIds.set(g, 'payload-bone-1');
  applier.cubeIds.set(c, 'payload-cube-1');
  applier.animIds.set(anim, 'payload-anim-1');
  const p = (serializeProject() as { ok: true; payload: any }).payload;
  const bone = p.bones.find((b: any) => b.name === 'Arm');
  assert.equal(bone.id, 'payload-bone-1');
  assert.equal(p.cubes[0].id, 'payload-cube-1');
  assert.equal(p.animations[0].id, 'payload-anim-1');
});

test('无反查时回退 uuid', () => {
  reset();
  const g = new MockGroup({ name: 'G' });
  const c = new MockCube({ name: 'C' });
  Outliner.root = [g, c];
  const p = (serializeProject() as { ok: true; payload: any }).payload;
  const bone = p.bones.find((b: any) => b.name === 'G');
  assert.equal(bone.id, g.uuid);
  assert.equal(p.cubes[0].id, c.uuid);
});

test('动画三通道 + 空通道输出空数组', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'Walk',
    length: 2,
    loop: 'loop',
    animators: {
      a1: new MockBoneAnimator({
        group: g,
        rotation: [new MockKeyframe({ time: 0, interpolation: 'linear', values: [0, 0, 0] })],
        position: [],
        scale: [new MockKeyframe({ time: 0.5, interpolation: 'step', values: [1, 2, 3] })],
      }),
    },
  });
  AnimationItem.all = [anim];
  const a = (serializeProject() as { ok: true; payload: any }).payload.animations[0];
  assert.equal(a.name, 'Walk');
  assert.equal(a.length, 2);
  assert.equal(a.loop, 'loop');
  assert.equal(a.fps, 24, 'fps 仅供参考固定 24');
  const ch = a.bones[g.uuid];
  assert.ok(ch, '应输出该 bone 的三通道');
  assert.equal(ch.rotation.length, 1);
  assert.deepEqual(ch.rotation[0].value, [0, 0, 0]);
  assert.equal(ch.rotation[0].time, 0);
  assert.equal(ch.rotation[0].interpolation, 'linear');
  assert.deepEqual(ch.position, [], '空通道输出空数组');
  assert.equal(ch.scale.length, 1);
  assert.deepEqual(ch.scale[0].value, [1, 2, 3]);
  assert.equal(ch.scale[0].interpolation, 'step');
  assert.equal(ch.scale[0].time, 0.5);
});

test('S2/S3:loop hold 直通、保留贝塞尔手柄、molang 表达式帧原样保留、2dp post', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'S',
    length: 1,
    loop: 'hold',
    anim_time_update: 'query.anim_time * 2',
    blend_weight: '0.5',
    animators: {
      a1: new MockBoneAnimator({
        group: g,
        rotation: [
          new MockKeyframe({ time: 0, interpolation: 'bezier', values: [1, 2, 3] }),
          new MockKeyframe({ time: 1, interpolation: 'linear', molang: true }),
          // 2dp：pre=[0,0,0]（数值）post=[5,0,0] → post 附带
          new MockKeyframe({
            time: 2, interpolation: 'linear',
            data_points: [
              { x: 0, y: 0, z: 0 },
              { x: 5, y: 0, z: 0 },
            ],
          }),
        ],
      }),
    },
  });
  AnimationItem.all = [anim];
  const r = serializeProject();
  if (!r.ok) throw new Error(`serialize failed: ${r.error}`);
  const a = r.payload.animations[0];
  assert.equal(a.loop, 'hold', 'hold 三态直通（不再压 once）');
  assert.equal(a.anim_time_update, 'query.anim_time * 2');
  assert.equal(a.blend_weight, '0.5');
  const ch = a.bones[g.uuid];
  assert.equal(ch.rotation[0].interpolation, 'bezier');
  assert.deepEqual(ch.rotation[0].bezier_right_time, [.1, .1, .1]);
  assert.deepEqual(ch.rotation[0].value, [1, 2, 3]);
  // molang 表达式帧：原样 expr 载体，不再跳过
  assert.equal(ch.rotation.length, 3, 'molang 表达式帧保留');
  const ex = ch.rotation[1];
  assert.equal(ex.value, undefined);
  assert.deepEqual(ex.expr, { x: 'query.anim_time', y: 'query.anim_time', z: 'query.anim_time' });
  // 2dp：value=pre、post=dp1
  const two = ch.rotation[2];
  assert.deepEqual(two.value, [0, 0, 0]);
  assert.deepEqual(two.post, [5, 0, 0]);
});

test('非 Bedrock 格式也能序列化（不要求格式，只要求 Outliner 就绪）', () => {
  // 2026-08-16：去掉 Format.id==='bedrock' 门禁——非 Bedrock 工程有 outliner
  // 内容也能 BB→BL 导入，无需切格式。
  reset();
  Format.id = 'generic';
  const cube = new MockCube({ from: [-2, -2, -2], to: [10, 10, 10] });
  Outliner.root = [cube];
  const r = serializeProject();
  assert.equal(r.ok, true, '非 Bedrock 格式应能序列化');
  const p = (r as { ok: true; payload: any }).payload;
  assert.equal(p.cubes.length, 1);
  assert.equal(p.cubes[0].id, cube.uuid);
  Format.id = 'bedrock';
});

test('serializeProject 带 centered_grid（格式坐标系，F2.6）', () => {
  // 2026-08-23：payload 头带 BB 工程坐标系（Format.centered_grid）——
  // false = 角点原点（Java），BL 端导入 X/Z −8 居中；true/未知 = 不偏移。
  reset();
  const cube = new MockCube({ from: [-2, -2, -2], to: [10, 10, 10] });
  Outliner.root = [cube];
  const saved = (Format as any).centered_grid;
  try {
    (Format as any).centered_grid = false;
    const r = serializeProject();
    assert.ok(r.ok, '角点原点工程应能序列化');
    assert.equal(r.payload.centered_grid, false,
      '角点原点工程（Java block/item）→ false');
    (Format as any).centered_grid = true;
    const r2 = serializeProject();
    assert.ok(r2.ok);
    assert.equal(r2.payload.centered_grid, true,
      '居中工程（Bedrock/generic）→ true');
  } finally {
    (Format as any).centered_grid = saved;
  }
  // 缺失（旧端/未知格式）→ 按 true 处理：serializeProject 恒发实际值，
  // 消费端（loader.payload_to_geometry）缺失时默认 true 不偏移
  delete (Format as any).centered_grid;
  const r3 = serializeProject();
  assert.ok(r3.ok);
  assert.equal(r3.payload.centered_grid, true,
    '未知格式缺失 → true（不偏移）');
});

test('Outliner 未就绪返回 error', () => {
  reset();
  const orig = (globalThis as any).Outliner;
  (globalThis as any).Outliner = undefined;
  const r = serializeProject();
  assert.equal(r.ok, false);
  assert.match((r as { ok: false; error: string }).error, /Outliner/);
  (globalThis as any).Outliner = orig;
});

test('locator/texture_mesh/null_object 跳过', () => {
  reset();
  Outliner.root = [new MockLocator(), new MockTextureMesh(), { type: 'null_object', uuid: 'no1', name: 'N' }];
  const p = (serializeProject() as { ok: true; payload: any }).payload;
  assert.equal(p.bones.length, 1, '只有合成根 bb_root');
  assert.equal(p.cubes.length, 0);
});

test('decidePush 静默窗口：基线命中不推、脏后静默推（事件驱动语义）', () => {
  // 基线命中 → 不推，重置计时
  assert.deepEqual(decidePush('fp1', 'fp1', 0, 1000), { push: false, dirtySince: 0 });
  // dirtySince 未设（无事件）→ 记录变化时刻，不推
  assert.deepEqual(decidePush('fp2', 'fp1', 0, 1000), { push: false, dirtySince: 1000 });
  // 未到窗口 → 不推，保持计时
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 1300), { push: false, dirtySince: 1000 });
  // 到达窗口 → 推，重置
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 1500), { push: true, dirtySince: 0 });
  // 边界：正好 QUIET_MS
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 1000 + QUIET_MS), { push: true, dirtySince: 0 });
  // 事件驱动：markDirty 已给出变化时刻，指纹较基线变化即推（无 lastFp 重置）
  assert.deepEqual(decidePush('fp3', 'fp1', 1500, 2000), { push: true, dirtySince: 0 });
  // 基线为 null（插件刚启动）→ 首轮开始计时
  assert.deepEqual(decidePush('fp1', null, 0, 10), { push: false, dirtySince: 10 });
});

test('projectFingerprint 稳定且随模型变化', () => {
  reset();
  const g = new MockGroup({ name: 'Arm', origin: [0, 8, 0], rotation: [0, 0, 0] });
  const c = new MockCube({ name: 'C', from: [-8, -8, -8], to: [8, 8, 8] });
  Outliner.root = [g, c];
  const fp1 = projectFingerprint();
  assert.equal(projectFingerprint(), fp1, '同工程指纹稳定');
  g.origin = [0, 16, 0];
  assert.notEqual(projectFingerprint(), fp1, '变换变化 → 指纹变');
});

test('projectFingerprint 覆盖动画 keyframe 值与新增动画', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'Walk', length: 2, loop: 'loop',
    animators: { a1: new MockBoneAnimator({ group: g, rotation: [new MockKeyframe({ time: 0, values: [0, 0, 0] })] }) },
  });
  AnimationItem.all = [anim];
  const fp1 = projectFingerprint();
  anim.animators.a1.rotation[0].values = [10, 0, 0];
  assert.notEqual(projectFingerprint(), fp1, 'keyframe 值变化 → 指纹变');
  anim.animators.a1.rotation.push(new MockKeyframe({ time: 1, values: [1, 1, 1] }));
  assert.notEqual(projectFingerprint(), fp1, '新增 keyframe → 指纹变');
});

test('无 getGroup 的 animator(EffectAnimator 等)跳过,group 缺失跳过', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'FX',
    length: 1,
    loop: 'once',
    animators: {
      e1: new MockEffectAnimator({
        rotation: [new MockKeyframe({ time: 0, interpolation: 'linear', values: [1, 0, 0] })],
      }),
      // group 为 null 的 BoneAnimator 也应跳过
      b1: new MockBoneAnimator({ group: null, rotation: [new MockKeyframe({ time: 0, values: [5, 0, 0] })] }),
    },
  });
  AnimationItem.all = [anim];
  const a = (serializeProject() as { ok: true; payload: any }).payload.animations[0];
  assert.deepEqual(a.bones, {}, 'effect/无 group 的 animator 不产生通道');
});

// ---- 增量同步（v3）：objectFingerprints / serializeIncremental ----

test('objectFingerprints 稳定且随对象变化（移动/缩放/旋转/层级）', () => {
  reset();
  const g = new MockGroup({ name: 'Arm' });
  const c = new MockCube({ name: 'Leg', from: [-2, -2, -2], to: [2, 2, 2] });
  Outliner.root = [g, c];
  const baseOverall = projectFingerprint();
  const fp1 = objectFingerprints();
  assert.equal(projectFingerprint(), projectFingerprint(), '无变化指纹稳定');

  // 移动 cube（pivot）→ 该 cube 指纹变
  c.origin = [2, 0, 0];
  const fp2 = objectFingerprints();
  assert.notEqual(fp2.get(`c:${c.uuid}`), fp1.get(`c:${c.uuid}`), 'cube 移动指纹变');
  assert.equal(fp2.get(`b:${g.uuid}`), fp1.get(`b:${g.uuid}`), 'bone 不受影响');
  assert.notEqual(projectFingerprint(), baseOverall, '整体指纹随变化');

  // 缩放（from 变）→ cube 指纹变
  c.from = [-3, -2, -2];
  assert.notEqual(objectFingerprints().get(`c:${c.uuid}`), fp2.get(`c:${c.uuid}`), 'cube 缩放指纹变');

  // 层级变化（cube 挂到 bone 下）→ cube 指纹变（父 bone id 进指纹）
  c.origin = [0, 0, 0];
  g.children = [c];
  Outliner.root = [g];
  const fp3 = objectFingerprints();
  assert.notEqual(fp3.get(`c:${c.uuid}`), fp2.get(`c:${c.uuid}`), '层级变化 cube 指纹变');

  // 旋转 bone → bone 指纹变
  g.rotation = [0, 45, 0];
  assert.notEqual(objectFingerprints().get(`b:${g.uuid}`), fp3.get(`b:${g.uuid}`), 'bone 旋转指纹变');
});

test('serializeIncremental 首推（空表）→ 全量且无 deleted', () => {
  reset();
  const c = new MockCube({ name: 'C' });
  Outliner.root = [c];
  const r = serializeIncremental(new Map());
  assert.equal(r.ok, true);
  const p = (r as { ok: true; payload: any }).payload;
  assert.equal(p.version, 3);
  assert.equal(p.deleted, undefined, '首推不带 deleted（全量语义）');
  assert.equal(p.cubes.length, 1, '首推全量');
  assert.equal((r as any).nextFps.size, 1);
});

test('serializeIncremental 编辑一个 cube → 增量只含它，deleted 空数组', () => {
  reset();
  const a = new MockCube({ name: 'A' });
  const b = new MockCube({ name: 'B' });
  Outliner.root = [a, b];
  const first = serializeIncremental(new Map());
  assert.equal(first.ok, true);
  const fps = (first as any).nextFps as Map<string, string>;

  // 编辑 B（移动）
  b.origin = [5, 0, 0];
  const r2 = serializeIncremental(fps);
  assert.equal(r2.ok, true);
  const p = (r2 as { ok: true; payload: any }).payload;
  assert.deepEqual(p.deleted, [], '无删除 → 空数组（增量语义标记）');
  assert.deepEqual(p.cubes.map((c: any) => c.name), ['B'], '只发变化的 cube');
  assert.deepEqual(p.bones, [], '无 group 变化不发 bone（bb_root 合成根不进指纹表）');
  assert.deepEqual(p.animations, []);
});

test('serializeIncremental 挂 bone 下的 cube 变化 → 父 bone 进 payload（层级锚点）', () => {
  reset();
  const g = new MockGroup({ name: 'Arm' });
  const c = new MockCube({ name: 'Hand' });
  g.children = [c];
  Outliner.root = [g];
  const first = serializeIncremental(new Map());
  const fps = (first as any).nextFps as Map<string, string>;

  // 只移动 cube（父 bone 未变）→ 增量必须带父 bone：BL 端 parenting 需要
  // 找到父，否则把 cube 摘挂到根（层级丢失，2026-08-07 修）
  c.origin = [5, 0, 0];
  const r2 = serializeIncremental(fps);
  assert.equal(r2.ok, true);
  const p = (r2 as { ok: true; payload: any }).payload;
  assert.deepEqual(p.cubes.map((x: any) => x.name), ['Hand'], '只发变化的 cube');
  assert.deepEqual(p.bones.map((x: any) => x.name), ['Arm'], '父 bone 作为层级锚点进 payload');
  assert.equal(p.bones[0].id, g.uuid);
  assert.equal(p.cubes[0].bone, g.uuid, 'cube 的 bone 指向父');
});

test('serializeIncremental 嵌套 bone 变化 → 祖先链进 payload', () => {
  reset();
  const root = new MockGroup({ name: 'Root' });
  const mid = new MockGroup({ name: 'Mid', children: [] });
  const leaf = new MockGroup({ name: 'Leaf', children: [] });
  root.children = [mid];
  mid.children = [leaf];
  Outliner.root = [root];
  const first = serializeIncremental(new Map());
  const fps = (first as any).nextFps as Map<string, string>;

  // 只改最内层 bone → 祖先 Root/Mid 作为层级锚点进 payload
  leaf.origin = [0, 16, 0];
  const r2 = serializeIncremental(fps);
  assert.equal(r2.ok, true);
  const p = (r2 as { ok: true; payload: any }).payload;
  assert.deepEqual(
    p.bones.map((x: any) => x.name).sort(),
    ['Leaf', 'Mid', 'Root'],
    '变化 bone + 全部祖先进 payload');
  const byName: Record<string, any> = {};
  for (const b of p.bones) byName[b.name] = b;
  assert.equal(byName['Leaf'].parent, mid.uuid, '父链完整');
  assert.equal(byName['Mid'].parent, root.uuid);
});

test('serializeIncremental 删除 cube → deleted 含其 id', () => {
  reset();
  const a = new MockCube({ name: 'A' });
  const b = new MockCube({ name: 'B' });
  Outliner.root = [a, b];
  const first = serializeIncremental(new Map());
  const fps = (first as any).nextFps as Map<string, string>;

  Outliner.root = [a]; // 删掉 B
  const r2 = serializeIncremental(fps);
  assert.equal(r2.ok, true);
  const p = (r2 as { ok: true; payload: any }).payload;
  assert.deepEqual(p.deleted, [b.uuid], 'deleted 列出被删的 cube');
  assert.deepEqual(p.cubes.map((c: any) => c.name), [], '无变化的 cube 不发');
});

test('serializeIncremental 动画 keyframe 变化 → 增量含动画', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'Walk', length: 2, loop: 'loop',
    animators: { a1: new MockBoneAnimator({
      group: g,
      rotation: [new MockKeyframe({ time: 0, interpolation: 'linear', values: [0, 0, 0] })],
      position: [], scale: [],
    }) },
  });
  AnimationItem.all = [anim];
  const first = serializeIncremental(new Map());
  const fps = (first as any).nextFps as Map<string, string>;

  // 改动画 keyframe（对应 BL 端编辑动画）→ 增量只含动画
  (anim.animators.a1.rotation[0] as any).values = [0, 0, 30];
  const r2 = serializeIncremental(fps);
  assert.equal(r2.ok, true);
  const p = (r2 as { ok: true; payload: any }).payload;
  assert.equal(p.animations.length, 1, '动画变化进增量');
  assert.equal(p.animations[0].name, 'Walk');
  assert.deepEqual(p.cubes, []);
  assert.deepEqual(p.deleted, []);
});

test('serializeIncremental 失败时保留错误信息（Outliner 未就绪）', () => {
  reset();
  const orig = (globalThis as any).Outliner;
  (globalThis as any).Outliner = undefined;
  const r = serializeIncremental(new Map());
  assert.equal(r.ok, false);
  if (!r.ok) assert.match(r.error, /Outliner/);
  (globalThis as any).Outliner = orig;
});

test('HD/flipbook 纹理：texture_size 走 UV 空间（getUVWidth/Project.texture_width）而非像素宽高', () => {
  reset();
  const hdTex = Object.assign(new MockTexture({ name: 'hd.png', width: 64, height: 256 }), {
    getUVWidth: () => 16,
    getUVHeight: () => 16,
  });
  (Project as any).textures = [hdTex];
  Outliner.root = [new MockCube({
    from: [0, 0, 0], to: [8, 8, 8], texture: hdTex.uuid,
    faces: { north: { uv: [0, 0, 8, 8], rotation: 0, enabled: true, texture: hdTex.uuid } },
  })];
  const r = serializeProject();
  assert.equal(r.ok, true);
  if (!r.ok) return;
  assert.deepEqual(r.payload.cubes[0].texture_size, [16, 16], 'UV 归一化分母必须取 UV 空间而非像素尺寸');
});

test('face.texture === null（Blockbench 剔除面）不进 uv 且触发指纹变化', () => {
  reset();
  const c = new MockCube({
    from: [0, 0, 0], to: [8, 8, 8],
    faces: {
      north: { uv: [0, 0, 8, 8], rotation: 0, enabled: true, texture: false },
      south: { uv: [0, 0, 8, 8], rotation: 0, enabled: true, texture: null },
    },
  });
  Outliner.root = [c];
  const r = serializeProject();
  assert.equal(r.ok, true);
  if (!r.ok) return;
  assert.ok(r.payload.cubes[0].uv?.north);
  assert.equal(r.payload.cubes[0].uv?.south, undefined, 'texture===null 的面视为禁用面不导出');
  const fp1 = projectFingerprint();
  c.faces.south.texture = false;
  assert.notEqual(projectFingerprint(), fp1, 'texture null→false 必须改变指纹');
});

test('Mesh 导出使用 getSortedVertices() 凸序与纹理名，动画导出 snapping 为 fps，快照含工程绑定字段', () => {
  reset();
  const savedUuid = (Project as any).uuid;
  (Project as any).uuid = 'bb-proj-uuid-1';
  const tex = new MockTexture({ name: 'mesh_skin.png', width: 32, height: 32 });
  (Project as any).textures = [tex];
  const mesh = new MockPolyMesh();
  (mesh.faces as any).quad = {
    vertices: ['a', 'c', 'b', 'd'],
    getSortedVertices: () => ['a', 'b', 'd', 'c'],
    uv: { a: [0, 0], b: [8, 0], c: [0, 8], d: [8, 8] },
    texture: tex.uuid,
  };
  (mesh.vertices as any).d = [2, 2, 0];
  Outliner.root = [mesh];
  const anim = Object.assign(new MockAnimation({ name: 'Run', length: 1, loop: 'loop' }), { snapping: 30 });
  AnimationItem.all = [anim];
  try {
    const r = serializeProject();
    assert.equal(r.ok, true);
    if (!r.ok) return;
    assert.deepEqual(r.payload.meshes?.[0].faces.quad.vertices, ['a', 'b', 'd', 'c']);
    assert.equal(r.payload.meshes?.[0].faces.quad.texture, 'mesh_skin.png', 'Mesh 面纹理按名称导出');
    assert.equal(r.payload.animations[0].fps, 30, '动画 fps 取自 anim.snapping');
    assert.equal(r.payload.project_id, 'bb-proj-uuid-1');
    assert.equal(r.payload.project_name, 'TestProject');
    assert.equal(typeof r.payload.session_id, 'string');
    assert.equal(typeof r.payload.revision, 'number');
  } finally {
    (Project as any).uuid = savedUuid;
  }
});

test('snapshot expands uniform numeric strings, preserves expressions and sends playback metadata', () => {
  reset();
  const group = new MockGroup({ name: 'Hat' });
  Outliner.root = [group];
  const uniform = Object.assign(new MockKeyframe({
    data_points: [{ x: '0', y: '', z: '' }, { x: '-1.5', y: '', z: '' }],
  }), { uniform: true });
  const selected = new MockAnimation({ name: 'Active', animators: {
    hat: new MockBoneAnimator({ group, scale: [
      uniform,
      new MockKeyframe({ time: 1, data_points: [{ x: '+.5', y: '-1.5', z: '2e+1' }] }),
      new MockKeyframe({ time: 2, data_points: [{ x: 'query.anim_time', y: '0', z: 0 }] }),
    ] }),
  } });
  const overlay = Object.assign(new MockAnimation({ name: 'Overlay' }), { playing: true });
  AnimationItem.all = [selected, overlay, new MockAnimation({ name: 'Stopped' })];
  const savedAnimation = globalThis.Animation;
  const savedTimeline = globalThis.Timeline;
  globalThis.Animation = { selected };
  globalThis.Timeline = { time: .125 };
  (Project as any).variable_placeholders = 'query.hat_scale = 0';
  try {
    const fingerprints = objectFingerprints();
    Object.assign(group, { visibility: false });
    assert.notEqual(objectFingerprints().get(`b:${group.uuid}`), fingerprints.get(`b:${group.uuid}`));
    applier.animIds.set(selected, 'stable-active');
    applier.animIds.set(overlay, 'stable-overlay');
    const result = serializeProject();
    assert.ok(result.ok);
    const { payload } = result;
    assert.equal(payload.bones.find(b => b.id === group.uuid)?.visibility, false);
    assert.equal(payload.active_animation_id, 'stable-active');
    assert.deepEqual(payload.playing_animation_ids, ['stable-overlay']);
    assert.equal(payload.timeline_time, .125);
    assert.equal(payload.molang_variables, 'query.hat_scale = 0');
    const [zero, numeric, expr] = payload.animations[0].bones[group.uuid].scale;
    assert.deepEqual(zero.value, [0, 0, 0]);
    assert.deepEqual(zero.post, [-1.5, -1.5, -1.5]);
    assert.deepEqual(numeric.value, [.5, -1.5, 20]);
    assert.equal(expr.expr?.x, 'query.anim_time');
  } finally {
    globalThis.Animation = savedAnimation;
    globalThis.Timeline = savedTimeline;
    delete (Project as any).variable_placeholders;
  }
});

test('状态机不进入动作列表，手柄单独变化会推送，post 表达式不丢失', () => {
  reset();
  const g = new MockGroup({name: 'arm'});
  Outliner.root = [g];
  const k = new MockKeyframe({time: 0, interpolation: 'bezier', data_points: [
    {x: 1, y: 2, z: 3}, {x: 'q.anim_time', y: 2, z: 3},
  ]});
  k.bezier_right_time = [.23, .2, .17];
  const clip = new MockAnimation({animators: {
    arm: new MockBoneAnimator({group:g, rotation:[k]}),
  }});
  AnimationItem.all = [clip, {states: [], playing: true, uuid:'state-machine'}];
  const r = serializeProject();
  assert.equal(r.ok, true);
  assert.equal(r.payload.animations.length, 1);
  assert.deepEqual(r.payload.playing_animation_ids, []);
  const frame = r.payload.animations[0].bones[g.uuid].rotation[0];
  assert.deepEqual(frame.expr, {x:1, y:2, z:3});
  assert.deepEqual(frame.post, ['q.anim_time', 2, 3]);
  const before = projectFingerprint();
  k.bezier_right_time[0] = .3;
  assert.notEqual(before, projectFingerprint());
  assert.deepEqual(frame.bezier_right_time, [.23, .2, .17]);
});
