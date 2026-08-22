// 验证 BB 端推送链路（2026-08-07）：
// - seq 单调递增 + localStorage 持久化（插件重载后不归零，防 BL 端 stale 全拒）
// - 200+非 stale → 增量基线前移；失败 → 指数退避重试（BL 恢复后自动补发）
// - 200+stale → 基线不动、不重试（内容已被更新推送覆盖）
// - fetch 在途去重：在途期间的编辑完成后自动重推
// 每个用例用带 query 的 import 拿到独立模块实例（隔离模块级状态）。
import { test } from 'node:test';
import assert from 'node:assert/strict';

let caseNo = 0;

// ---- mock 全局 ----
const listeners: Record<string, Array<() => void>> = {};
const localStorageMock = {
  _m: new Map<string, string>(),
  getItem(k: string) { return this._m.get(k) ?? null; },
  setItem(k: string, v: string) { this._m.set(k, String(v)); },
  removeItem(k: string) { this._m.delete(k); },
};

// fetch 队列：每个测试预置响应；push 到 fetchCalls 供断言
let fetchQueue: Array<{
  status?: number; body?: any; reject?: boolean; pending?: boolean;
}> = [];
let fetchCalls: Array<{ url: string; body: any }> = [];
let pendingResolvers: Array<(r: Response) => void> = [];

(globalThis as any).fetch = async (url: string, opts: any) => {
  const c = fetchQueue.shift() ?? { status: 200, body: { ok: true } };
  fetchCalls.push({ url, body: JSON.parse(opts.body) });
  if (c.reject) throw new Error('connection refused');
  if (c.pending) {
    // 支持 abort：signal 触发时 reject（模拟 PUSH_TIMEOUT_MS 超时）
    return new Promise<Response>((res, rej) => {
      pendingResolvers.push(res);
      opts?.signal?.addEventListener('abort', () =>
        rej(new DOMException('aborted', 'AbortError')));
    });
  }
  return new Response(JSON.stringify(c.body ?? { ok: true }), {
    status: c.status ?? 200,
    headers: { 'Content-Type': 'application/json' },
  });
};

let pluginDef: any = null;
(globalThis as any).BBPlugin = {
  register(_name: string, def: any) { pluginDef = def; return def; },
};
(globalThis as any).Blockbench = {
  on: (ev: string, cb: () => void) => {
    const arr = (listeners[ev] ??= []);
    arr.push(cb);
    // 真正移除：onunload 后旧实例的回调不得被新测试误触发（否则跨测试泄漏）
    return { delete: () => {
      const i = arr.indexOf(cb);
      if (i >= 0) arr.splice(i, 1);
    } };
  },
  showQuickMessage: () => { },
  showMessageBox: () => { },
};
(globalThis as any).Settings = {
  get: (k: string) => {
    if (k === 'blockblend_port') return '0';
    if (k === 'blockblend_push_timeout_ms') return settingsOverrides.pushTimeoutMs ?? undefined;
    return undefined;
  },
};
// 测试注入：Settings 键覆盖（超时/调试等）。每测试重置。
const settingsOverrides: { pushTimeoutMs?: number } = {};
(globalThis as any).Setting = class { delete() { } };
(globalThis as any).Format = { id: 'bedrock' };
(globalThis as any).Outliner = { root: [], nodes: [] };
(globalThis as any).AnimationItem = { all: [] };
(globalThis as any).Project = { name: 'Test', textures: [] };
(globalThis as any).Undo = { initEdit() { }, finishEdit() { }, cancelEdit() { } };
(globalThis as any).Canvas = { updateAll() { } };
(globalThis as any).localStorage = localStorageMock;
// mock net：Node 原生 net 适配（端口 0 = 随机，避免冲突）
const net = await import('node:net');
(globalThis as any).requireNativeModule = () => ({
  createServer(cb: any) { return net.createServer(cb); },
});

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// 轮询等待条件成立（带超时）。裸 sleep(700) 等 500ms 静默窗口只有 200ms
// 余量，全套 8 个测试文件并发时事件循环被挤占、真实定时器延迟，断言偶发
// 失败（2026-08-13 场景切换用例 flake）。正向断言改用轮询，不看墙钟。
async function waitFor(pred: () => boolean, timeoutMs = 3000, what = 'condition') {
  const start = Date.now();
  while (!pred()) {
    if (Date.now() - start > timeoutMs) {
      throw new Error(`waitFor 超时: ${what}`);
    }
    await sleep(20);
  }
}

// 最小 Group mock：projectFingerprint/objectFingerprints 遍历 Outliner 用。
// 空工程指纹恒定（decidePush 基线命中）→ 必须真实改变 Outliner 内容才能触发推送。
let uuidSeq = 0;
class MockGroup {
  type = 'group';
  uuid: string;
  name: string;
  children: any[];
  origin: [number, number, number];
  rotation: [number, number, number];
  constructor(opts: any = {}) {
    this.uuid = opts.uuid ?? `g${++uuidSeq}`;
    this.name = opts.name ?? 'Bone';
    this.children = opts.children ?? [];
    this.origin = opts.origin ?? [0, 0, 0];
    this.rotation = opts.rotation ?? [0, 0, 0];
  }
}

function resetOutliner() {
  (globalThis as any).Outliner = { root: [], nodes: [] };
}

function addBone(name = 'Bone') {
  const g = new MockGroup({ name });
  (globalThis as any).Outliner = { root: [g], nodes: [g] };
  return g;
}

function renameBone(g: MockGroup, name: string) {
  g.name = name;
}

async function loadPlugin() {
  await import(`./index.ts?case=${++caseNo}`);
  const def = pluginDef;
  pluginDef = null;
  assert.ok(def, 'BBPlugin.register 应被调用（onload 未执行则链路不通）');
  def.onload();
  return def;
}

function markDirty() {
  (listeners['finished_edit'] ?? []).forEach((cb) => cb());
}

function resetListeners() {
  for (const k of Object.keys(listeners)) delete listeners[k];
}

async function withPlugin(fn: (def: any) => Promise<void> | void) {
  settingsOverrides.pushTimeoutMs = undefined;
  // 上一测试若有 pending fetch 被 abort（超时用例），其 resolver 会留在队列里，
  // 下一测试 shift 时拿到的是别人的 resolver → 本测试的 fetch 永不完成。
  pendingResolvers = [];
  const def = await loadPlugin();
  try {
    await fn(def);
  } finally {
    def.onunload();
  }
}

test('禁用自动推送：BB 编辑不再触发 BB→BL 推送（2026-08-18 手动模式）', async () => {
  // 用户决策：BL→BB 实时 + BB→BL 手动（BL 点「同步到 Blender」拉取）。
  // onload 不再注册 finished_edit/load_project/new_project 监听器 → markDirty
  // 派发事件无人消费，fetchCalls 不应增长（无自动推送）。
  fetchQueue = [];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    addBone('BoneA');
    markDirty();          // 派发 finished_edit（模拟 BB 编辑）——禁用后无监听器
    await sleep(700);     // 潜在 500ms 静默 + 推送窗口（负向等待：验证不发生）
    assert.equal(fetchCalls.length, 0, '禁用后编辑不触发自动推送');

    // load_project 也不触发
    resetOutliner();
    addBone('BoneB');
    (listeners['load_project'] ?? []).forEach((cb) => cb());
    await sleep(700);
    assert.equal(fetchCalls.length, 0, '切工程也不触发自动推送');
  });
});

test('switchBlockbenchMode：切动画/编辑模式，缺模式报错（2026-08-22）', async () => {
  const calls: string[] = [];
  const options = {
    edit: { select() { calls.push('edit'); } },
    animate: { select() { calls.push('animate'); } },
  };
  const mod = await import(`./index.ts?case=${++caseNo}`);
  const r1 = mod.switchBlockbenchMode('animate', options);
  assert.deepEqual(r1, { ok: true });
  const r2 = mod.switchBlockbenchMode('edit', options);
  assert.deepEqual(r2, { ok: true });
  assert.deepEqual(calls, ['animate', 'edit'], '按 mode 选对应 Mode.select()');
  // BB 无该模式（condition 未满足时 options 里缺项）：明确报错不静默
  const r3 = mod.switchBlockbenchMode('edit', {});
  assert.equal(r3.ok, false);
  assert.ok(r3.error && r3.error.includes('edit'), r3.error);
});
