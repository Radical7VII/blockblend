// 验证模型域保护：Blender 只推动画域时，server 层用 BB 自身快照填充几何，
// 保证 BB 模型永不被 Blender 的空/旧几何覆盖。纯函数测试，无需 BB 全局。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { SyncPayload } from './types.ts';
import { protectModelDomain } from './server.ts';

const base: SyncPayload = {
  protocol: 'blockblend',
  version: 2,
  source: 'blender',
  scene_id: 'bl-scene-1',
  scale: 16,
  bones: [],
  cubes: [],
  animations: [],
};

const bbBones = [{ id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] }];
const bbCubes = [{ id: 'c1', name: 'C1', bone: 'bb_root', origin: [-8, -8, -8], size: [16, 16, 16], pivot: [0, 0, 0], rotation: [0, 0, 0], inflate: 0, uv: null, texture: null, texture_size: null }];

function bbSnapshot(): { ok: true; payload: SyncPayload } {
  return {
    ok: true,
    payload: { ...base, source: 'blockbench', scale: 1.0, bones: bbBones, cubes: bbCubes },
  };
}

test('domains 不含 model → 几何被 BB 自身快照填充', () => {
  const payload: SyncPayload = { ...base, domains: ['animation'] };
  const out = protectModelDomain(payload, bbSnapshot);
  assert.equal(out.bones, bbBones, '几何替换为 BB 当前工程快照');
  assert.equal(out.cubes, bbCubes);
  assert.deepEqual(out.domains, ['animation'], 'domains 标记保留');
  assert.equal(out.scene_id, 'bl-scene-1', 'scene_id 等其余字段不动');
});

test('无 domains 字段（旧客户端）→ 不填充', () => {
  const out = protectModelDomain({ ...base }, bbSnapshot);
  assert.deepEqual(out.bones, [], '旧 payload 全量语义,几何不被替换');
});

test('domains 含 model → 不填充,不调用快照', () => {
  let called = false;
  const payload: SyncPayload = { ...base, domains: ['model', 'animation'] };
  const out = protectModelDomain(payload, () => {
    called = true;
    return bbSnapshot();
  });
  assert.equal(called, false);
  assert.deepEqual(out.bones, []);
});

test('BB 快照失败 → 保持原 payload(不掩盖错误)', () => {
  const payload: SyncPayload = { ...base, domains: ['animation'] };
  const out = protectModelDomain(payload, () => ({ ok: false, error: 'no bedrock' }));
  assert.deepEqual(out.bones, []);
});
