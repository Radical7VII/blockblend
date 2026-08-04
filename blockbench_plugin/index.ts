/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server.ts';
import { applier } from './applier.ts';
import { parseDomains, serializeProject, objectFingerprints, serializeIncremental, projectFingerprint, decidePush } from './snapshot.ts';
import type { SyncPayload } from './types.ts';

let server: BlockBlendServer | null = null;
let quietTimer: ReturnType<typeof setTimeout> | null = null;
let editListener: { delete(): void } | null = null;
let loadListener: { delete(): void } | null = null;
let newProjectListener: { delete(): void } | null = null;

// 双向同步 v2（spec 2026-08-04）：BB → BL 推送。
// 操作完成粒度：Blockbench 事件驱动（源码验证 2026-08-04）：
//   Undo.finishEdit() → Blockbench.dispatchEvent('finished_edit', {aspects, message})
//   一次拖动/编辑（进入 Undo 历史） = 一次 finished_edit，正是「操作完成」信号
//   （源码 js/undo.js，类型 custom/misc.d.ts）。几何/动画编辑均经 Undo，无轮询。
// 事件 → markDirty（重置 500ms 静默窗口）→ 静默后 serializeProject 全量 POST :32457。
// 打开/新建工程由 load_project/new_project 事件触发对齐。
// 已知限制：不走 Undo 的修改（控制台/脚本直接改属性、纹理绘制）不触发同步。
const BL_RECEIVER = 'http://127.0.0.1:32457/sync-reverse';

// 上次已推送/已应用的工程指纹：指纹等于基线 → 不推（含自己 apply 的结果）。
let pushBaseline: string | null = null;
// 指纹变化起始时间（毫秒）：markDirty（finished_edit 事件）设置，静默 QUIET_MS 后推送。
let dirtySince = 0;
// 上次成功推送的对象指纹表：增量同步 diff 基线（首推空表 → 全量）。
let sentFps = new Map<string, string>();

/** 编辑完成/工程切换事件 → 标记脏并安排 500ms 静默后检测。 */
function markDirty() {
  dirtySince = Date.now();
  if (quietTimer !== null) clearTimeout(quietTimer);
  quietTimer = setTimeout(() => {
    quietTimer = null;
    detectAndPush();
  }, 500);
}

function detectAndPush() {
  try {
    if (typeof Format === 'undefined' || Format.id !== 'bedrock'
        || typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
      // 工程未就绪：保留脏状态并重试（load_project 后 Outliner 就绪时序兜底）
      if (dirtySince !== 0 && quietTimer === null) {
        quietTimer = setTimeout(() => {
          quietTimer = null;
          detectAndPush();
        }, 1000);
      }
      return;
    }
    const fp = projectFingerprint();
    const decision = decidePush(fp, pushBaseline, dirtySince, Date.now());
    dirtySince = decision.dirtySince;
    if (decision.push) {
      pushSnapshot();
    }
  } catch (e) {
    console.error('[blockblend] 变化检测失败:', e);
    dirtySince = 0;
  }
}

function pushSnapshot() {
  // 增量：只带变化对象（自动同步）；手动「同步到 Blender」走 GET /snapshot 全量，不经过这里
  const r = serializeIncremental(sentFps);
  if (!r.ok) return;
  const body = JSON.stringify(r.payload);
  fetch(BL_RECEIVER, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body,
  })
    .then((res) => {
      if (res.ok) {
        sentFps = r.nextFps;             // 增量基线前移
        pushBaseline = projectFingerprint(); // 推送成功 → 基线前移
      }
    })
    .catch(() => {
      // Blender 接收端未起/端口冲突：静默跳过，下次变化再试（sentFps 未更新 → 重发变化）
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
          // 基线重置：本次应用的内容视为已同步，不反向推送（防回环）；
          // 增量基线也重置为当前对象指纹——BL 应用后的内容不再当变化重发
          pushBaseline = projectFingerprint();
          sentFps = objectFingerprints();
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
    // BB → BL 变化检测推送（双向同步 v2，事件驱动；无轮询）
    // 事件名源码验证（blockbench/js/undo.js finishEdit → dispatchEvent('finished_edit')）；
    // load_project/new_project 在工程打开/新建时触发（js/io/project.ts）。
    pushBaseline = projectFingerprint();
    editListener = Blockbench.on('finished_edit', markDirty);
    loadListener = Blockbench.on('load_project', markDirty);
    newProjectListener = Blockbench.on('new_project', markDirty);
  },
  onunload() {
    editListener?.delete();
    editListener = null;
    loadListener?.delete();
    loadListener = null;
    newProjectListener?.delete();
    newProjectListener = null;
    if (quietTimer !== null) {
      clearTimeout(quietTimer);
      quietTimer = null;
    }
    server?.stop();
    server = null;
  },
});
