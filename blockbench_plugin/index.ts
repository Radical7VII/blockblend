/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server.ts';
import { applier } from './applier.ts';
import { parseDomains, serializeProject } from './snapshot.ts';
import type { SyncPayload } from './types.ts';

let server: BlockBlendServer | null = null;

// BB 端动画通道跳过警告的展示节流（80ms 防抖同步会高频触发，避免刷屏）
let lastWarningAt = 0;
const WARNING_THROTTLE_MS = 3000;

BBPlugin.register('blockblend', {
  title: 'BlockBlend',
  author: 'blockblend',
  description: '接收 Blender 的实时几何同步',
  icon: 'fa-link',
  variant: 'desktop',
  version: '0.1.0',
  onload() {
    const net = (typeof requireNativeModule === 'function')
      ? requireNativeModule('net')
      : undefined;
    if (!net) {
      Blockbench.showMessageBox({
        title: 'BlockBlend', icon: 'error',
        message: '无法加载 net 模块，BlockBlend 仅支持桌面版 Blockbench。',
      });
      return;
    }
    const portRaw = Settings.get('blockblend_port');
    const port = Number(portRaw ?? 32456);
    server = new BlockBlendServer(net as any, {
      onSync: (p: SyncPayload) => {
        const r = applier.apply(p);
        if (r.ok && r.warnings?.length) {
          const now = Date.now();
          if (now - lastWarningAt > WARNING_THROTTLE_MS) {
            lastWarningAt = now;
            const first = r.warnings[0];
            const msg = r.warnings.length > 1
              ? `${first}（另有 ${r.warnings.length - 1} 条）`
              : first;
            Blockbench.showQuickMessage(`BlockBlend: ${msg}`, 3000);
          }
        }
        return r;
      },
      onHealth: () => true,
      onSnapshot: (domains?: string) => serializeProject(parseDomains(domains)),
    });
    server.start(port).then(() => {
      Blockbench.showQuickMessage(`BlockBlend 监听 :${port}`, 2000);
    }).catch((e) => {
      Blockbench.showMessageBox({
        title: 'BlockBlend', icon: 'error',
        message: `启动失败（端口 ${port} 可能被占用）：${String(e)}`,
      });
    });
  },
  onunload() {
    server?.stop();
    server = null;
  },
});
