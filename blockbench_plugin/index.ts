/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server.ts';
import { applier } from './applier.ts';
import { parseDomains, serializeProject, projectFingerprint, decidePush } from './snapshot.ts';
import type { SyncPayload } from './types.ts';

let server: BlockBlendServer | null = null;
let pushTimer: ReturnType<typeof setInterval> | null = null;

// 双向同步 v2（spec 2026-08-04）：BB → BL 推送。
// 操作完成粒度：1s 轻量指纹轮询 + 变化后 500ms 静默窗口 → serializeProject 全量
// POST 到 Blender 本地接收端（receiver.py :32457）。
const POLL_MS = 1000;
const BL_RECEIVER = 'http://127.0.0.1:32457/sync-reverse';

// 上次已推送/已应用的工程指纹：指纹等于基线 → 不推（含自己 apply 的结果）。
let pushBaseline: string | null = null;
// 上次检测的指纹：指纹持续变化（编辑中）→ 重置静默计时。
let lastFp: string | null = null;
// 指纹变化起始时间（毫秒）：变化持续则重置，静默 QUIET_MS 后推送一次。
let dirtySince = 0;

function detectAndPush() {
  try {
    if (typeof Format === 'undefined' || Format.id !== 'bedrock'
        || typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
      // 工程未就绪：不检测（打开/新建 Bedrock 工程后由轮询自然恢复）
      dirtySince = 0;
      return;
    }
    const fp = projectFingerprint();
    const decision = decidePush(fp, pushBaseline, dirtySince, lastFp, Date.now());
    lastFp = fp;
    dirtySince = decision.dirtySince;
    if (decision.push) {
      pushSnapshot();
    }
  } catch {
    dirtySince = 0;
  }
}

function pushSnapshot() {
  const r = serializeProject();
  if (!r.ok) return;
  const body = JSON.stringify(r.payload);
  fetch(BL_RECEIVER, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  })
    .then((res) => {
      if (res.ok) pushBaseline = projectFingerprint(); // 推送成功 → 基线前移
    })
    .catch(() => {
      // Blender 接收端未起/端口冲突：静默跳过，下次指纹变化再试
    });
}

// BB 端动画通道跳过警告的展示节流（防抖同步会高频触发，避免刷屏）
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
        if (r.ok) {
          // 基线重置：本次应用的内容视为已同步，不反向推送（防回环）
          pushBaseline = projectFingerprint();
        }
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
    // BB → BL 变化检测推送（双向同步 v2）
    pushBaseline = projectFingerprint();
    pushTimer = setInterval(detectAndPush, POLL_MS);
  },
  onunload() {
    if (pushTimer !== null) {
      clearInterval(pushTimer);
      pushTimer = null;
    }
    server?.stop();
    server = null;
  },
});
