// 联调验证：在 Node 里启动 plugin 的 BlockBlendServer，用 mock 的 net 模块，
// 验证它能接收 Blender 端 Python 序列化出的真实 payload 并正确 diff。
// 用法：node blockbench_plugin/e2e_harness.mjs
import { BlockBlendServer } from './server.ts';

// Mock net 模块：用 Node 的真实 net，适配到 server 期望的接口
import net from 'node:net';
const mockNet = {
  createServer(cb) {
    return net.createServer((socket) => {
      // 适配 socket 接口（Node 原生 socket 已兼容 on('data')/end/destroy）
      cb(socket);
    });
  },
};

let lastPayload = null;
let applyCount = 0;
const server = new BlockBlendServer(mockNet, {
  onSync: (p) => {
    lastPayload = p;
    applyCount++;
    console.log(`[server] 收到 sync #${applyCount}: scene=${p.scene_id} bones=${p.bones.length} cubes=${p.cubes.length} animations=${(p.animations ?? []).length}`);
    return { ok: true, applied: { bones: p.bones.length, cubes: p.cubes.length } };
  },
  onHealth: () => true,
});

const PORT = 32456;
await server.start(PORT, '127.0.0.1');
console.log(`[harness] BlockBlend server listening on :${PORT}`);
console.log('[harness] 等待 Blender 推送... (Ctrl+C 退出)');
