// 验证 BlockBlendServer 的启动错误语义（2026-08-13）。
// 回归背景：NetServer 接口没有 'error' 监听 → Node 的 net.Server 在 EADDRINUSE
// 时走异步 'error' 事件，无监听器 → EventEmitter 抛未处理异常，start() 返回的
// Promise 永不 settle → index.ts 的「启动失败（端口可能被占用）」提示永不执行。
// 触发场景：用户开两个 Blockbench 实例，第二个实例的插件静默失效、完全无提示。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { BlockBlendServer } from './server.ts';

// server.ts 的 NetModule/ServerCallbacks 是内部接口（未导出），这里用
// as unknown as 把 Node 原生 net 与最小回调桩接到构造函数上。
type Ctor = ConstructorParameters<typeof BlockBlendServer>;
const netModule = net as unknown as Ctor[0];
const callbacks = {
  onSync: () => ({ ok: true, applied: { bones: 0, cubes: 0 } }),
  onHealth: () => true,
  onSnapshot: () => ({ ok: true }),
  onMode: (mode: 'edit' | 'animate') => ({ ok: true, applied: { mode } }),
} as unknown as Ctor[1];

/** 占一个随机空闲端口，返回端口号与释放函数。 */
async function occupyPort(): Promise<{ port: number; release: () => Promise<void> }> {
  const blocker = net.createServer(() => { });
  const port = await new Promise<number>((resolve) => {
    blocker.listen(0, '127.0.0.1', () => {
      const addr = blocker.address();
      resolve(typeof addr === 'object' && addr !== null ? addr.port : 0);
    });
  });
  return {
    port,
    release: () => new Promise<void>((resolve) => blocker.close(() => resolve())),
  };
}

/** 给 start() 加 settle 期限：修复前无 'error' 监听时 Promise 永不 settle，
 *  没有这道闸门测试只会挂死，而不是给出可读的失败。
 *  这里的真实定时器是失败闸门不是等待：成功路径由真实 socket 的 EADDRINUSE
 *  事件立即 settle（毫秒级），2000ms 永远不会被等到，故不引入耗时与抖动。 */
function withDeadline(p: Promise<void>, ms: number): Promise<void> {
  const deadline = new Promise<never>((_, reject) => {
    setTimeout(() => reject(new Error('start() 未在期限内 settle')), ms).unref();
  });
  return Promise.race([p, deadline]);
}

test('POST /pose 路由到 onPose，校验结构（2026-08-23）', async () => {
  const received: Array<{ time: number; bones: number }> = [];
  const cb = {
    onSync: () => ({ ok: true, applied: { bones: 0, cubes: 0 } }),
    onHealth: () => true,
    onSnapshot: () => ({ ok: true }),
    onPose: (pose: { time: number; bones: Record<string, unknown> }) => {
      received.push({ time: pose.time, bones: Object.keys(pose.bones).length });
      return { ok: true };
    },
  } as unknown as Ctor[1];
  const server = new BlockBlendServer(netModule, cb);
  await server.start(0);
  const internals = server as unknown as { server: net.Server };
  const addr = internals.server.address() as net.AddressInfo;
  const base = `http://127.0.0.1:${addr.port}`;
  const post = (body: string) => fetch(`${base}/pose`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  });
  try {
    let r = await post(JSON.stringify({
      frame: 30, time: 1.25,
      bones: { b1: { rotation: [0, 1, 0], position: [0, 0, 0], scale: [1, 1, 1] } },
    }));
    assert.equal(r.status, 200, '合法 pose 必须放行');
    r = await post(JSON.stringify({ frame: 1, time: 0, bones: {} }));
    assert.equal(r.status, 200, '空 bones 也放行（无变化即空）');
    r = await post(JSON.stringify({ frame: 1, bones: {} }));
    assert.equal(r.status, 400, '缺 time 必须 400');
    r = await post(JSON.stringify({ time: 0 }));
    assert.equal(r.status, 400, '缺 bones 必须 400');
    r = await post('not json');
    assert.equal(r.status, 500, '非法 JSON 必须 500');
    assert.deepEqual(received, [{ time: 1.25, bones: 1 }, { time: 0, bones: 0 }],
      '只有合法 pose 到达 onPose');
  } finally {
    await server.stop();
  }
});

test('端口被占用：start() 必须 reject（EADDRINUSE 是异步 error 事件）', async () => {
  const { port, release } = await occupyPort();
  const server = new BlockBlendServer(netModule, callbacks);
  try {
    await assert.rejects(
      // 修复前：无 'error' 监听 → Promise 永不 settle（本断言超时失败），
      // 且 EventEmitter 抛未处理异常。
      withDeadline(server.start(port), 2000),
      (e: unknown) => e instanceof Error && 'code' in e && e.code === 'EADDRINUSE',
      'start() 必须 reject，否则 index.ts 的端口占用提示永不触发',
    );
  } finally {
    await server.stop();
    await release();
  }
});

test('正常端口：start() resolve；启动后的运行期 error 不得崩溃', async () => {
  const server = new BlockBlendServer(netModule, callbacks);
  await server.start(0);
  // Promise 已 settle：运行期 'error' 走同一监听器，reject 无副作用，
  // 但监听器必须存在，否则 EventEmitter 直接抛异常打崩宿主。
  // private 字段：模拟运行期 error 必须触达底层 net.Server，测试内唯一的越界读。
  const internals = server as unknown as { server: net.Server };
  assert.doesNotThrow(() => internals.server.emit('error', new Error('运行期错误')));
  await server.stop();
});

test('POST /mode 路由到 onMode，校验 mode 取值（2026-08-22）', async () => {
  const received: unknown[][] = [];
  const snapshot = {
    active_animation_id: 'walk', playing_animation_ids: ['walk', 'overlay'],
    timeline_time: .125, molang_variables: 'query.hat_scale = 0',
  };
  const cb = {
    onSync: () => ({ ok: true, applied: { bones: 0, cubes: 0 } }),
    onHealth: () => true,
    onSnapshot: () => ({ ok: true, payload: snapshot }),
    onMode: (...args: unknown[]) => {
      received.push(args);
      return { ok: true };
    },
  } as unknown as Ctor[1];
  const server = new BlockBlendServer(netModule, cb);
  await server.start(0);
  const internals = server as unknown as { server: net.Server };
  const addr = internals.server.address() as net.AddressInfo;
  const base = `http://127.0.0.1:${addr.port}`;
  const post = (body: string) => fetch(`${base}/mode`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  });
  try {
    let r = await post(JSON.stringify({ mode: 'animate', target_project_id: 'project', active_anim_id: 'walk', time: 0 }));
    assert.equal(r.status, 200, 'animate 必须放行');
    r = await post(JSON.stringify({ mode: 'edit' }));
    assert.equal(r.status, 200, 'edit 必须放行');
    r = await post(JSON.stringify({ mode: 'sculpt' }));
    assert.equal(r.status, 400, '未知模式必须 400');
    r = await post(JSON.stringify({}));
    assert.equal(r.status, 400, '缺 mode 必须 400');
    assert.deepEqual(received, [['animate', 'project', 'walk', 0], ['edit', undefined]]);
    r = await fetch(`${base}/snapshot`);
    assert.equal(r.status, 200);
    assert.deepEqual(await r.json(), snapshot);
  } finally {
    await server.stop();
  }
});

test('P0 路由：/health 返回完整绑定信息，/sync /mode /anim-active 支持 409 冲突与非 ASCII 请求体', async () => {
  let seenModeTarget: string | undefined;
  let seenAnimTarget: string | undefined;
  const cb = {
    onHealth: () => ({
      ok: true, protocol: 'blockblend',
      project_id: 'proj-1', project_name: '测试工程',
      format: 'bedrock', centered_grid: true,
      session_id: 'sess-1', revision: 7,
    }),
    onSnapshot: () => ({ ok: true }),
    onSync: (p: { target_project_id?: string }) => {
      if (p.target_project_id && p.target_project_id !== 'proj-1') {
        return {
          ok: false, status: 409, code: 'project_mismatch',
          error: 'mismatch', project_id: 'proj-1', session_id: 'sess-1', revision: 7,
        };
      }
      return {
        ok: true, applied: { bones: 0, cubes: 0, meshes: 0, animations: 0 },
        project_id: 'proj-1', session_id: 'sess-1', revision: 8,
      };
    },
    onMode: (_mode: 'edit' | 'animate', targetProjectId?: string) => {
      seenModeTarget = targetProjectId;
      if (targetProjectId && targetProjectId !== 'proj-1') {
        return { ok: false, status: 409, code: 'project_mismatch', error: 'mismatch' };
      }
      return { ok: true };
    },
    onAnimActive: (_id: string, targetProjectId?: string) => {
      seenAnimTarget = targetProjectId;
      if (targetProjectId && targetProjectId !== 'proj-1') {
        return { ok: false, status: 409, code: 'project_mismatch', error: 'mismatch' };
      }
      return { ok: true };
    },
  } as unknown as Ctor[1];
  const server = new BlockBlendServer(netModule, cb);
  await server.start(0);
  const addr = (server as unknown as { server: net.Server }).server.address() as net.AddressInfo;
  const base = `http://127.0.0.1:${addr.port}`;
  try {
    const h = await fetch(`${base}/health`);
    assert.equal(h.status, 200);
    const hj = await h.json();
    assert.equal(hj.project_id, 'proj-1');
    assert.equal(hj.revision, 7);

    // /sync 409 conflict
    const syncBody = {
      protocol: 'blockblend', version: 3, source: 'blender',
      scene_id: '中文场景', scale: 16, bones: [], cubes: [], animations: [],
      target_project_id: 'other-proj',
    };
    const rConflict = await fetch(`${base}/sync`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(syncBody),
    });
    assert.equal(rConflict.status, 409);
    const cj = await rConflict.json();
    assert.equal(cj.code, 'project_mismatch');
    assert.equal('status' in cj, false, '内部 status 字段不泄漏到 JSON 体');

    // /mode & /anim-active 409 conflict + target_project_id 透传
    const rm = await fetch(`${base}/mode`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'animate', target_project_id: 'other-proj' }),
    });
    assert.equal(rm.status, 409);
    assert.equal(seenModeTarget, 'other-proj');

    const ra = await fetch(`${base}/anim-active`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: 'a1', target_project_id: 'other-proj' }),
    });
    assert.equal(ra.status, 409);
    assert.equal(seenAnimTarget, 'other-proj');

    // 原始 socket 测试：非 ASCII 请求头 + 分包 UTF-8 body 不发生字节偏移错位
    const rawResp = await new Promise<string>((resolve, reject) => {
      const payloadStr = JSON.stringify({ ...syncBody, target_project_id: 'proj-1' });
      const payloadBuf = Buffer.from(payloadStr, 'utf-8');
      const headerBuf = Buffer.from(
        `POST /sync HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Label: 测试头\r\nContent-Length: ${payloadBuf.length}\r\n\r\n`,
        'utf-8',
      );
      const sock = net.createConnection(addr.port, '127.0.0.1', () => {
        sock.write(headerBuf.subarray(0, 25));
        setTimeout(() => {
          sock.write(Buffer.concat([headerBuf.subarray(25), payloadBuf.subarray(0, 10)]));
          setTimeout(() => sock.write(payloadBuf.subarray(10)), 5);
        }, 5);
      });
      const chunks: Buffer[] = [];
      sock.on('data', (c) => chunks.push(c));
      sock.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
      sock.on('error', reject);
    });
    assert.match(rawResp, /^HTTP\/1\.1 200 OK/);
    assert.match(rawResp, /"revision":8/);
  } finally {
    await server.stop();
  }
});

test('M4 state, controls and cancellable long polls share the sync port', { timeout: 3000 }, async () => {
  const { EventHub } = await import('./events_hub.ts');
  const hub = new EventHub();
  const polls: AbortSignal[] = [];
  const state = {
    project_id: 'p', project_name: 'Model', session_id: 's', revision: 4, mode: 'animate',
    active_animation_id: 'walk', playing_animation_ids: ['walk', 'overlay'],
    timeline_time: 0.75, molang_variables: 'v.foo = 1', selection: { bones: ['bone'], cubes: [], meshes: [] },
  };
  const seen: unknown[] = [];
  const server = new BlockBlendServer(netModule, {
    ...callbacks,
    onState: () => ({ ...state, event_seq: hub.seq }),
    onEvents: (since, ms, signal) => {
      polls.push(signal);
      if (ms > 1000) assert.equal(ms, 20000);
      return hub.poll(since, ms, signal);
    },
    onTimeline: (req) => { seen.push(req); return { ok: true }; },
    onSelection: (req) => { seen.push(req); return { ok: true }; },
  } as Ctor[1]);
  await server.start(0);
  const addr = (server as unknown as { server: net.Server }).server.address() as net.AddressInfo;
  const url = `http://127.0.0.1:${addr.port}`;
  const post = (path: string, payload: unknown) => fetch(url + path, {
    method: 'POST', body: JSON.stringify(payload),
  });
  const waitFor = async (ready: () => boolean) => {
    for (let i = 0; i < 100 && !ready(); i++) await new Promise(resolve => setTimeout(resolve, 5));
    assert.ok(ready());
  };
  try {
    assert.deepEqual(await (await fetch(url + '/state')).json(), { ...state, event_seq: 0 });
    hub.emit('mode_changed', { mode: 'animate' });
    const first = await (await fetch(url + '/events?since=0&timeout=99999')).json();
    assert.equal(first.seq, 1);
    assert.deepEqual(first.events[0].payload, { mode: 'animate' });

    let resolved = false;
    const waiting = fetch(url + '/events?since=1&timeout=99999')
      .then(async r => { resolved = true; return r.json(); });
    await waitFor(() => polls.length === 2);
    const timeline = { time: 0.25, playing: false, target_project_id: 'p' };
    const selection = { bones: ['b'], cubes: ['c'], meshes: ['m'] };
    assert.equal((await post('/timeline', timeline)).status, 200);
    assert.equal((await post('/selection', selection)).status, 200);
    assert.equal((await post('/timeline', { time: 'oops' })).status, 400);
    assert.equal((await post('/selection', { bones: [7] })).status, 400);
    assert.equal((await post('/sync', { protocol: 'blockblend', version: 3 })).status, 200);
    assert.deepEqual(seen, [timeline, selection]);
    assert.equal(resolved, false);
    hub.emit('timeline_changed', { time: 1 });
    assert.equal((await waiting).events[0].seq, 2);
    assert.deepEqual(await (await fetch(url + '/events?since=2&timeout=5')).json(), { seq: 2, events: [] });

    const controller = new AbortController();
    const disconnect = assert.rejects(fetch(url + '/events?since=2&timeout=20000', {
      signal: controller.signal,
    }));
    await waitFor(() => polls.length === 4);
    controller.abort();
    await disconnect;
    await waitFor(() => polls[3].aborted);

    const closing = assert.rejects(fetch(url + '/events?since=2&timeout=20000'));
    await waitFor(() => polls.length === 5);
    await server.stop();
    await closing;
    assert.ok(polls[4].aborted);
  } finally {
    await server.stop();
  }
});

test('POST /camera validates vectors and routes a project-scoped camera', async () => {
  const received: unknown[] = [];
  const server = new BlockBlendServer(netModule, {
    ...callbacks,
    onCamera(camera) { received.push(camera); return { ok: true }; },
  });
  await server.start(0);
  const address = (server as unknown as { server: net.Server }).server.address() as net.AddressInfo;
  const post = (body: object) => fetch(`http://127.0.0.1:${address.port}/camera`, {
    method: 'POST', body: JSON.stringify(body),
  });
  const camera = { position: [1, 2, 3], target: [0, 0, 0], ortho: false,
    fov: 45, zoom: 1, target_project_id: 'project' };
  try {
    assert.equal((await post(camera)).status, 200);
    assert.equal((await post({ ...camera, position: [0, 0] })).status, 400);
    assert.equal((await post({ ...camera, fov: 180 })).status, 400);
    assert.deepEqual(received, [camera]);
  } finally {
    await server.stop();
  }
});
