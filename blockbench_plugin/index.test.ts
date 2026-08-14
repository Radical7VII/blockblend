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

test('推送带单调递增 seq，并持久化到 localStorage', async () => {
  fetchQueue = [{ status: 200 }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    const g = addBone('BoneA');
    markDirty();
    await waitFor(() => fetchCalls.length >= 1, 3000, '第一次编辑推送');
    assert.equal(fetchCalls.length, 1, '第一次编辑应推送一次');
    assert.equal(fetchCalls[0].body.seq, 1);
    assert.equal(localStorageMock.getItem('blockblend_seq'), '1');

    renameBone(g, 'BoneB');
    markDirty();
    await waitFor(() => fetchCalls.length >= 2, 3000, '第二次编辑推送');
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
    await waitFor(() => fetchCalls.length >= 1, 3000, '首次推送');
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
    await waitFor(() => fetchCalls.length >= 1, 3000, '首推');
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].body.seq, 1);
    // stale 不触发退避重试
    await sleep(1200);
    assert.equal(fetchCalls.length, 1, 'stale 不应触发重试');
    // 再次编辑 → 重发（基线未前移 → 全量未确认变化）
    renameBone(g, 'BoneB');
    markDirty();
    await waitFor(() => fetchCalls.length >= 2, 3000, '再次编辑重发');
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
    await waitFor(() => fetchCalls.length >= 1, 3000, 'fetch#1 发出');
    assert.equal(fetchCalls.length, 1);

    renameBone(g, 'BoneB');
    markDirty(); // 在途期间的新编辑
    // 等 detectAndPush 跑（在途 → repushPending=true）。无法直接观察
    // repushPending，只能等静默窗口过去；全套并发时 500ms 定时器可能延迟，
    // 700 只留 200ms 余量会 flake（2026-08-13），加到 1500。
    await sleep(1500);
    assert.equal(fetchCalls.length, 1, '在途期间不应并发发出第二个 POST');

    pendingResolvers.shift()!(
      new Response(JSON.stringify({ ok: true }), { status: 200 }));
    await waitFor(() => fetchCalls.length >= 2, 3000, '在途完成后补推');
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
    await waitFor(() => fetchCalls.length >= 1, 3000, 'fetch#1 发出');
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

    // E2 静默窗口 → detectAndPush：fp ≠ 基线 → 补推（等真实信号 fetchCalls）
    await waitFor(() => fetchCalls.length >= 2, 3000, '补推 E2');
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
    // flake 修复（2026-08-13）：裸 sleep(700) 只有 200ms 余量，全套并发时
    // 真实定时器延迟超余量 → 偶发断言失败。改为轮询 fetchCalls 这个真实信号。
    await waitFor(() => fetchCalls.length >= 1, 3000, '工程 A 首次推送');
    assert.equal(fetchCalls.length, 1, '工程 A 首次推送');
    assert.equal(fetchCalls[0].body.deleted, undefined, '首推全量不带 deleted');

    // 切工程：load_project 事件 → 旧基线作废，下次必须全量首推
    resetOutliner();
    addBone('BoneB');  // 新工程内容
    (listeners['load_project'] ?? []).forEach((cb) => cb());
    await waitFor(() => fetchCalls.length >= 2, 3000, '切工程后推送');
    assert.equal(fetchCalls.length, 2, '切工程后应推送一次');
    assert.equal(fetchCalls[1].body.deleted, undefined,
      '切工程后首推必须全量（不带 deleted）——旧工程 id 不得进 deleted 被误删');
    assert.ok(fetchCalls[1].body.bones.some((b: any) => b.name === 'BoneB'),
      '推送内容为新工程');

    // 后续编辑恢复增量语义
    const g = (globalThis as any).Outliner.root[0];
    g.name = 'BoneB2';
    markDirty();
    await waitFor(() => fetchCalls.length >= 3, 3000, '后续增量编辑推送');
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
    await waitFor(() => fetchCalls.length >= 1, 3000, 'fetch#1 发出');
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

test('onunload 清退避定时器：重载后旧退避定时器不得再推送', async () => {
  // 回归（2026-08-13）：onunload 只清 quietTimer，不清 retryTimer → 推送失败进入
  // 退避期（1→10s）时用户禁用/重载插件，旧定时器到期仍执行 pushSnapshot 继续
  // POST，新旧会话叠加并发推送（重载后 unloaded 复位，短路兜不住旧定时器）。
  fetchQueue = [{ reject: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async (def) => {
    addBone('BoneA');
    markDirty();
    await sleep(700); // 首推 → reject → 退避 1s
    assert.equal(fetchCalls.length, 1);

    def.onunload(); // 退避期内禁用（withPlugin 的 finally 会再调一次，须幂等）
    def.onload();   // 用户立刻重新启用插件
    await sleep(1500); // 旧退避定时器的到期时刻已过
    assert.equal(fetchCalls.length, 1,
      '卸载未清退避定时器 → 重载后旧定时器复活推送（新旧会话叠加）');
  });
});

test('卸载后在途推送失败不得重新排定重试（unloaded 短路）', async () => {
  // 回归（2026-08-13）：onunload 清定时器还不够——在途 fetch 的失败分支会在
  // 卸载之后再次 scheduleRetry（此时 retryTimer 已被清为 null，可自由排定）→
  // 定时器到期继续 POST。pushSnapshot 入口须按 unloaded 标志短路。
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async (def) => {
    addBone('BoneA');
    markDirty();
    await waitFor(() => fetchCalls.length >= 1, 3000, 'fetch#1 发出');
    assert.equal(fetchCalls.length, 1);

    def.onunload(); // 在途期间用户禁用插件
    // 在途 fetch 在卸载之后才返回 500 → 失败分支 scheduleRetry()
    pendingResolvers.shift()!(
      new Response(JSON.stringify({ ok: false }), { status: 500 }));
    await sleep(1500); // 退避 1s 到期
    assert.equal(fetchCalls.length, 1, '卸载后不得再发起推送');
  });
});

test('onunload 重置在途推送标志：重载后首次编辑必须能推送', async () => {
  // 回归（2026-08-13）：onunload 不重置 pushing/repushPending → 在推送在途时
  // 禁用插件，pushing 残留 true；重新启用后（同一模块实例）每次编辑都被当成
  // 「在途」只进 repushPending，永不 POST —— 同步静默失效直到 Blockbench 重启。
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async (def) => {
    const g = addBone('BoneA');
    markDirty();
    await waitFor(() => fetchCalls.length >= 1, 3000, 'fetch#1 发出（pushing=true）');
    assert.equal(fetchCalls.length, 1);

    def.onunload(); // 在途期间禁用
    def.onload();   // 重新启用（旧 fetch 仍挂着，不得卡住新会话）

    renameBone(g, 'BoneB');
    markDirty();
    await waitFor(() => fetchCalls.length >= 2, 3000, '重载后编辑推送');
    assert.equal(fetchCalls.length, 2, '重载后的编辑必须能推送（pushing 未残留）');
  });
});

test('工程切换碰上在途推送：旧工程指纹表不得覆盖已清空的 sentFps', async () => {
  // 回归（2026-08-13）：一次推送在途时用户 load_project → onProjectChange 清空
  // sentFps，随后在途 fetch 的成功回调把「旧工程的」nextFps 写回 → 新工程首推
  // 退化为带 deleted 的增量，旧工程 id 全进 deleted 被 BL 端误删，违反
  // 「切工程首推必须全量」不变量。修复：projectEpoch 变化则丢弃本次基线。
  fetchQueue = [{ pending: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    addBone('BoneA');
    markDirty();
    await waitFor(() => fetchCalls.length >= 1, 3000, '工程 A 全量推送');
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].body.deleted, undefined, '工程 A 首推全量');

    // 在途期间切到工程 B
    resetOutliner();
    addBone('BoneB');
    (listeners['load_project'] ?? []).forEach((cb) => cb());
    // 旧工程的 fetch 此刻才成功返回（基线已作废）
    pendingResolvers.shift()!(
      new Response(JSON.stringify({ ok: true }), { status: 200 }));
    await sleep(100);
    assert.equal(fetchCalls.length, 1, '在途完成时静默窗口未到，不应立即推送');

    await waitFor(() => fetchCalls.length >= 2, 3000, '工程 B 首推');
    assert.equal(fetchCalls.length, 2, '切工程后应推送一次');
    assert.equal(fetchCalls[1].body.deleted, undefined,
      '切工程首推必须全量——旧工程 nextFps 不得回写覆盖已清空的 sentFps');
    assert.ok(fetchCalls[1].body.bones.some((b: { name: string }) => b.name === 'BoneB'),
      '推送内容为新工程');
  });
});

// Format 全局的窄化视图：blockbench-types 的 ModelFormat 在测试里只用得到 id，
// 这里做一次 as unknown as 换取后续赋值无需逐处 cast。
const formatGlobal = globalThis as unknown as { Format: { id: string } };

test('序列化失败（退避期切到非 Bedrock）退避重试，不静默丢变化', async () => {
  // 回归（2026-08-13）：pushSnapshot 的 `if (!r.ok) return` 无日志无重试。
  // 可达路径：退避重试期间用户切到非 Bedrock 格式 → 定时器直接调 pushSnapshot
  // （不经 detectAndPush 的 Format 门禁）→ 静默 return，切回 Bedrock 也不补发。
  fetchQueue = [{ reject: true }, { status: 200 }];
  fetchCalls = [];
  localStorageMock._m.clear();
  resetListeners();
  resetOutliner();
  await withPlugin(async () => {
    addBone('BoneA');
    markDirty();
    await waitFor(() => fetchCalls.length >= 1, 3000, '首推发出');
    assert.equal(fetchCalls.length, 1);

    formatGlobal.Format = { id: 'java_block' }; // 退避期内切格式
    try {
      await sleep(1300); // 退避到期 → serializeIncremental 失败
      assert.equal(fetchCalls.length, 1, '非 Bedrock 期间不应推送');
    } finally {
      formatGlobal.Format = { id: 'bedrock' };
    }
    // 序列化失败也须排定退避重试（2s）→ 切回 Bedrock 后自动补发
    await sleep(2500);
    assert.equal(fetchCalls.length, 2, '序列化失败不得静默丢变化，须自动补发');
    assert.ok(fetchCalls[1].body.bones.some((b: { name: string }) => b.name === 'BoneA'),
      '补发内容为未确认变化');
  });
});
