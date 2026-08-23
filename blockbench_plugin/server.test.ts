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
  const received: string[] = [];
  const cb = {
    onSync: () => ({ ok: true, applied: { bones: 0, cubes: 0 } }),
    onHealth: () => true,
    onSnapshot: () => ({ ok: true }),
    onMode: (mode: 'edit' | 'animate') => {
      received.push(mode);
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
    let r = await post(JSON.stringify({ mode: 'animate' }));
    assert.equal(r.status, 200, 'animate 必须放行');
    r = await post(JSON.stringify({ mode: 'edit' }));
    assert.equal(r.status, 200, 'edit 必须放行');
    r = await post(JSON.stringify({ mode: 'sculpt' }));
    assert.equal(r.status, 400, '未知模式必须 400');
    r = await post(JSON.stringify({}));
    assert.equal(r.status, 400, '缺 mode 必须 400');
    assert.deepEqual(received, ['animate', 'edit'], '只有合法模式到达 onMode');
  } finally {
    await server.stop();
  }
});
