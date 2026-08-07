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
  const def = await loadPlugin();
  try {
    await fn(def);
  } finally {
    def.onunload();
  }
}

test('推送带单调递增 seq，并持久化到 localStorage', async () => {
  fetchQueue = [{ status: 200 }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    const g = addBone('BoneA');
    markDirty();
    await sleep(700); // QUIET_MS 500 + 缓冲
    assert.equal(fetchCalls.length, 1, '第一次编辑应推送一次');
    assert.equal(fetchCalls[0].body.seq, 1);
    assert.equal(localStorageMock.getItem('blockblend_seq'), '1');

    renameBone(g, 'BoneB');
    markDirty();
    await sleep(700);
    assert.equal(fetchCalls.length, 2, '第二次编辑应推送一次');
    assert.equal(fetchCalls[1].body.seq, 2, 'seq 单调递增');
    assert.equal(localStorageMock.getItem('blockblend_seq'), '2');
  });
});

test('推送失败（接收端不可达）退避重试，恢复后补发', async () => {
  fetchQueue = [{ reject: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    addBone('BoneA');
    markDirty();
    await sleep(700); // 首次推送 → reject
    assert.equal(fetchCalls.length, 1);
    await sleep(1400); // 退避 1s → 重试 → 200
    assert.equal(fetchCalls.length, 2, '失败后应自动重试');
    assert.equal(fetchCalls[1].body.seq, 2, '重试使用新 seq（跳过 BL 端 stale 判定）');
    assert.equal(localStorageMock.getItem('blockblend_seq'), '2');
    // 重试成功 → 不再有后续重试
    await sleep(1200);
    assert.equal(fetchCalls.length, 2, '成功后不应继续重试');
  });
});

test('stale 响应：基线不动、不重试，下次编辑重发全部未确认变化', async () => {
  fetchQueue = [{ status: 200, body: { ok: true, stale: true } }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    const g = addBone('BoneA');
    markDirty();
    await sleep(700);
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].body.seq, 1);
    // stale 不触发退避重试
    await sleep(1200);
    assert.equal(fetchCalls.length, 1, 'stale 不应触发重试');
    // 再次编辑 → 重发（基线未前移 → 全量未确认变化）
    renameBone(g, 'BoneB');
    markDirty();
    await sleep(700);
    assert.equal(fetchCalls.length, 2);
    assert.equal(fetchCalls[1].body.seq, 2);
  });
});

test('fetch 在途去重：在途期间的编辑完成后自动重推', async () => {
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    const g = addBone('BoneA');
    markDirty();
    await sleep(700); // fetch#1 发出（pending）
    assert.equal(fetchCalls.length, 1);

    renameBone(g, 'BoneB');
    markDirty(); // 在途期间的新编辑
    await sleep(700); // detectAndPush → pushSnapshot → 在途 → repushPending
    assert.equal(fetchCalls.length, 1, '在途期间不应并发发出第二个 POST');

    pendingResolvers.shift()!(
      new Response(JSON.stringify({ ok: true }), { status: 200 }));
    await sleep(100); // 完成后 finally → 自动重推
    assert.equal(fetchCalls.length, 2, '在途完成后应补推最新增量');
    assert.equal(fetchCalls[1].body.seq, 2);
  });
});

test('在途窗口内编辑并入推送完成（基线不得吞掉编辑）', async () => {
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    const g = addBone('BoneA');
    markDirty();
    await sleep(700); // fetch#1 发出（pending）
    assert.equal(fetchCalls.length, 1);

    // 编辑 E2 在 fetch#1 在途期间发生，且 resolve 先于 E2 的静默窗口到期：
    // 旧实现 pushBaseline = 完成时的 projectFingerprint()（含 E2）→
    // 500ms 后 detectAndPush 判 fp == baseline → E2 永久丢失。
    // 修复：基线 = 序列化快照时刻指纹（含 E1 不含 E2）→ E2 被补推。
    renameBone(g, 'BoneB');
    markDirty();
    pendingResolvers.shift()!(
      new Response(JSON.stringify({ ok: true }), { status: 200 }));
    await sleep(50); // fetch#1 完成（此时 E2 静默窗口未到）
    assert.equal(fetchCalls.length, 1, 'fetch#1 完成后不应立即补推（repushPending 未设）');

    await sleep(700); // E2 静默窗口 → detectAndPush：fp ≠ 基线 → 补推
    assert.equal(fetchCalls.length, 2, '在途编辑不得被基线吞掉');
    assert.equal(fetchCalls[1].body.seq, 2);
    assert.equal(fetchCalls[1].body.bones[0].name, 'BoneB', '补推内容含 E2 变化');
  });
});

test('场景切换（load_project）重置增量基线 → 下次推送全量不带 deleted', async () => {
  // 回归（2026-08-07）：旧工程同步后 sentFps 含旧 id；切工程后若基线不动，
  // 新工程对象全算新增、旧工程 id 全进 deleted → BL 端按 deleted 误删共享
  // id 对象（复制场景 blockblend_id 保留）。修复：切工程重置 sentFps 为空表
  // → serializeIncremental 首推全量（无 deleted 字段），BL 端差集合并安全。
  fetchQueue = [{ status: 200 }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    // 工程 A：同步一次（sentFps 前移为 A 的指纹表）
    addBone('BoneA');
    markDirty();
    await sleep(700);
    assert.equal(fetchCalls.length, 1, '工程 A 首次推送');
    assert.equal(fetchCalls[0].body.deleted, undefined, '首推全量不带 deleted');

    // 切工程：load_project 事件 → 旧基线作废，下次必须全量首推
    resetOutliner();
    addBone('BoneB');  // 新工程内容
    (listeners['load_project'] ?? []).forEach((cb) => cb());
    await sleep(700);
    assert.equal(fetchCalls.length, 2, '切工程后应推送一次');
    assert.equal(fetchCalls[1].body.deleted, undefined,
      '切工程后首推必须全量（不带 deleted）——旧工程 id 不得进 deleted 被误删');
    assert.ok(fetchCalls[1].body.bones.some((b: any) => b.name === 'BoneB'),
      '推送内容为新工程');

    // 后续编辑恢复增量语义
    const g = (globalThis as any).Outliner.root[0];
    g.name = 'BoneB2';
    markDirty();
    await sleep(700);
    assert.equal(fetchCalls.length, 3);
    assert.ok(Array.isArray(fetchCalls[2].body.deleted),
      '切工程后的后续编辑恢复增量（deleted 数组存在）');
  });
});

test('fetch 超时（BL 无响应）→ abort → 退避重试，不永久卡死 pushing', async () => {
  // 回归（2026-08-07）：pushSnapshot 的 fetch 无超时——BL 进程挂起/崩溃但
  // 端口未关时 fetch 永久 pending → pushing 卡 True → 后续编辑只进
  // repushPending 永不推送（同步静默失效）。超时后必须走退避重试。
  settingsOverrides.pushTimeoutMs = 50;
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    settingsOverrides.pushTimeoutMs = 50; // withPlugin 已重置，回调内再注入
    addBone('BoneA');
    markDirty();
    await sleep(700); // fetch#1 发出（pending）
    assert.equal(fetchCalls.length, 1);

    // 50ms 后 abort → fetch reject（AbortError）→ 退避重试（1s）
    await sleep(1300);
    assert.equal(fetchCalls.length, 2, '超时后应自动退避重试，不永久卡死');
    assert.equal(fetchCalls[1].body.seq, 2, '重试使用新 seq');
    // 重试成功 → 不再重试
    await sleep(1200);
    assert.equal(fetchCalls.length, 2, '成功后不应继续重试');
  });
});
