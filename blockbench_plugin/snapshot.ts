/// <reference types="blockbench-types" />
import { applier } from './applier.ts';
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, BoneChannel, KeyframePayload, Domain } from './types.ts';
import { fnv1a } from './diff.ts';

// 双向同步 v2 变化检测：静默窗口（编辑停止多久后推送）。与 index.ts 共用。
export const QUIET_MS = 500;

export interface PushDecision {
  push: boolean;
  dirtySince: number;
}

/** 变化检测决策（纯函数，可单测）：指纹 vs 基线 + 静默窗口。
 *  基线命中 → 不推；dirtySince 未设 → 记录变化时刻；
 *  静默超过 QUIET_MS → 推。
 *
 *  注意：事件驱动下（index.ts markDirty）dirtySince = 变化发生时刻，
 *  由 finished_edit 事件精确给出——「指纹仍在变化」的 lastFp 判定只适用于
 *  轮询场景（2026-08-04 已删，轮询已移除）。 */
export function decidePush(
  fp: string,
  baseline: string | null,
  dirtySince: number,
  now: number,
): PushDecision {
  if (baseline !== null && fp === baseline) {
    return { push: false, dirtySince: 0 };
  }
  if (dirtySince === 0) {
    return { push: false, dirtySince: now };
  }
  if (now - dirtySince >= QUIET_MS) {
    return { push: true, dirtySince: 0 };
  }
  return { push: false, dirtySince };
}

const ROOT_ID = 'bb_root';

const FACE_DIRS = ['north', 'east', 'south', 'west', 'up', 'down'] as const;

type FaceDir = typeof FACE_DIRS[number];

// cube 主纹理 → 名字 + 尺寸（Blender 端 UV 归一化用）。
// Cube.texture 可为 Texture 对象或 uuid 字符串；找不到返回 null。
// 兜底：cube 级无纹理时找第一个启用面的 face.texture（bbmodel 常把纹理
// 挂在 face 级）。
function resolveTexture(tex: Texture | string | false | undefined,
                        faces?: CubeFace[] | Record<string, CubeFace>) {
  if (!tex) {
    // face 级兜底：第一个带纹理的启用面
    for (const face of Object.values(faces ?? {})) {
      if (face && face.enabled !== false && face.texture) {
        tex = face.texture;
        break;
      }
    }
  }
  if (!tex) return null;
  const t = typeof tex === 'string'
    ? (Project.textures ?? []).find((x) => x.uuid === tex)
    : tex;
  if (!t) return null;
  return { name: t.name, width: t.width, height: t.height };
}

type SnapshotResult =
  | { ok: true; payload: SyncPayload }
  | { ok: false; error: string };

function mapInterpolation(interp: string): KeyframePayload['interpolation'] {
  switch (interp) {
    case 'linear': return 'linear';
    case 'step': return 'step';
    case 'catmullrom': return 'catmullrom';
    case 'bezier': return 'catmullrom';
    default: return 'linear';
  }
}

// 提取单个通道的 keyframe 序列;time 单位为秒(与 animation.length 一致)。
// BB 4.x keyframe 值可能是 molang 表达式字符串（如 ysm 头发物理动画）——
// 无法序列化，跳过该 keyframe（数值 keyframe 保留）。修复：molang 被
// Number() 成 NaN 后落到 0，scale 0 会让 Blender 端 bone 塌缩成点。
function extractChannel(kfs: _Keyframe[]): KeyframePayload[] {
  const out: KeyframePayload[] = [];
  for (const kf of kfs ?? []) {
    const raw = [kf.get('x'), kf.get('y'), kf.get('z')];
    // 任一轴是字符串（molang 表达式）→ 整帧跳过
    if (raw.some((v) => typeof v === 'string')) continue;
    const num = raw.map((v) => Number(v));
    out.push({
      time: kf.time,
      value: [num[0] || 0, num[1] || 0, num[2] || 0],
      interpolation: mapInterpolation(kf.interpolation),
    });
  }
  return out;
}

/** 解析 GET /snapshot?domains=... 的 query 值：'model'|'animation'|'model,animation'。
 *  空串/非法值 → undefined（全量，向后兼容）。 */
export function parseDomains(raw: string | undefined | null): Domain[] | undefined {
  if (!raw) return undefined;
  const parts = raw.split(',').map((s) => s.trim()).filter(Boolean);
  if (!parts.length) return undefined;
  const out: Domain[] = [];
  for (const p of parts) {
    if (p === 'model' || p === 'animation') out.push(p);
  }
  return out.length ? out : undefined;
}

/** 轻量工程指纹（双向同步 v2 变化检测用）：per-object 指纹拼接 hash。
 *  与 serializeIncremental 的 per-object 指纹同一来源（objectFingerprints），
 *  保证「整体指纹变化 ⇔ 至少一个对象指纹变化」一致。
 *  覆盖：节点增删/改名/变换/尺寸/inflate/层级、动画增删/改名/length/loop/keyframe。 */
export function projectFingerprint(): string {
  return fnv1a([...objectFingerprints().values()].join('|'));
}

// per-object 指纹：Map<类型前缀+id, hash>（前缀 b:/c:/a: 隔离 bone/cube/animation id 空间）。
// 增量同步用：对比上次成功推送的表，找出变化/删除对象。
// id 与 payload 一致（applier 持久 id 优先，uuid 兜底）。
export function objectFingerprints(): Map<string, string> {
  const out = new Map<string, string>();
  if (typeof Outliner !== 'undefined' && Array.isArray(Outliner.root)) {
    const walk = (nodes: OutlinerNode[], parentBoneId: string) => {
      for (const n of nodes ?? []) {
        if (n.type === 'group') {
          const g = n as Group;
          const id = applier.getBoneId(g) ?? g.uuid;
          out.set(`b:${id}`, fnv1a(
            `g:${g.name}:${g.origin.join(',')}:${g.rotation.join(',')}:${parentBoneId}`));
          if ((g as Group).children?.length) walk((g as Group).children, id);
        } else if (n.type === 'cube') {
          const c = n as Cube;
          const id = applier.getCubeId(c) ?? c.uuid;
          out.set(`c:${id}`, fnv1a(
            `c:${c.name}:${c.from.join(',')}:${c.to.join(',')}:${c.origin.join(',')}:${c.rotation.join(',')}:${c.inflate}:${parentBoneId}`));
          if ((c as Cube).children?.length) walk((c as Cube).children, parentBoneId);
        }
      }
    };
    walk(Outliner.root, ROOT_ID);
  }
  if (typeof AnimationItem !== 'undefined') {
    for (const anim of AnimationItem.all) {
      const kfParts: string[] = [];
      for (const id of Object.keys(anim.animators ?? {})) {
        const at = anim.animators[id] as Partial<BoneAnimator>;
        if (typeof at.getGroup !== 'function') continue;
        for (const ch of ['rotations', 'position', 'scale'] as const) {
          for (const k of ((at as any)?.[ch] ?? []) as _Keyframe[]) {
            // molang 字符串值不参与（与 extractChannel 一致：跳过不可序列化帧）
            const raw = [k.get('x'), k.get('y'), k.get('z')];
            if (raw.some((v) => typeof v === 'string')) continue;
            kfParts.push(`${ch}:${k.time}:${raw.join(',')}:${k.interpolation}`);
          }
        }
      }
      const aid = applier.getAnimId(anim) ?? anim.uuid;
      out.set(`a:${aid}`, fnv1a(
        `a:${anim.name}:${anim.length}:${anim.loop}:${fnv1a(kfParts.join('|'))}`));
    }
  }
  return out;
}

export type IncrementalResult =
  | { ok: true; payload: SyncPayload; /** 推送成功后应保存的对象指纹表（下次增量 diff 基线）。 */ nextFps: Map<string, string> }
  | { ok: false; error: string };

/** 增量序列化（自动同步用）：对比上次成功推送的对象指纹表，只带变化对象。
 *  - prevFps 为空（首推/重载）→ 全量快照（不带 deleted，接收端按差集删除）
 *  - 增量 → 只含变化的 bones/cubes/animations + deleted（显式删除列表）
 *  - 手动按钮（serializeProject）仍走全量，本函数不参与 */
export function serializeIncremental(
  prevFps: Map<string, string>,
  domains?: Domain[],
): IncrementalResult {
  const all = serializeAll(domains);
  if ('error' in all) return { ok: false, error: all.error };
  const currFps = objectFingerprints();

  const payload: SyncPayload = {
    protocol: 'blockblend',
    version: 3,
    source: 'blockbench',
    scene_id: Project?.name ?? 'untitled',
    scale: 1.0,
    bones: all.bones,
    cubes: all.cubes,
    animations: all.animations,
  };

  if (prevFps.size === 0) {
    // 首推：全量（不带 deleted）
    return { ok: true, payload, nextFps: currFps };
  }

  const changed = (prefix: 'b' | 'c' | 'a', list: { id: string }[]) =>
    list.filter((x) => {
      const fp = currFps.get(`${prefix}:${x.id}`);
      const prev = prevFps.get(`${prefix}:${x.id}`);
      return fp !== undefined && fp !== prev;
    });

  payload.bones = changed('b', all.bones);
  payload.cubes = changed('c', all.cubes);
  payload.animations = changed('a', all.animations);
  // 上次有、当前没有的对象 → 显式删除
  const deleted: string[] = [];
  for (const key of prevFps.keys()) {
    if (!currFps.has(key)) deleted.push(key.slice(2));
  }
  payload.deleted = deleted;

  return { ok: true, payload, nextFps: currFps };
}

/** 当前全量序列化（bones/cubes/animations），serializeProject 与 serializeIncremental 共用。 */
function serializeAll(domains?: Domain[]):
  | { bones: BonePayload[]; cubes: CubePayload[]; animations: AnimationPayload[] }
  | { error: string } {
  if (typeof Format === 'undefined' || Format.id !== 'bedrock') {
    return { error: '当前项目格式不是 Bedrock，请在 Blockbench 切换到 Bedrock 格式' };
  }

  const bones: BonePayload[] = [
    { id: ROOT_ID, name: ROOT_ID, parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] },
  ];
  const cubes: CubePayload[] = [];

  // 递归遍历 outliner:group → bone,cube → mesh;locator/texture_mesh/null_object/mesh 跳过。
  // cube 若有 children 也以同 boneId 递归(防御)。
  const walk = (nodes: OutlinerNode[], parentBoneId: string) => {
    for (const node of nodes) {
      if (node.type === 'group') {
        const g = node as Group;
        const id = applier.getBoneId(g) ?? g.uuid;
        bones.push({
          id,
          name: g.name,
          parent: parentBoneId,
          pivot: [...g.origin] as [number, number, number],
          rotation: [...g.rotation] as [number, number, number],
        });
        if (g.children?.length) walk(g.children, id);
      } else if (node.type === 'cube') {
        const c = node as Cube;
        const id = applier.getCubeId(c) ?? c.uuid;
        const tex = resolveTexture(c.texture, c.faces);
        let uv: CubePayload['uv'] = null;
        if (tex) {
          uv = {};
          for (const dir of FACE_DIRS) {
            const face = c.faces?.[dir];
            // 只发启用面；无 faces 数据的面默认启用（保持旧行为）
            if (!face || face.enabled !== false) {
              uv[dir] = {
                uv: [...(face?.uv ?? [0, 0, 0, 0])] as [number, number, number, number],
                rotation: face?.rotation ?? 0,
              };
            }
          }
        }
        cubes.push({
          id,
          name: c.name,
          bone: parentBoneId,
          // inflate 烘焙进 origin/size 后恒发 0
          origin: [c.from[0] - c.inflate, c.from[1] - c.inflate, c.from[2] - c.inflate],
          size: [
            c.to[0] - c.from[0] + 2 * c.inflate,
            c.to[1] - c.from[1] + 2 * c.inflate,
            c.to[2] - c.from[2] + 2 * c.inflate,
          ],
          pivot: [...c.origin] as [number, number, number],
          rotation: [...c.rotation] as [number, number, number],
          inflate: 0,
          uv,
          texture: tex ? tex.name : null,
          texture_size: tex ? [tex.width, tex.height] : null,
        });
        if (c.children?.length) walk(c.children, parentBoneId);
      }
    }
  };
  walk(Outliner.root, ROOT_ID);

  const animations: AnimationPayload[] = [];
  // domains 裁剪：不含 'animation' 时跳过逐 keyframe 序列化（模型跟随场景只关心几何）
  if (domains === undefined || domains.includes('animation')) {
    for (const anim of AnimationItem.all) {
      const bonesByAnim: Record<string, BoneChannel> = {};
      for (const animatorId of Object.keys(anim.animators)) {
        const animator = anim.animators[animatorId];
        // 仅 BoneAnimator(有 getGroup)参与;EffectAnimator/NullObjectAnimator 等跳过
        if (typeof (animator as Partial<BoneAnimator>).getGroup !== 'function') continue;
        const group = (animator as BoneAnimator).getGroup();
        if (!group) continue;
        const boneId = applier.getBoneId(group) ?? group.uuid;
        bonesByAnim[boneId] = {
          rotation: extractChannel(animator.rotations),
          position: extractChannel(animator.position),
          scale: extractChannel(animator.scale),
        };
      }
      animations.push({
        id: applier.getAnimId(anim) ?? anim.uuid,
        name: anim.name,
        length: anim.length,
        loop: anim.loop === 'loop' ? 'loop' : 'once',
        fps: 24, // 仅供参考,Blender 端以本地 fps 换算帧号
        bones: bonesByAnim,
      });
    }
  }

  return { bones, cubes, animations };
}

export function serializeProject(domains?: Domain[]): SnapshotResult {
  const all = serializeAll(domains);
  if ('error' in all) return { ok: false, error: all.error };
  const payload: SyncPayload = {
    protocol: 'blockblend',
    version: 3,
    source: 'blockbench',
    scene_id: Project?.name ?? 'untitled',
    scale: 1.0, // 恒发 1.0,Blender 端用本地偏好 scale 换算
    bones: all.bones,
    cubes: all.cubes,
    animations: all.animations,
  };
  return { ok: true, payload };
}
