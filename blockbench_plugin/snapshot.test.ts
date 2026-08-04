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
    this.texture = opts.texture ?? false;
    this.faces = opts.faces ?? undefined;
  }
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
  constructor(opts: any = {}) {
    this.time = opts.time ?? 0;
    this.interpolation = opts.interpolation ?? 'linear';
    this.values = opts.values ?? [0, 0, 0];
    this.molang = opts.molang ?? false;
  }
  get(axis: string): number | string {
    if (this.molang) return 'query.anim_time';
    const idx = { x: 0, y: 1, z: 2 }[axis];
    return this.values[idx];
  }
}
class MockBoneAnimator {
  group: any;
  rotations: any[];
  position: any[];
  scale: any[];
  constructor(opts: any = {}) {
    this.group = opts.group ?? null;
    this.rotations = opts.rotations ?? [];
    this.position = opts.position ?? [];
    this.scale = opts.scale ?? [];
  }
  getGroup() { return this.group; }
}
// 无 getGroup 的 animator(模拟 EffectAnimator 等)
class MockEffectAnimator {
  rotations: any[];
  position: any[];
  scale: any[];
  constructor(opts: any = {}) {
    this.rotations = opts.rotations ?? [];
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
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? nextUuid('a');
    this.name = opts.name ?? 'Anim';
    this.length = opts.length ?? 1;
    this.loop = opts.loop ?? 'once';
    this.animators = opts.animators ?? {};
  }
}

globalThis.Outliner = { root: [] as any[] };
globalThis.Project = { name: 'TestProject' };
globalThis.Format = { id: 'bedrock' };
globalThis.AnimationItem = { all: [] as any[] };

const { serializeProject, parseDomains, projectFingerprint, decidePush, QUIET_MS } = await import('./snapshot.ts');
const { applier } = await import('./applier.ts');

// 清理:每次测试前重置工程与 applier 反查映射(避免跨测试串扰)
function reset() {
  Outliner.root = [];
  AnimationItem.all = [];
  (Project as any).textures = [];
  applier.boneIds.clear();
  applier.cubeIds.clear();
  applier.animIds.clear();
}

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
  assert.equal(p.version, 2);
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

test('cube 无纹理 → uv/texture/texture_size 为 null', () => {
  reset();
  Outliner.root = [new MockCube({ from: [0, 0, 0], to: [8, 8, 8] })];
  const c = (serializeProject() as { ok: true; payload: any }).payload.cubes[0];
  assert.equal(c.uv, null);
  assert.equal(c.texture, null);
  assert.equal(c.texture_size, null);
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
        rotations: [new MockKeyframe({ time: 0, interpolation: 'linear', values: [0, 0, 0] })],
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

test('bezier→catmullrom,molang 字符串兜底 0,hold→once', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  Outliner.root = [g];
  const anim = new MockAnimation({
    name: 'S',
    length: 1,
    loop: 'hold',
    animators: {
      a1: new MockBoneAnimator({
        group: g,
        rotations: [
          new MockKeyframe({ time: 0, interpolation: 'bezier', values: [1, 2, 3] }),
          new MockKeyframe({ time: 1, interpolation: 'linear', molang: true }),
        ],
      }),
    },
  });
  AnimationItem.all = [anim];
  const a = (serializeProject() as { ok: true; payload: any }).payload.animations[0];
  assert.equal(a.loop, 'once', '非 loop 值(含 hold)一律映射 once');
  const ch = a.bones[g.uuid];
  assert.equal(ch.rotation[0].interpolation, 'catmullrom');
  assert.equal(ch.rotation.length, 1, 'molang 字符串 keyframe 跳过（防 scale 0 塌缩）');
});

test('非 Bedrock 格式返回 error', () => {
  reset();
  Format.id = 'generic';
  const r = serializeProject();
  assert.equal(r.ok, false);
  assert.match((r as { ok: false; error: string }).error, /Bedrock/);
  Format.id = 'bedrock';
});

test('locator/texture_mesh/null_object 跳过', () => {
  reset();
  Outliner.root = [new MockLocator(), new MockTextureMesh(), { type: 'null_object', uuid: 'no1', name: 'N' }];
  const p = (serializeProject() as { ok: true; payload: any }).payload;
  assert.equal(p.bones.length, 1, '只有合成根 bb_root');
  assert.equal(p.cubes.length, 0);
});

test('domains=model 时跳过动画序列化(几何保留)', () => {
  reset();
  const g = new MockGroup({ name: 'Bone' });
  const c = new MockCube({ name: 'C1', from: [-8, -8, -8], to: [8, 8, 8] });
  Outliner.root = [g, c];
  const anim = new MockAnimation({
    name: 'Walk', length: 2, loop: 'loop',
    animators: { a1: new MockBoneAnimator({ group: g, rotations: [new MockKeyframe({ time: 0, values: [0, 0, 0] })] }) },
  });
  AnimationItem.all = [anim];
  const p = (serializeProject(['model']) as { ok: true; payload: any }).payload;
  assert.equal(p.animations.length, 0, '模型域裁剪后无动画');
  assert.equal(p.cubes.length, 1, '几何照常序列化');
  assert.equal(p.bones.length, 2, 'bb_root + Bone');
  // 全量(缺省)时动画仍在
  const full = (serializeProject() as { ok: true; payload: any }).payload;
  assert.equal(full.animations.length, 1);
});

test('parseDomains 解析 query 值', () => {
  assert.deepEqual(parseDomains('model'), ['model']);
  assert.deepEqual(parseDomains('animation'), ['animation']);
  assert.deepEqual(parseDomains('model,animation'), ['model', 'animation']);
  assert.deepEqual(parseDomains(''), undefined);
  assert.deepEqual(parseDomains(undefined), undefined);
  assert.deepEqual(parseDomains('bogus'), undefined, '非法值全部过滤 → 全量');
  assert.deepEqual(parseDomains('model,bogus'), ['model'], '非法项过滤,合法项保留');
});

test('decidePush 静默窗口：基线命中不推、变化重置计时、静默后推', () => {
  // 基线命中 → 不推，重置计时
  assert.deepEqual(decidePush('fp1', 'fp1', 0, 'fp1', 1000), { push: false, dirtySince: 0 });
  // 首次变化（fp ≠ lastFp）→ 开始计时，不推
  assert.deepEqual(decidePush('fp2', 'fp1', 0, 'fp1', 1000), { push: false, dirtySince: 1000 });
  // 指纹稳定但未到窗口 → 不推，保持计时
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 'fp2', 1300), { push: false, dirtySince: 1000 });
  // 指纹稳定且到达窗口 → 推，重置
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 'fp2', 1500), { push: true, dirtySince: 0 });
  // 边界：正好 QUIET_MS
  assert.deepEqual(decidePush('fp2', 'fp1', 1000, 'fp2', 1000 + QUIET_MS), { push: true, dirtySince: 0 });
  // 变化持续（fp ≠ lastFp）→ 重置计时（编辑中不推）
  assert.deepEqual(decidePush('fp3', 'fp1', 1000, 'fp2', 1500), { push: false, dirtySince: 1500 });
  // 基线为 null（插件刚启动）→ 首轮开始计时
  assert.deepEqual(decidePush('fp1', null, 0, null, 10), { push: false, dirtySince: 10 });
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
    animators: { a1: new MockBoneAnimator({ group: g, rotations: [new MockKeyframe({ time: 0, values: [0, 0, 0] })] }) },
  });
  AnimationItem.all = [anim];
  const fp1 = projectFingerprint();
  anim.animators.a1.rotations[0].values = [10, 0, 0];
  assert.notEqual(projectFingerprint(), fp1, 'keyframe 值变化 → 指纹变');
  anim.animators.a1.rotations.push(new MockKeyframe({ time: 1, values: [1, 1, 1] }));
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
        rotations: [new MockKeyframe({ time: 0, interpolation: 'linear', values: [1, 0, 0] })],
      }),
      // group 为 null 的 BoneAnimator 也应跳过
      b1: new MockBoneAnimator({ group: null, rotations: [new MockKeyframe({ time: 0, values: [5, 0, 0] })] }),
    },
  });
  AnimationItem.all = [anim];
  const a = (serializeProject() as { ok: true; payload: any }).payload.animations[0];
  assert.deepEqual(a.bones, {}, 'effect/无 group 的 animator 不产生通道');
});
