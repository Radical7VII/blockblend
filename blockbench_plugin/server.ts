/// <reference types="blockbench-types" />
import type { SyncPayload } from './types.ts';

interface NetServer {
  listen(port: number, host: string, cb?: () => void): void;
  close(cb?: () => void): void;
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
  onSnapshot: (domains?: string) => SnapshotResult;
}

/** 模型域保护：payload 声明不含 'model'（Blender 模型权威模式下只推动画域）时，
 *  用 BB 自身当前工程快照的几何填充，保证几何 diff 恒空、BB 模型永不被
 *  Blender 的空/旧几何覆盖。首次推送（applier 无 lastPayload）也安全：
 *  sceneChanged 全量 added 的是 BB 自己的节点，applier 按 uuid 复用。 */
export function protectModelDomain(
  payload: SyncPayload,
  onSnapshot: () => SnapshotResult,
): SyncPayload {
  if (payload.domains && !payload.domains.includes('model')) {
    const snap = onSnapshot();
    if (snap.ok && snap.payload) {
      return { ...payload, bones: snap.payload.bones, cubes: snap.payload.cubes };
    }
  }
  return payload;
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
    // query 仅用于 GET /snapshot?domains=model（模型域裁剪）
    const q = path.indexOf('?');
    const pathOnly = q === -1 ? path : path.slice(0, q);
    const query = q === -1 ? undefined : path.slice(q + 1);
    if (method === 'GET' && pathOnly === '/health') {
      resp = respond(OK, { ok: this.cb.onHealth() });
    } else if (method === 'GET' && pathOnly === '/snapshot') {
      try {
        const r = this.cb.onSnapshot(query);
        resp = r.ok ? respond(OK, r.payload) : respond(ERR, r);
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        resp = respond(ERR, { ok: false, error: msg });
      }
    } else if (method === 'POST' && pathOnly === '/sync') {
      try {
        const p = JSON.parse(body) as SyncPayload;
        if (p.protocol !== 'blockblend' || p.version !== 2) {
          resp = respond(BAD, { ok: false, error: 'protocol mismatch' });
        } else {
          const effective = protectModelDomain(p, () => this.cb.onSnapshot());
          const r = this.cb.onSync(effective);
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
