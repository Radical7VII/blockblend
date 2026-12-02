/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server.ts';
import { applier, installPosePreviewHook } from './applier.ts';
import { objectFingerprints, serializeIncremental, serializeProject, serializeTextures } from './snapshot.ts';
import { EventHub } from './events_hub.ts';
import type { CameraPayload, SyncPayload } from './types.ts';
import { dbg } from './log.ts';

let server: BlockBlendServer | null = null;
let debugSetting: { delete(): void } | null = null;
let maxCubesSetting: { delete(): void } | null = null;
let poseHook: { delete(): void } | null = null;
let liveTimer: ReturnType<typeof setInterval> | null = null;
const listeners: { delete(): void }[] = [];
const hub = new EventHub();

function readLiveState() {
  const state = applier.getStateSnapshot(hub.seq);
  const animation = {
    active_animation_id: state.active_animation_id,
    playing_animation_ids: state.playing_animation_ids,
  };
  return {
    project: state.project_id,
    mode: { mode: state.mode, ...animation, timeline_time: state.timeline_time },
    animation: { ...animation, molang_variables: state.molang_variables },
    timeline: { time: state.timeline_time, playing: typeof Timeline !== 'undefined' && Timeline.playing === true },
    selection: state.selection,
  };
}

let baseline: ReturnType<typeof readLiveState> | null = null;

let editTimer: ReturnType<typeof setTimeout> | null = null;
let editProject: string | null = null;
interface EditBaseline {
  model: Map<string, string>;
  textures: Map<string, string | undefined>;
  pending?: boolean;
}
const editBaselines = new Map<string, EditBaseline>();
let cameraSignature: string | undefined;
let cameraEchoUntil = 0;

function seedEdits(project: string | null) {
  if (editTimer !== null) clearTimeout(editTimer);
  editTimer = null;
  editProject = project;
  if (project && !editBaselines.has(project)) {
    editBaselines.set(project, {
      model: objectFingerprints(),
      textures: new Map(serializeTextures().map(t => [t.name, t.fingerprint])),
    });
  }
  cameraSignature = undefined;
  cameraEchoUntil = 0;
}

function offsetCameraGrid(camera: CameraPayload, sign: number): CameraPayload {
  // Blockbench centers its Three.js scene for corner-origin formats, while
  // the wire uses the model's coordinates (the same grid as cube pivots).
  if (typeof Format === 'undefined' || (Format as any).centered_grid !== false) return camera;
  const point = ([x, y, z]: CameraPayload['position']): CameraPayload['position'] =>
    [x + sign * 8, y, z + sign * 8];
  return { ...camera, position: point(camera.position), target: point(camera.target) };
}

function sampleCamera() {
  const project = applier.getProjectInfo().project_id;
  const camera = applier.getCameraSnapshot();
  if (!project || !camera) return;
  const previous = cameraSignature;
  cameraSignature = JSON.stringify(camera);
  if (previous !== undefined && previous !== cameraSignature && Date.now() >= cameraEchoUntil) {
    hub.emit('camera_changed', { project_id: project, camera: offsetCameraGrid(camera, 1) });
  }
}

function queueEdit() {
  if (hub.suppressed) return;
  sampleLiveState();
  const project = editProject;
  const sent = project && editBaselines.get(project);
  if (!project || !sent) return;
  sent.pending = true;
  if (editTimer !== null) clearTimeout(editTimer);
  editTimer = setTimeout(() => {
    editTimer = null;
    if (hub.suppressed || applier.getProjectInfo().project_id !== project) return;
    sent.pending = false;
    const delta = serializeIncremental(sent.model, true);
    const textures = serializeTextures();
    const changed = textures.filter(t => sent.textures.get(t.name) !== t.fingerprint);
    sent.textures = new Map(textures.map(t => [t.name, t.fingerprint]));
    if (changed.length) hub.emit('texture_changed', { ...applier.advanceRevision(), project_id: project, textures: changed });
    if (!delta.ok) return;
    sent.model = delta.nextFps;
    const p = delta.payload;
    if (p.bones.length || p.cubes.length || p.meshes?.length || p.animations?.length || p.deleted?.length) {
      const meta = { ...applier.advanceRevision(), project_id: project };
      hub.emit('model_changed', { ...meta, payload: { ...p, project_id: project, revision: meta.revision } });
    }
  }, 300);
}

function sampleLiveState() {
  if (hub.suppressed) return;
  const current = readLiveState();
  const projectChanged = current.project !== editProject;
  if (projectChanged) seedEdits(current.project);
  const previous = baseline;
  baseline = current;
  if (current.mode.mode === 'edit' || current.timeline.playing
      || (previous && (current.timeline.time !== previous.timeline.time
        || current.animation.active_animation_id !== previous.animation.active_animation_id))) {
    applier.clearExternalPose();
  }
  const emit = (type: 'anim_state_changed' | 'timeline_changed' | 'selection_changed', before: object | undefined, after: object) => {
    if (current.project && (current.project !== previous?.project || JSON.stringify(before) !== JSON.stringify(after))) {
      hub.emit(type, { ...after, project_id: current.project });
    }
  };
  if (current.project && (current.project !== previous?.project || current.mode.mode !== previous.mode.mode)) {
    hub.emit('mode_changed', { ...current.mode, project_id: current.project });
  }
  emit('anim_state_changed', previous?.animation, current.animation);
  emit('timeline_changed', previous?.timeline, current.timeline);
  emit('selection_changed', previous?.selection, current.selection);
  if (projectChanged && current.project && editBaselines.get(current.project)?.pending) queueEdit();
}

function incoming<Args extends unknown[], Result>(fn: (...args: Args) => Result) {
  return (...args: Args): Result => hub.withSuppressedOutgoing(() => {
    try { return fn(...args); }
    finally {
      const state = readLiveState();
      baseline = state;
    }
  });
}

// BB 端动画通道跳过警告/错误的展示节流（防抖同步会高频触发，避免刷屏）
let lastWarningAt = 0;
let lastErrorAt = 0;
const WARNING_THROTTLE_MS = 3000;

// BB 端模式切换（2026-08-22）：BL 进 Pose Mode → BB 动画模式（animate），
// 切回 Object/其它 → BB 编辑模式（edit）。走 Modes.options[id].select()
// （Blockbench modes.ts 权威：select 处理 unselect/UI/outliner 更新，
// 直接置 Modes.selected 是脏切换）。接收端抑制模式切换引发的外发事件。options 参数化便于离线测试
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
  author: 'Radical7VII',
  description: 'Blender 与 Blockbench 双向实时建模与动画同步插件',
  icon: 'fa-link',
  variant: 'desktop',
  version: '0.2.0',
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
      onSync: incoming((p: SyncPayload) => {
        dbg(`[BL→BB] 收到同步 scene=${p.scene_id} bones=${p.bones.length} cubes=${p.cubes.length} animations=${(p.animations ?? []).length} ${p.deleted !== undefined ? '增量' : '全量'}`);
        const project = applier.getProjectInfo().project_id;
        if (project !== editProject) seedEdits(project);
        const sent = project ? editBaselines.get(project) : undefined;
        const before = sent ? objectFingerprints() : null;
        const r = applier.apply(p);
        if (r.ok && !r.duplicate && sent && before) {
          const after = objectFingerprints();
          for (const key of before.keys()) if (!after.has(key)) sent.model.delete(key);
          for (const [key, fp] of after) if (fp !== before.get(key)) sent.model.set(key, fp);
        }
        if (r.ok) {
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
      }),
      onState: () => applier.getStateSnapshot(hub.seq),
      onEvents: async (since, timeout, signal) => ({
        ...await hub.poll(since, timeout, signal),
        session_id: applier.getProjectInfo().session_id,
      }),
      onCamera: incoming((cam) => {
        const result = applier.applyCamera(offsetCameraGrid(cam, -1));
        if (result.ok) cameraEchoUntil = Date.now() + 300;
        return result;
      }),
      onTimeline: incoming((req) => applier.checkTargetProject(req.target_project_id)
        ?? applier.applyTimeline(req.time, req.playing)),
      onSelection: incoming((req) => applier.checkTargetProject(req.target_project_id)
        ?? applier.applySelection(req)),
      onHealth: () => applier.getHealthInfo(),
      onSnapshot: () => {
        const result = serializeProject();
        if (result.ok && result.payload) result.payload.event_seq = hub.seq;
        return result;
      },
      // BL→BB 模式切换（2026-08-22）：见 switchBlockbenchMode。支持可选 target_project_id 校验。
      onMode: incoming((mode, targetProjectId, activeAnimId, time) => {
        const mismatch = applier.checkTargetProject(targetProjectId);
        if (mismatch) return mismatch;
        if (mode === 'edit') applier.clearExternalPose();
        const result = switchBlockbenchMode(mode);
        if (result.ok && mode === 'animate') {
          if (activeAnimId) applier.selectAnimation(activeAnimId, targetProjectId);
          if (typeof Timeline !== 'undefined' && time !== undefined && Number.isFinite(time)) {
            applier.applyTimeline(time);
          }
        }
        return result;
      }),
      onAnimActive: incoming((id, targetProjectId) => applier.selectAnimation(id, targetProjectId)),
      onPose: incoming((pose) => applier.applyPose(pose)),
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
    baseline = readLiveState();
    listeners.push(
      Blockbench.on('select_mode', sampleLiveState),
      Blockbench.on('update_selection', sampleLiveState),
      Blockbench.on('finished_edit', queueEdit),
      Blockbench.on('undo', queueEdit),
      Blockbench.on('redo', queueEdit),
      Blockbench.on('select_project', sampleLiveState),
      Blockbench.on('timeline_play', sampleLiveState),
      Blockbench.on('select_animation', sampleLiveState),
    );
    seedEdits(baseline.project);
    liveTimer = setInterval(() => {
      sampleLiveState();
      sampleCamera();
    }, 40);
  },
  onunload() {
    for (const listener of listeners.splice(0)) listener.delete();
    if (liveTimer !== null) clearInterval(liveTimer);
    liveTimer = null;
    poseHook?.delete();
    poseHook = null;
    applier.clearExternalPose();
    debugSetting?.delete();
    debugSetting = null;
    maxCubesSetting?.delete();
    maxCubesSetting = null;
    hub.resetHistory();
    baseline = null;
    seedEdits(null);
    editBaselines.clear();
    server?.stop();
    server = null;
  },
});
