/// <reference types="blockbench-types" />
import type { ControlResult, HealthResponse, ModePayload, PosePayload, SyncPayload, SyncResult, StateResponse, LiveEvent, TimelinePayload, SelectionPayload, CameraPayload } from './types.ts';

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
  on(event: 'end', cb: () => void): void;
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
  onState?: () => StateResponse;
  onEvents?: (since: number, timeoutMs: number, signal: AbortSignal) => Promise<{ seq: number; events: LiveEvent[]; session_id?: string; history_lost?: boolean }>;
  onCamera?: (req: CameraPayload) => ControlResult;
  onTimeline?: (req: TimelinePayload) => ControlResult;
  onSelection?: (req: SelectionPayload) => ControlResult;
  onSync: (payload: SyncPayload) => SyncResult;
  onHealth: () => boolean | HealthResponse;
  onSnapshot: () => SnapshotResult;
  /** BL→BB 模式切换（2026-08-22）：'edit' | 'animate'；可选 target_project_id 校验。 */
  onMode?: (mode: 'edit' | 'animate', targetProjectId?: string, activeAnimId?: string, time?: number) => ControlResult;
  /** BL Pose 预览（2026-08-23）：动画模式操作同步，纯预览不落 keyframe。 */
  onPose?: (pose: PosePayload) => ControlResult;
  /** BL 激活动画(id) → BB 设当前动画（2026-09-06，Animation.select()）；可选 target_project_id 校验。 */
  onAnimActive?: (id: string, targetProjectId?: string) => ControlResult;
}


const OK = 'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n';
const BAD = 'HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n';
const CONFLICT = 'HTTP/1.1 409 Conflict\r\nContent-Type: application/json\r\n';
const ERR = 'HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n';
const NF = 'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n';
const HEADER_SEP = Buffer.from('\r\n\r\n');
const MAX_BODY_BYTES = 64 * 1024 * 1024;

function respond(status: string, json: unknown): string {
  const body = JSON.stringify(json);
  return `${status}Content-Length: ${Buffer.byteLength(body)}\r\nConnection: close\r\n\r\n${body}`;
}

function statusFor(r: { ok: boolean; status?: number }): string {
  if (r.ok) return OK;
  if (r.status === 409) return CONFLICT;
  if (r.status === 400) return BAD;
  return ERR;
}

function stripInternalStatus<T extends { status?: number }>(r: T): Omit<T, 'status'> {
  if (!('status' in r) || r.status === undefined) return r;
  const { status: _ignored, ...rest } = r;
  return rest;
}

export class BlockBlendServer {
  private server: NetServer | null = null;
  private net: NetModule;
  private cb: ServerCallbacks;
  private polls = new Set<AbortController>();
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
      for (const poll of this.polls) poll.abort();
      for (const s of this.sockets) s.destroy();
      const server = this.server;
      this.server = null;
      server.close(() => resolve());
    } else {
      resolve();
    }
    return promise;
  }

  private handle(socket: NetSocket) {
    let headerDone = false;
    let handled = false;
    let bufs: Buffer[] = [];
    let bodyBufs: Buffer[] = [];
    let total = 0;
    let expected: number | null = null;
    let method = '';
    let path = '';
    const failBad = (error: string) => {
      if (handled) return;
      handled = true;
      bufs = [];
      bodyBufs = [];
      socket.end(respond(BAD, { ok: false, error }), () => socket.destroy());
    };
    const finish = () => {
      if (handled) return;
      handled = true;
      const bodyRaw = bodyBufs.length === 1 ? bodyBufs[0] : Buffer.concat(bodyBufs);
      const exact = expected !== null && expected >= 0
        ? bodyRaw.subarray(0, expected)
        : bodyRaw;
      const body = exact.toString('utf-8');
      this.route(socket, method, path, body);
      headerDone = false;
      bufs = [];
      bodyBufs = [];
      total = 0;
      expected = null;
    };
    socket.on('data', (data) => {
      if (handled) return;
      if (!headerDone) {
        bufs.push(data);
        const all = bufs.length === 1 ? bufs[0] : Buffer.concat(bufs);
        // 在二进制 Buffer 上查 \r\n\r\n：避免请求头含非 ASCII 字节时 UTF-16
        // 索引与字节偏移错位（旧代码 slice/subarray 混用字符/字节索引）。
        const sep = all.indexOf(HEADER_SEP);
        if (sep === -1) {
          if (all.length > 64 * 1024) failBad('header too large');
          return;
        }
        const headerStr = all.subarray(0, sep).toString('utf-8');
        headerDone = true;
        bufs = [];
        const lines = headerStr.split('\r\n');
        const first = lines[0]?.split(' ') ?? [];
        method = first[0] ?? '';
        path = first[1] ?? '';
        const cl = lines.find((l) => l.toLowerCase().startsWith('content-length:'));
        if (cl) {
          const parsed = Number.parseInt(cl.split(':').slice(1).join(':').trim(), 10);
          if (!Number.isFinite(parsed) || parsed < 0 || parsed > MAX_BODY_BYTES) {
            failBad('invalid content-length');
            return;
          }
          expected = parsed;
        } else {
          expected = 0;
        }
        const tail = all.subarray(sep + HEADER_SEP.length);
        if (tail.length > 0) {
          bodyBufs.push(tail);
          total = tail.length;
        }
      } else {
        bodyBufs.push(data);
        total += data.length;
        if (total > MAX_BODY_BYTES) {
          failBad('payload too large');
          return;
        }
      }
      if (expected !== null && total >= expected) finish();
    });
    socket.on('end', () => {
      if (!handled && headerDone && expected === 0) finish();
    });
    socket.on('error', () => {});
  }

  private async poll(socket: NetSocket, since: number, timeout: number, callback: NonNullable<ServerCallbacks['onEvents']>) {
    const controller = new AbortController();
    this.polls.add(controller);
    const close = () => controller.abort();
    socket.on('close', close);
    socket.on('end', close);
    try {
      const result = await callback(since, timeout, controller.signal);
      if (!controller.signal.aborted) socket.end(respond(OK, result), () => socket.destroy());
    } catch (e) {
      if (!controller.signal.aborted) socket.end(respond(ERR, { ok: false, error: String(e) }), () => socket.destroy());
    } finally {
      this.polls.delete(controller);
    }
  }

  private control(path: string, body: string): string {
    let req;
    try { req = JSON.parse(body); }
    catch { return respond(BAD, { ok: false, error: 'invalid JSON' }); }
    if (!req || typeof req !== 'object' || Array.isArray(req)
        || (req.target_project_id !== undefined && typeof req.target_project_id !== 'string')) {
      return respond(BAD, { ok: false, error: 'invalid control payload' });
    }
    try {
      let result: ControlResult | undefined;
      if (path === '/timeline') {
        if (!Number.isFinite(req.time) || (req.playing !== undefined && typeof req.playing !== 'boolean')) {
          return respond(BAD, { ok: false, error: 'invalid timeline payload' });
        }
        result = this.cb.onTimeline?.(req);
      } else if (path === '/camera') {
        const vector = (v: unknown) => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
        if (!vector(req.position) || !vector(req.target) || typeof req.ortho !== 'boolean'
            || (req.zoom !== undefined && (!Number.isFinite(req.zoom) || req.zoom <= 0))
            || (req.fov !== undefined && (!Number.isFinite(req.fov) || req.fov <= 0 || req.fov >= 180))) {
          return respond(BAD, { ok: false, error: 'invalid camera payload' });
        }
        result = this.cb.onCamera?.(req);
      } else {
        for (const ids of [req.bones, req.cubes, req.meshes]) {
          if (ids !== undefined && (!Array.isArray(ids) || ids.some(id => typeof id !== 'string'))) {
            return respond(BAD, { ok: false, error: 'invalid selection payload' });
          }
        }
        result = this.cb.onSelection?.(req);
      }
      return result ? respond(statusFor(result), stripInternalStatus(result))
        : respond(NF, { ok: false, error: 'control not configured' });
    } catch (e) {
      return respond(ERR, { ok: false, error: String(e) });
    }
  }

  private route(socket: NetSocket, method: string, path: string, body: string) {
    let resp: string;
    const q = path.indexOf('?');
    const pathOnly = q === -1 ? path : path.slice(0, q);
    if (method === 'GET' && pathOnly === '/events' && this.cb.onEvents) {
      const params = new URLSearchParams(q < 0 ? '' : path.slice(q + 1));
      const since = Number(params.get('since') ?? 0);
      const timeout = Number(params.get('timeout') ?? 20000);
      if (Number.isSafeInteger(since) && since >= 0 && Number.isFinite(timeout) && timeout >= 0) {
        void this.poll(socket, since, Math.min(timeout, 20000), this.cb.onEvents);
        return;
      }
      resp = respond(BAD, { ok: false, error: 'invalid event cursor or timeout' });
    } else if (method === 'GET' && pathOnly === '/state' && this.cb.onState) {
      try { resp = respond(OK, this.cb.onState()); }
      catch (e) { resp = respond(ERR, { ok: false, error: String(e) }); }
    } else if (method === 'POST' && (pathOnly === '/timeline' || pathOnly === '/selection' || pathOnly === '/camera')) {
      resp = this.control(pathOnly, body);
    } else if (method === 'GET' && pathOnly === '/health') {
      const h = this.cb.onHealth();
      resp = respond(OK, typeof h === 'boolean' ? { ok: h } : h);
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
          resp = respond(statusFor(r), stripInternalStatus(r));
        }
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/mode') {
      // BL→BB 模式切换（2026-08-22）：BL Pose Mode → animate，Object/其它 → edit。
      // 控制消息，不走 SyncPayload（协议不变，旧端不调用、旧插件返回 404）。
      try {
        const req = JSON.parse(body) as Partial<Record<keyof ModePayload, unknown>>;
        const mode = req?.mode;
        const targetProjectId = typeof req?.target_project_id === 'string' && req.target_project_id
          ? req.target_project_id : undefined;
        if (mode === 'edit' || mode === 'animate') {
          if (!this.cb.onMode) {
            resp = respond(ERR, { ok: false, error: 'onMode not configured' });
          } else {
            const activeAnimId = typeof req.active_anim_id === 'string' ? req.active_anim_id : undefined;
            const time = typeof req.time === 'number' && Number.isFinite(req.time) ? req.time : undefined;
            const r = activeAnimId === undefined && time === undefined
              ? this.cb.onMode(mode, targetProjectId)
              : this.cb.onMode(mode, targetProjectId, activeAnimId, time);
            resp = respond(statusFor(r), stripInternalStatus(r));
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
        const req = JSON.parse(body) as { id?: unknown; target_project_id?: unknown };
        const id = typeof req?.id === 'string' ? req.id : undefined;
        const targetProjectId = typeof req?.target_project_id === 'string' && req.target_project_id
          ? req.target_project_id : undefined;
        if (!id) {
          resp = respond(BAD, { ok: false, error: 'invalid id' });
        } else if (!this.cb.onAnimActive) {
          resp = respond(ERR, { ok: false, error: 'onAnimActive not configured' });
        } else {
          const r = this.cb.onAnimActive(id, targetProjectId);
          resp = respond(statusFor(r), stripInternalStatus(r));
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
            || !Number.isFinite(pose.time) || !pose.bones
            || typeof pose.bones !== 'object' || Array.isArray(pose.bones)
            || (pose.clear !== undefined && typeof pose.clear !== 'boolean')
            || (pose.target_project_id !== undefined && typeof pose.target_project_id !== 'string')
            || (!pose.clear && Object.values(pose.bones).some((bone) =>
              !bone || [bone.rotation, bone.position, bone.scale].some((vec) =>
                !Array.isArray(vec) || vec.length !== 3 || !vec.every(Number.isFinite))))) {
          resp = respond(BAD, { ok: false, error: 'invalid pose payload' });
        } else if (!this.cb.onPose) {
          resp = respond(ERR, { ok: false, error: 'onPose not configured' });
        } else {
          const r = this.cb.onPose(pose);
          resp = respond(statusFor(r), stripInternalStatus(r));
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
