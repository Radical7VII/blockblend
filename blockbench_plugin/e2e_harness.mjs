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
  // 三期反向同步：真实插件里此回调返回 snapshot.serializeProject() 的
  // 工程序列化结果；harness 里给一份固定示例，供 Blender 端联调 GET /snapshot。
  onSnapshot: () => ({
    ok: true,
    payload: {
      protocol: 'blockblend',
      version: 3,
      source: 'blockbench',
      scene_id: 'harness-example',
      scale: 1.0,
      bones: [
        { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
        { id: 'bone-1', name: 'Bone1', parent: 'bb_root', pivot: [0, 16, 0], rotation: [0, 0, 0] },
        // 嵌套 + 旋转：验证 keep-transform（子 location = 绝对 pivot）与旋转映射
        { id: 'bone-2', name: 'Bone2', parent: 'bone-1', pivot: [0, 32, 0], rotation: [0, 45, 0] },
        { id: 'bone-3', name: 'Bone3', parent: 'bone-2', pivot: [16, 48, 0], rotation: [0, 0, 0] },
      ],
      cubes: [
        { id: 'cube-1', name: 'Cube1', bone: 'bone-1', origin: [-8, 0, -8], size: [16, 16, 16], pivot: [0, 8, 0], rotation: [0, 0, 0], inflate: 0,
          uv: {
            north: { uv: [0, 0, 16, 16], rotation: 0 },
            south: { uv: [0, 0, 16, 16], rotation: 0 },
            east: { uv: [0, 0, 16, 16], rotation: 0 },
            west: { uv: [0, 0, 16, 16], rotation: 0 },
            up: { uv: [0, 0, 16, 16], rotation: 0 },
            down: { uv: [0, 0, 16, 16], rotation: 0 },
          },
          texture: 'skin', texture_size: [32, 32] },
      ],
      animations: [],
    },
  }),
});

const PORT = Number(process.env.PORT ?? 32456);
await server.start(PORT, '127.0.0.1');
console.log(`[harness] BlockBlend server listening on :${PORT}`);
console.log('[harness] 等待 Blender 推送... (Ctrl+C 退出)');
