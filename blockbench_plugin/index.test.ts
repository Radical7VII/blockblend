import { test } from 'node:test';
import assert from 'node:assert/strict';

const httpFetch = globalThis.fetch;
let caseNo = 0;

// ---- mock 全局 ----
const listeners: Record<string, Array<() => void>> = {};
const localStorageMock = {
  _m: new Map<string, string>(),
  getItem(k: string) { return this._m.get(k) ?? null; },
  setItem(k: string, v: string) { this._m.set(k, String(v)); },
  removeItem(k: string) { this._m.delete(k); },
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
    return undefined;
  },
};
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
let listening: ReturnType<typeof net.createServer>;
(globalThis as any).requireNativeModule = () => ({
  createServer(cb: any) { return listening = net.createServer(cb); },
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

async function withPlugin(fn: (def: any) => Promise<void> | void) {
  const def = await loadPlugin();
  try {
    await fn(def);
  } finally {
    def.onunload();
  }
}

test('finished_edit coalesces model and bitmap edits and preserves pending local edits across /sync', async () => {
  const { applier } = await import('./applier.ts');
  const g = globalThis as any;
  let source = 'data:image/png;base64,old';
  const first = addBone('Original');
  const other = new MockGroup({ name: 'Other' });
  g.Outliner.root.push(other);
  g.Project = { uuid: 'm5-project', name: 'M5', textures: [
    { name: 'paint.png', width: 2, height: 2, canvas: { toDataURL: () => source } },
  ] };
  const apply = applier.apply;
  let syncCount = 0;
  applier.apply = () => {
    renameBone(other, `Renamed by Blender ${++syncCount}`);
    markDirty();
    return { ok: true };
  };
  try {
    await withPlugin(async () => {
      await waitFor(() => listening.listening);
      const url = `http://127.0.0.1:${(listening.address() as { port: number }).port}`;
      const poll = (since: number, timeout = 0) =>
        httpFetch(url + `/events?since=${since}&timeout=${timeout}`).then(r => r.json());
      const postSync = () => httpFetch(url + '/sync', { method: 'POST', body: JSON.stringify({
        protocol: 'blockblend', version: 3, bones: [], cubes: [],
      }) });
      assert.equal((await postSync()).status, 200);
      assert.deepEqual((await poll(0, 350)).events, []);
      renameBone(first, 'Intermediate');
      markDirty();
      source = 'data:image/png;base64,new';
      renameBone(first, 'Final');
      markDirty();
      assert.equal((await postSync()).status, 200);
      const firstBatch = await poll(0, 1500);
      const batch = [...firstBatch.events, ...(await poll(firstBatch.seq)).events];
      assert.deepEqual(batch.map(e => e.type), ['texture_changed', 'model_changed']);
      assert.equal(batch[0].payload.textures[0].source, source);
      assert.equal(batch[0].payload.project_id, 'm5-project');
      assert.deepEqual(batch[1].payload.payload.bones.map(b => b.name), ['Final']);
      assert.deepEqual(batch[1].payload.payload.deleted, []);
      assert.equal(batch[1].payload.revision, batch[0].payload.revision + 1);
      markDirty();
      assert.deepEqual((await poll(batch.at(-1).seq, 400)).events, []);
    });
  } finally {
    applier.apply = apply;
    resetOutliner();
  }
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

test('all inbound controls suppress synchronous listeners and polling echoes', { timeout: 3000 }, async () => {
  const { applier } = await import('./applier.ts');
  const g = globalThis as any;
  const timeline = { time: 0, playing: false, setTime(time: number) { this.time = time; } };
  g.Project = { uuid: 'live-project', name: 'Test', textures: [], variable_placeholders: '' };
  g.Timeline = timeline;
  g.Modes = {
    animate: false,
    options: { animate: { select() {
      g.Modes.animate = true;
      for (const callback of listeners.select_mode) callback();
    } } },
  };
  const originals = {
    apply: applier.apply, selectAnimation: applier.selectAnimation, applyPose: applier.applyPose,
    applySelection: applier.applySelection, applyTimeline: applier.applyTimeline,
  };
  const mutations = (event: string) => {
    g.Project.variable_placeholders += 'v.test=1;';
    for (const callback of listeners[event]) callback();
    return { ok: true };
  };
  applier.apply = () => mutations('finished_edit');
  applier.selectAnimation = () => mutations('select_animation');
  applier.applyPose = () => mutations('finished_edit');
  applier.applySelection = () => mutations('update_selection');
  applier.applyTimeline = (time) => { timeline.setTime(time); return mutations('finished_edit'); };
  try {
    await withPlugin(async () => {
      await waitFor(() => listening.listening);
      const url = `http://127.0.0.1:${(listening.address() as { port: number }).port}`;
      for (const [path, payload] of [
        ['/sync', { protocol: 'blockblend', version: 3, bones: [], cubes: [] }],
        ['/mode', { mode: 'animate', time: 1 }],
        ['/anim-active', { id: 'walk' }],
        ['/timeline', { time: 2 }],
        ['/selection', { bones: ['b'] }],
        ['/pose', { frame: 1, time: 0, clear: true, bones: {} }],
      ] as const) {
        const response = await httpFetch(url + path, { method: 'POST', body: JSON.stringify(payload) });
        assert.equal(response.status, 200, path);
      }
      assert.equal((await (await httpFetch(url + '/state')).json()).mode, 'animate');
      const poll = (since: number, timeout: number) =>
        httpFetch(url + `/events?since=${since}&timeout=${timeout}`).then(r => r.json());
      assert.deepEqual((await poll(0, 80)).events, []);
      timeline.setTime(3.5);
      const result = await poll(0, 500);
      assert.equal(result.seq, 1);
      assert.equal(result.events[0].type, 'timeline_changed');
      assert.equal(result.events[0].payload.time, 3.5);
    });
    for (const event of ['render_frame', 'finished_edit', 'select_mode', 'update_selection', 'timeline_play', 'select_animation']) {
      assert.equal(listeners[event].length, 0, event);
    }
  } finally {
    Object.assign(applier, originals);
    delete g.Modes;
    delete g.Timeline;
  }
});

test('event hub bounds history and nested suppression does not advance the cursor', async () => {
  const { EventHub } = await import('./events_hub.ts');
  const hub = new EventHub();
  assert.throws(() => hub.withSuppressedOutgoing(() => {
    hub.withSuppressedOutgoing(() => hub.emit('selection_changed', {}));
    hub.emit('timeline_changed', {});
    throw new Error('inbound failed');
  }), /inbound failed/);
  assert.equal(hub.seq, 0);
  for (let i = 0; i < 260; i++) hub.emit('timeline_changed', { time: i });
  const batch = await hub.poll(0, 100, new AbortController().signal);
  assert.equal(batch.events.length, 256);
  assert.equal(batch.events[0].seq, 5);
  assert.equal(batch.seq, 260);
});

test('camera input updates the preview grid and suppresses its reflected event', async () => {
  const { applier } = await import('./applier.ts');
  const g = globalThis as any;
  g.Project = { uuid: 'camera-project', name: 'Camera', textures: [] };
  g.Format.centered_grid = false;
  let camera = { position: [0, 4, 10], target: [0, 0, 0], ortho: false };
  const originals = { getCameraSnapshot: applier.getCameraSnapshot, applyCamera: applier.applyCamera };
  applier.getCameraSnapshot = () => camera as ReturnType<typeof applier.getCameraSnapshot>;
  applier.applyCamera = (incoming) => { camera = incoming; return { ok: true }; };
  try {
    await withPlugin(async () => {
      await waitFor(() => listening.listening);
      const url = `http://127.0.0.1:${(listening.address() as { port: number }).port}`;
      const poll = (since: number, timeout: number) =>
        httpFetch(url + `/events?since=${since}&timeout=${timeout}`).then(r => r.json());
      await poll(0, 80); // Sample the initial camera.
      const response = await httpFetch(url + '/camera', { method: 'POST', body: JSON.stringify({
        position: [18, 5, 24], target: [8, 0, 8], ortho: true,
      }) });
      assert.equal(response.status, 200);
      assert.deepEqual(camera.position, [10, 5, 16]);
      assert.deepEqual(camera.target, [0, 0, 0]);
      assert.deepEqual((await poll(0, 350)).events, []);
      camera = { ...camera, position: [11, 5, 16] };
      const batch = await poll(0, 500);
      assert.equal(batch.events[0].type, 'camera_changed');
      assert.deepEqual(batch.events[0].payload.camera.position, [19, 5, 24]);
    });
  } finally {
    Object.assign(applier, originals);
    delete g.Format.centered_grid;
  }
});
