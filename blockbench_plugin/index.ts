/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server.ts';
import { applier, installPosePreviewHook } from './applier.ts';
import { serializeProject, objectFingerprints, serializeIncremental, projectFingerprint, decidePush } from './snapshot.ts';
import { fnv1a } from './diff.ts';
import type { SyncPayload } from './types.ts';
import { dbg } from './log.ts';

let server: BlockBlendServer | null = null;
let quietTimer: ReturnType<typeof setTimeout> | null = null;
let editListener: { delete(): void } | null = null;
let loadListener: { delete(): void } | null = null;
let newProjectListener: { delete(): void } | null = null;
let debugSetting: { delete(): void } | null = null;
let maxCubesSetting: { delete(): void } | null = null;
// render_frame 监听句柄（2026-08-23，BL Pose 操作同步）：onunload 清理。
let poseHook: { delete(): void } | null = null;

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
// 推送序号：单调递增，接收端（receiver.py）用它拒绝乱序/重复推送（后改者赢保护）。
let pushSeq = 0;
// fetch 在途：去重，避免两次推送并发 POST 乱序到达（receiver 后写者赢 + seq 拒绝）。
let pushing = false;
// 在途期间的编辑 → 完成后立即重推最新增量（sentFps 未前移 → 含全部未确认变化）。
let repushPending = false;
// 推送失败退避重试（BL 未启动/禁用/apply 失败时基线不动，恢复后自动补发）。
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let retryAttempt = 0;
// 卸载标志：onunload 置 true、onload 置 false。退避定时器/在途 fetch 的 finally
// 仍可能在插件禁用后调到 pushSnapshot——短路防「卸载后继续 POST」与「重载后
// 新旧会话叠加并发推送」。
let unloaded = false;
// 工程代际：load_project/new_project 自增。fetch 在途期间切工程时，成功回调
// 据此丢弃旧工程基线（见 pushSnapshot 成功分支）。
let projectEpoch = 0;
// apply 代际：一次 BL→BB 推送被 apply（onSync 成功）时自增。fetch 在途期间
// 发生 apply 时，成功回调若用发送前快照覆盖基线，会把 apply 刚重置的
// sentFps/pushBaseline 回滚 → 下次把 BL 内容当变化发回去（回声往返）。
// 与 projectEpoch 区别：后者作废「切工程」，这里作废「对端 apply」。
let applyEpoch = 0;
// fetch 超时（毫秒）：BL receiver apply 确认超时 8s，BB 端 fetch 再加缓冲。
// 否则 BL 进程无响应（挂起/崩溃但端口未关）时 fetch 永久 pending → pushing
// 卡 True → 后续编辑只进 repushPending 永不推送（同步静默失效，2026-08-07 修）。
// 可经 Settings 键 blockblend_push_timeout_ms 覆盖（测试注入短超时用）。
const PUSH_TIMEOUT_MS = 20000;

function pushTimeoutMs(): number {
  try {
    if (typeof Settings === 'undefined') return PUSH_TIMEOUT_MS;
    const v = Settings.get('blockblend_push_timeout_ms');
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? n : PUSH_TIMEOUT_MS;
  } catch {
    return PUSH_TIMEOUT_MS;
  }
}

// 单调序号（BB→BL）：localStorage 持久化——插件重载后继续递增。否则 seq 归零后
// 会被 BL 端 _last_seq（addon 常驻内存不重置）判 stale 全拒，且 BL 已按大序号
// 前移 → 后续推送永远 stale → 同步静默失效。
function nextSeq(): number {
  try {
    pushSeq = Number(localStorage.getItem('blockblend_seq') ?? '0') || 0;
  } catch {
    // 存储不可用：会话内序号（重载后可能被 BL 端拒绝，最坏需重启 BL addon）
  }
  pushSeq += 1;
  try { localStorage.setItem('blockblend_seq', String(pushSeq)); } catch { }
  return pushSeq;
}

function scheduleRetry() {
  if (retryTimer !== null) return;
  const delay = Math.min(1000 * 2 ** retryAttempt, 10000);
  retryAttempt += 1;
  retryTimer = setTimeout(() => {
    retryTimer = null;
    pushSnapshot();
  }, delay);
}

function clearRetry() {
  if (retryTimer !== null) { clearTimeout(retryTimer); retryTimer = null; }
  retryAttempt = 0;
}

/** 编辑完成/工程切换事件 → 标记脏并安排 500ms 静默后检测。 */
function markDirty() {
  dirtySince = Date.now();
  if (quietTimer !== null) clearTimeout(quietTimer);
  quietTimer = setTimeout(() => {
    quietTimer = null;
    detectAndPush();
  }, 500);
}

// 把 BL→BB 推送中本次 apply 涉及的对象并入 BB→BL 增量基线 sentFps。
// 只 upsert payload 内对象的指纹（这些已被 apply，不再当变化重发），其余
// 保留旧基线——否则用 objectFingerprints() 整表覆盖会把「apply 时已存在但
// 未推送的本地编辑」也记为已同步 → 静默窗口到期 detectAndPush 不推 → 编辑
// 永久吞掉（2026-08-13 审计修复，与 BL 端 ack_fingerprint._merge_acked 对称）。
// deleted 的对象从基线移除：BL 已删，不重发。
function mergeAckedObjects(p: SyncPayload) {
  const fps = objectFingerprints();
  for (const b of p.bones) { const k = `b:${b.id}`; const v = fps.get(k); if (v) sentFps.set(k, v); }
  for (const c of p.cubes) { const k = `c:${c.id}`; const v = fps.get(k); if (v) sentFps.set(k, v); }
  for (const m of p.meshes ?? []) { const k = `m:${m.id}`; const v = fps.get(k); if (v) sentFps.set(k, v); }
  for (const a of p.animations ?? []) { const k = `a:${a.id}`; const v = fps.get(k); if (v) sentFps.set(k, v); }
  for (const id of p.deleted ?? []) {
    sentFps.delete(`b:${id}`);
    sentFps.delete(`c:${id}`);
    sentFps.delete(`m:${id}`);
    sentFps.delete(`a:${id}`);
  }
}

function detectAndPush() {
  try {
    if (typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
      // 工程未就绪：保留脏状态并重试（load_project 后 Outliner 就绪时序兜底）
      // 2026-08-16：不再要求 Format.id==='bedrock'——非 Bedrock 工程（Generic）
      // 编辑也触发 BB→BL 推送，无需先切格式。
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

async function pushSnapshot() {
  // 卸载后短路：clearRetry 已清定时器，但在途 fetch 的 finally 重推、已排队的
  // 微任务仍会走到这里 → 禁用/重载插件后继续向 BL POST。
  if (unloaded) return;
  // 在途去重：上一发送未完成时排队（完成后重推最新增量）。
  // 并发 POST 会被 receiver 后写者赢 + seq 拒绝处理，本地去重更干净。
  if (pushing) { repushPending = true; return; }
  pushing = true;
  // 本次推送所属的工程代际与 apply 代际：成功回调前若切了工程或发生了一次
  // BL→BB apply，基线必须作废（否则旧基线覆盖导致回声/误删）。
  const epoch = projectEpoch;
  const sendApplyEpoch = applyEpoch;
  try {
    // 增量：只带变化对象（自动同步）；手动「同步到 Blender」走 GET /snapshot 全量，不经过这里
    const r = serializeIncremental(sentFps);
    if (!r.ok) {
      // 序列化失败必须退避重试，不能静默 return：退避重试期间用户切到非 Bedrock
      // 格式时，定时器直接调 pushSnapshot（不经 detectAndPush 的 Format 门禁）→
      // 静默丢弃，切回 Bedrock 后也不会自动补发（与下方 catch 分支语义一致）。
      dbg(`[BB→BL] 序列化失败（${r.error}），退避重试`);
      scheduleRetry();
      return;
    }
    r.payload.seq = nextSeq();
    const body = JSON.stringify(r.payload);
    const isInc = r.payload.deleted !== undefined;
    dbg(`[BB→BL] 推送 scene=${r.payload.scene_id} bones=${r.payload.bones.length} cubes=${r.payload.cubes.length} deleted=${(r.payload.deleted ?? []).length} seq=${r.payload.seq} ${isInc ? '增量' : '全量'}`);
    let res: Response;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), pushTimeoutMs());
    try {
      res = await fetch(BL_RECEIVER, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
        signal: controller.signal,
      });
    } catch {
      // Blender 接收端未起/端口冲突/超时：退避重试（基线不动 → 重发变化）
      dbg('[BB→BL] 推送失败（BL 接收端不可达/超时），退避重试');
      scheduleRetry();
      return;
    } finally {
      clearTimeout(timer);
    }
    if (res.ok) {
      // 200 + stale：本包序号旧（更更新推送已应用）→ 内容被覆盖，基线不动、不重发
      // 200 + 非 stale：BL 已应用（receiver 确认语义）→ 增量基线前移
      let stale = false;
      try { stale = (await res.json()).stale === true; } catch { }
      if (stale) {
        dbg('[BB→BL] 推送 stale（已被更新推送覆盖）');
      } else if (epoch !== projectEpoch || sendApplyEpoch !== applyEpoch) {
        // 本次 fetch 在途期间切了工程（onProjectChange 已清空 sentFps），或
        // 发生了一次 BL→BB apply（onSync 已重置基线）：
        // 若把旧 nextFps 写回，下次推送退化成「带 deleted 的增量」（误删）
        // 或把 apply 内容当变化重发（回声）。丢弃本次基线 → 后续走全量首推。
        dbg('[BB→BL] 推送成功但基线已作废（切工程/对端 apply），丢弃旧基线');
        clearRetry();
      } else {
        sentFps = r.nextFps;             // 增量基线前移
        // 基线 = 本次已推送 payload 的工程指纹（序列化快照时刻），不是完成时的
        // projectFingerprint()：推送在途期间的编辑若并入基线，静默检测会把它
        // 误判为「已推送」→ 该编辑永久丢失（2026-08-07 修，真实场景：fetch 在途
        // 几十 ms 内用户继续编辑）。与 BL 端 _outgoing_fp（payload 快照指纹）语义一致。
        pushBaseline = fnv1a([...r.nextFps.values()].join('|'));
        clearRetry();
        dbg('[BB→BL] 推送成功');
      }
    } else {
      dbg(`[BB→BL] 推送被拒 HTTP ${res.status}，退避重试`);
      scheduleRetry();
    }
  } catch (e) {
    // 序列化/其他异常：记录并退避重试（不静默丢变化）
    console.error('[blockblend] 推送失败:', e);
    scheduleRetry();
  } finally {
    pushing = false;
    if (repushPending) {
      repushPending = false;
      // 在途期间有新编辑：立即重推最新增量（sentFps 未前移 → 重发全部未确认变化）
      pushSnapshot();
    }
  }
}

// BB 端动画通道跳过警告/错误的展示节流（防抖同步会高频触发，避免刷屏）
let lastWarningAt = 0;
let lastErrorAt = 0;
const WARNING_THROTTLE_MS = 3000;

// BB 端模式切换（2026-08-22）：BL 进 Pose Mode → BB 动画模式（animate），
// 切回 Object/其它 → BB 编辑模式（edit）。走 Modes.options[id].select()
// （Blockbench modes.ts 权威：select 处理 unselect/UI/outliner 更新，
// 直接置 Modes.selected 是脏切换）。模式切换不触发 finished_edit 推送
// （BB→BL 自动推送已禁用），无回环。options 参数化便于离线测试
// （不依赖全局 Modes）；缺省 = 运行时全局。
export function switchBlockbenchMode(
  mode: 'edit' | 'animate',
  options: Record<string, { select(): void } | undefined> = Modes.options,
): { ok: boolean; error?: string } {
  try {
    const target = options[mode === 'animate' ? 'animate' : 'edit'];
    if (target && typeof target.select === 'function') {
      target.select();
      return { ok: true };
    }
    return { ok: false, error: `Blockbench 无 ${mode} 模式` };
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    return { ok: false, error: msg };
  }
}

BBPlugin.register('blockblend', {
  title: 'BlockBlend',
  author: 'blockblend',
  description: '接收 Blender 的实时几何同步',
  icon: 'fa-link',
  variant: 'desktop',
  version: '0.1.0',
  onload() {
    unloaded = false;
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
        dbg(`[BL→BB] 收到同步 scene=${p.scene_id} bones=${p.bones.length} cubes=${p.cubes.length} animations=${(p.animations ?? []).length} ${p.deleted !== undefined ? '增量' : '全量'}`);
        const hadPending = dirtySince !== 0 || quietTimer !== null;
        const r = applier.apply(p);
        if (r.ok) {
          applyEpoch += 1;
          // 双向自动推送已禁用（editListener === null）：跳过每次同步全量遍历
          // projectFingerprint + objectFingerprints 的双重开销（千盒模型省数十 ms）。
          if (editListener !== null) {
            if (hadPending) {
              mergeAckedObjects(p);
              dbg('[BL→BB] 应用完成（存在未推送编辑，仅并入 apply 对象基线）');
            } else {
              pushBaseline = projectFingerprint();
              sentFps = objectFingerprints();
            }
          }
          dbg(`[BL→BB] 应用完成 bones=${r.applied?.bones ?? 0} cubes=${r.applied?.cubes ?? 0} rev=${r.revision ?? 0}${r.duplicate ? ' (duplicate)' : ''}`);
        } else {
          dbg(`[BL→BB] 应用失败(${r.code ?? 'error'}): ${r.error ?? 'unknown'}`);
          const now = Date.now();
          if (now - lastErrorAt > WARNING_THROTTLE_MS) {
            lastErrorAt = now;
            const prefix = r.code === 'project_mismatch'
              ? 'BlockBlend 工程不匹配'
              : (r.code === 'revision_stale' ? 'BlockBlend 版本冲突' : 'BlockBlend 同步失败');
            Blockbench.showQuickMessage(`${prefix}: ${r.error ?? '未知错误'}`, 3500);
          }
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
      onHealth: () => applier.getHealthInfo(),
      onSnapshot: () => serializeProject(),
      // BL→BB 模式切换（2026-08-22）：见 switchBlockbenchMode。支持可选 target_project_id 校验。
      onMode: (mode, targetProjectId) => {
        const mismatch = applier.checkTargetProject(targetProjectId);
        if (mismatch) return mismatch;
        if (mode === 'edit') applier.clearExternalPose();
        return switchBlockbenchMode(mode);
      },
      // BL 激活动画 → BB 设当前动画（2026-09-06，Animation.select()）。支持可选 target_project_id 校验。
      onAnimActive: (id, targetProjectId) => applier.selectAnimation(id, targetProjectId),
      // 动画模式：BL Pose 摆骨 → overlay bone mesh（不写 keyframe，不 setTime）。
      // 落 kf 会固化错误 position，子 cube 错位。旧插件 404。
      onPose: (pose) => {
        const bones = Object.keys(pose.bones ?? {});
        // 只打 delta 非 0 的 bone（前 3 个），用户操作哪个就显示哪个
        const changed: string[] = [];
        for (const id of bones) {
          const b = (pose.bones as any)[id];
          const vals = [...(b?.rotation ?? []), ...(b?.position ?? [])];
          if (vals.some((v: number) => Math.abs(v) > 1e-9)) {
            changed.push(`${id} r=${JSON.stringify(b.rotation)} p=${JSON.stringify(b.position)}`);
            if (changed.length >= 3) break;
          }
        }
        const sample = changed.length ? changed : bones.slice(0, 1).map((id) => {
          const b = (pose.bones as any)[id];
          return `${id} r=${JSON.stringify(b?.rotation)} p=${JSON.stringify(b?.position)}`;
        });
        dbg(`[BL→BB] 收到 pose 帧=${pose.frame} time=${pose.time} bones=${bones.length} 变化=${changed.length}${sample.length ? ` | ${sample.join(' ; ')}` : ''}`);
        return applier.applyPose(pose);
      },
    });
    // 动画模式渲染钩子：render_frame 每帧应用 BL 外部 pose（纯预览）
    poseHook = installPosePreviewHook();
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
    // 调试日志开关（File > Preferences > Settings > BlockBlend），默认开。
    // log.ts 的 dbg() 读 Settings.get('blockblend_debug')，无需额外联动。
    try {
      debugSetting = new Setting('blockblend_debug', {
        name: 'BlockBlend 调试日志',
        type: 'toggle',
        category: 'BlockBlend',
        value: true,
      });
    } catch {
      debugSetting = null;
    }
    // 调试用：只同步前 N 个 cube（0/空 = 不限）。改值后需重新同步生效。
    try {
      maxCubesSetting = new Setting('blockblend_max_cubes', {
        name: '调试:只同步前N个cube',
        type: 'number',
        category: 'BlockBlend',
        value: 0,
        min: 0,
      });
    } catch {
      maxCubesSetting = null;
    }
    pushBaseline = projectFingerprint();
    // BB → BL 变化检测推送（双向同步 v2，事件驱动）——2026-08-18 起禁用：
    // 用户决策改为「BL→BB 实时 + BB→BL 手动（BL 点"同步到 Blender"拉取）」。
    // 不再注册 finished_edit/load_project/new_project 监听器 → BB 从不自动推回
    // BL，彻底消除双向回声死循环（此前 apply 后 markDirty 静默窗口 + BL 回声
    // 可形成周期性互推）。手动拉取走 GET /snapshot（onSnapshot → serializeProject），
    // 不经 pushSnapshot 链路。markDirty/detectAndPush/pushSnapshot 代码保留
    // （潜在复用），但无事件触发 = 不可达。
    //
    // 注：onSync（BL→BB apply）仍会重置 pushBaseline/sentFps —— 虽单向下不再
    // 需要防反向推，但保留无害且语义清晰（BL 推来内容视为已同步）。
    editListener = null;
    loadListener = null;
    newProjectListener = null;
  },
  onunload() {
    editListener?.delete();
    editListener = null;
    loadListener?.delete();
    loadListener = null;
    newProjectListener?.delete();
    newProjectListener = null;
    poseHook?.delete();
    poseHook = null;
    applier.clearExternalPose();
    debugSetting?.delete();
    debugSetting = null;
    maxCubesSetting?.delete();
    maxCubesSetting = null;
    if (quietTimer !== null) {
      clearTimeout(quietTimer);
      quietTimer = null;
    }
    // 退避定时器与在途推送标志必须一并清：否则退避期（1→10s）内禁用/重载插件，
    // 定时器到期仍会 POST；pushing 残留 true 还会让重载后的首推被误判为在途。
    unloaded = true;
    clearRetry();
    pushing = false;
    repushPending = false;
    dirtySince = 0;
    server?.stop();
    server = null;
  },
});
