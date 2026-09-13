/// <reference types="blockbench-types" />
import type { PosePayload, SyncPayload } from './types.ts';

interface NetServer {
  listen(port: number, host: string, cb?: () => void): void;
  close(cb?: () => void): void;
  // EADDRINUSE 等启动错误是异步 'error' 事件：无监听器时 EventEmitter 直接抛
  // 未处理异常，start() 的 Promise 永不 settle → index.ts 的「端口被占用」提示
  // 永不触发（用户开两个 Blockbench 实例时插件静默失效）。
  on(event: 'error', cb: (err: Error) => void): void;
}
interface NetSocket {
  on(event: 'data', cb: (data: Buffer) => void): void;
  on(event: 'error', cb: (err: Error) => void): void;
  on(event: 'close', cb: () => void): void;
  end(data: string, cb?: () => void): void;
  destroy(): void;
}
interface NetModule {
  createServer(cb: (socket: NetSocket) => void): NetServer;
}

export interface SnapshotResult {
  ok: boolean;
  payload?: SyncPayload;
  error?: string;
}

export interface ServerCallbacks {
  onSync: (payload: SyncPayload) => { ok: boolean; error?: string; applied?: { bones: number; cubes: number }; warnings?: string[] };
  onHealth: () => boolean;
  onSnapshot: () => SnapshotResult;
  /** BL→BB 模式切换（2026-08-22）：'edit' | 'animate'。 */
  onMode?: (mode: 'edit' | 'animate') => { ok: boolean; error?: string };
  /** BL Pose 预览（2026-08-23）：动画模式操作同步，纯预览不落 keyframe。 */
  onPose?: (pose: PosePayload) => { ok: boolean; error?: string };
  /** BL 激活动画(id) → BB 设当前动画（2026-09-06，Animation.select()）。 */
  onAnimActive?: (id: string) => { ok: boolean; error?: string };
}


const OK = 'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n';
const BAD = 'HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n';
const ERR = 'HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n';
const NF = 'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n';

function respond(status: string, json: unknown): string {
  const body = JSON.stringify(json);
  return `${status}Content-Length: ${Buffer.byteLength(body)}\r\nConnection: close\r\n\r\n${body}`;
}

export class BlockBlendServer {
  private server: NetServer | null = null;
  private net: NetModule;
  private cb: ServerCallbacks;
  private sockets = new Set<NetSocket>();
  constructor(net: NetModule, cb: ServerCallbacks) { this.net = net; this.cb = cb; }

  start(port: number, host = '127.0.0.1'): Promise<void> {
    const { promise, resolve, reject } = Promise.withResolvers<void>();
    try {
      this.server = this.net.createServer((socket) => {
        this.sockets.add(socket);
        socket.on('close', () => this.sockets.delete(socket));
        this.handle(socket);
      });
      // 必须在 listen 之前挂：EADDRINUSE 在 listen 后异步派发。
      // 启动成功后的运行期 'error' 同样走这里——Promise 已 settle，reject 无副作用，
      // 但监听器的存在避免 EventEmitter 抛未捕获异常崩溃宿主。
      this.server.on('error', (e) => reject(e));
      this.server.listen(port, host, () => resolve());
    } catch (e) { reject(e); }
    return promise;
  }

  stop(): Promise<void> {
    const { promise, resolve } = Promise.withResolvers<void>();
    if (this.server) {
      // 主动关闭在途连接，否则 server.close() 会等待空闲
      for (const s of [...this.sockets]) s.destroy();
      this.server.close(() => resolve());
    } else {
      resolve();
    }
    return promise;
  }

  private handle(socket: NetSocket) {
    let headerDone = false;
    let bufs: Buffer[] = [];
    let total = 0, expected: number | null = null;
    let method = '', path = '';
    const finish = () => {
      const all = Buffer.concat(bufs);
      const headStr = all.toString('utf-8');
      const si = headStr.indexOf('\r\n\r\n');
      const body = si === -1 ? '' : headStr.slice(si + 4);
      this.route(socket, method, path, body);
      headerDone = false; bufs = []; total = 0; expected = null;
    };
    socket.on('data', (data) => {
      bufs.push(data);
      if (!headerDone) {
        const head = Buffer.concat(bufs).toString('utf-8');
        const si = head.indexOf('\r\n\r\n');
        if (si === -1) return;
        const headerStr = head.slice(0, si);
        headerDone = true;
        const lines = headerStr.split('\r\n');
        const first = lines[0].split(' ');
        method = first[0]; path = first[1];
        const cl = lines.find(l => l.toLowerCase().startsWith('content-length:'));
        expected = cl ? parseInt(cl.split(':')[1].trim(), 10) : 0;
        const bodyStart = Buffer.concat(bufs).subarray(si + 4);
        total = bodyStart.length;
      } else {
        total += data.length;
      }
      if (expected !== null && total >= expected && expected > 0) finish();
      else if (expected === 0) finish();
    });
    socket.on('error', () => {});
  }

  private route(socket: NetSocket, method: string, path: string, body: string) {
    let resp: string;
    const q = path.indexOf('?');
    const pathOnly = q === -1 ? path : path.slice(0, q);
    if (method === 'GET' && pathOnly === '/health') {
      resp = respond(OK, { ok: this.cb.onHealth() });
    } else if (method === 'GET' && pathOnly === '/snapshot') {
      try {
        const r = this.cb.onSnapshot();
        resp = r.ok ? respond(OK, r.payload) : respond(ERR, r);
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/sync') {
      try {
        const p = JSON.parse(body) as SyncPayload;
        if (p.protocol !== 'blockblend' || (p.version !== 3 && p.version !== 4)) {
          resp = respond(BAD, { ok: false, error: 'protocol mismatch' });
        } else {
          const r = this.cb.onSync(p);
          resp = respond(r.ok ? OK : ERR, r);
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/mode') {
      // BL→BB 模式切换（2026-08-22）：BL Pose Mode → animate，Object/其它 → edit。
      // 控制消息，不走 SyncPayload（协议不变，旧端不调用、旧插件返回 404）。
      try {
        const req = JSON.parse(body) as { mode?: unknown };
        const mode = req?.mode;
        if (mode === 'edit' || mode === 'animate') {
          if (!this.cb.onMode) {
            resp = respond(ERR, { ok: false, error: 'onMode not configured' });
          } else {
            const r = this.cb.onMode(mode);
            resp = respond(r.ok ? OK : ERR, r);
          }
        } else {
          resp = respond(BAD, { ok: false, error: 'invalid mode' });
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/anim-active') {
      // BL→BB 设当前动画（2026-09-06）：控制消息（同 /mode 语义）。BL 激活某
      // 动画 → 找 id → Animation.select() 设成 BB 当前播放/编辑的动画。
      try {
        const req = JSON.parse(body) as { id?: unknown };
        const id = typeof req?.id === 'string' ? req.id : undefined;
        if (!id) {
          resp = respond(BAD, { ok: false, error: 'invalid id' });
        } else if (!this.cb.onAnimActive) {
          resp = respond(ERR, { ok: false, error: 'onAnimActive not configured' });
        } else {
          const r = this.cb.onAnimActive(id);
          resp = respond(r.ok ? OK : ERR, r);
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/pose') {
      // BL Pose 预览（2026-08-23）：动画模式操作同步。控制消息（同 /mode，
      // 非 SyncPayload、协议版本不变）：BL Pose Mode 移动/旋转骨骼（不插帧）
      // → BB 动画模式纯预览当前帧姿势（不落 keyframe）。旧插件 404。
      try {
        const pose = JSON.parse(body) as PosePayload;
        if (!pose || typeof pose !== 'object'
            || typeof pose.time !== 'number' || !pose.bones
            || typeof pose.bones !== 'object') {
          resp = respond(BAD, { ok: false, error: 'invalid pose payload' });
        } else if (!this.cb.onPose) {
          resp = respond(ERR, { ok: false, error: 'onPose not configured' });
        } else {
          const r = this.cb.onPose(pose);
          resp = respond(r.ok ? OK : ERR, r);
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else {
      resp = respond(NF, { ok: false, error: 'not found' });
    }
    socket.end(resp, () => socket.destroy());
  }
}
