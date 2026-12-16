/// <reference types="blockbench-types" />
import { animationItems, handles } from './animation.ts';
import { applier } from './applier.ts';
import type { SyncPayload, BonePayload, CubePayload, PolyMeshPayload, AnimationPayload, BoneChannel, KeyframePayload, TexturePayload } from './types.ts';
import { fnv1a } from './diff.ts';
import { dbg, fmt, maxCubes } from './log.ts';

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

function meshPayload(m: Mesh, bone: string): PolyMeshPayload {
  const vertices: PolyMeshPayload['vertices'] = {};
  for (const [key, xyz] of Object.entries(m.vertices ?? {})) {
    vertices[key] = [...xyz] as [number, number, number];
  }
  const faces: PolyMeshPayload['faces'] = {};
  for (const [key, face] of Object.entries(m.faces ?? {})) {
    const rawVerts = typeof (face as unknown as { getSortedVertices?: () => string[] }).getSortedVertices === 'function'
      ? (face as unknown as { getSortedVertices: () => string[] }).getSortedVertices()
      : face.vertices;
    const orderedVerts = Array.isArray(rawVerts) && rawVerts.length ? [...rawVerts] : [...face.vertices];
    const uv: Record<string, [number, number]> = {};
    for (const v of orderedVerts) {
      if (face.uv?.[v]) uv[v] = [...face.uv[v]] as [number, number];
    }
    faces[key] = {
      vertices: orderedVerts,
      uv,
      texture: resolveTextureName(face.texture as Texture | string | false | null | undefined),
    };
  }
  const uvSize = textureUVSize(null) ?? [16, 16];
  return { id: applier.getMeshId(m) ?? m.uuid, name: m.name, bone,
    pivot: [...m.origin] as [number, number, number],
    rotation: [...m.rotation] as [number, number, number],
    vertices, faces,
    texture_size: uvSize,
    seams: { ...(m.seams ?? {}) }, shading: m.shading,
    visibility: m.visibility !== false };
}

// BB 工程坐标系是否居中（F2.6，2026-08-23）：Format.centered_grid。
// false（Java block/item）= 角点原点 0..16，BL 端导入需 X/Z −8 居中；
// true/未知（Bedrock/generic 等）= 对称 −8..8，不偏移。缺失按 true
//（旧端/未知格式保持现状，不引入偏移）。
function centeredGrid(): boolean {
  return (typeof Format !== 'undefined' ? (Format as any).centered_grid : true) !== false;
}

type FaceDir = typeof FACE_DIRS[number];

/** 解析 Blockbench UV 空间尺寸（归一化分母，对齐 Cube.updateUV / Project.getUVWidth）：
 *  HD 贴图（如 64×64 PNG 映射到 16×16 UV）或 flipbook 序列图时，face.uv 单位是
 *  UV 空间而非图片像素；优先取 Texture.getUVWidth/Height → per_texture_uv_size →
 *  Project.texture_width/height → 回退图片宽高（测试桩/缺省兼容）。 */
function textureUVSize(t: Texture | null | undefined): [number, number] | null {
  if (t) {
    const anyT = t as unknown as {
      getUVWidth?: () => number;
      getUVHeight?: () => number;
      uv_width?: number;
      uv_height?: number;
    };
    if (typeof anyT.getUVWidth === 'function' && typeof anyT.getUVHeight === 'function') {
      const w = Number(anyT.getUVWidth());
      const h = Number(anyT.getUVHeight());
      if (Number.isFinite(w) && w > 0 && Number.isFinite(h) && h > 0) return [w, h];
    }
    if (typeof Format !== 'undefined' && (Format as any)?.per_texture_uv_size
        && Number(anyT.uv_width) > 0 && Number(anyT.uv_height) > 0) {
      return [Number(anyT.uv_width), Number(anyT.uv_height)];
    }
  }
  if (typeof Project !== 'undefined' && Project) {
    const pw = Number((Project as any).texture_width);
    const ph = Number((Project as any).texture_height);
    if (Number.isFinite(pw) && pw > 0 && Number.isFinite(ph) && ph > 0) return [pw, ph];
  }
  if (t && Number(t.width) > 0 && Number(t.height) > 0) {
    return [Number(t.width), Number(t.height)];
  }
  return null;
}

// cube 主纹理 → 名字 + UV 空间尺寸（Blender 端 UV 归一化用）+ 图片像素尺寸（指纹用）。
// Cube.texture 可为 Texture 对象或 uuid 字符串；找不到返回 null。
// 兜底：cube 级无纹理时找第一个启用面的 face.texture（bbmodel 常把纹理
// 挂在 face 级）。
function resolveTexture(tex: Texture | string | false | null | undefined,
                        faces?: CubeFace[] | Record<string, CubeFace>) {
  if (!tex) {
    // face 级兜底：第一个带纹理的启用面
    for (const face of Object.values(faces ?? {})) {
      if (face && face.enabled !== false && face.texture !== null && face.texture) {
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
  const uvSize = textureUVSize(t);
  return {
    name: t.name,
    width: uvSize ? uvSize[0] : t.width,
    height: uvSize ? uvSize[1] : t.height,
    pixelWidth: t.width,
    pixelHeight: t.height,
  };
}

function resolveTextureName(tex: Texture | string | false | null | undefined): string | null {
  if (!tex) return null;
  if (typeof tex === 'string') {
    const t = (typeof Project !== 'undefined' ? (Project.textures ?? []) : []).find((x) => x.uuid === tex);
    return t?.name ?? tex;
  }
  return typeof tex.name === 'string' ? tex.name : null;
}

type SnapshotResult =
  | { ok: true; payload: SyncPayload }
  | { ok: false; error: string };

function mapInterpolation(interp: string): KeyframePayload['interpolation'] {
  switch (interp) {
    case 'linear': return 'linear';
    case 'step': return 'step';
    case 'catmullrom': return 'catmullrom';
    case 'bezier': return 'bezier';
    default: return 'linear';
  }
}

// 提取单个通道的 keyframe 序列;time 单位为秒(与 animation.length 一致)。
// S3（2026-09-06）：表达式帧不再跳过——任一轴是 Molang 表达式（exportMolang
// 返回非数字字符串）时整帧走 `expr` 原样载体，供 Blender 预览和回推。
// S2：2dp 关键帧（pre≠post）附 post。
// dp0 = pre（关键帧瞬时值，Blender scrub 对齐）；dp1 = post（段出值）。
function numericAxis(value: unknown): number | undefined {
  const numeric = typeof value === 'number' ? value
    : typeof value === 'string' && /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(value)
      ? Number(value) : NaN;
  return Number.isFinite(numeric) ? numeric : undefined;
}

function extractChannel(kfs: _Keyframe[]): KeyframePayload[] {
  const out: KeyframePayload[] = [];
  for (const kf of kfs ?? []) {
    const base: KeyframePayload = {
      time: kf.time,
      interpolation: mapInterpolation(kf.interpolation),
      ...handles(kf),
    };
    const read = (index: number) => {
      const x = kf.get('x', index);
      return kf.uniform === true && numericAxis(x) !== undefined
        ? [x, x, x]
        : [x, kf.get('y', index), kf.get('z', index)];
    };
    const raw = read(0);
    const [x, y, z] = raw.map(numericAxis);
    const post = (kf.data_points?.length ?? 1) > 1 ? read(1) : undefined;
    if (x === undefined || y === undefined || z === undefined ||
        post?.some(axis => numericAxis(axis) === undefined)) {
      base.expr = { x: raw[0], y: raw[1], z: raw[2] };
    } else {
      base.value = [x, y, z];
    }
    if (post && post.some((v, i) => String(v) !== String(raw[i]))) {
      base.post = post.map(v => numericAxis(v) ?? v) as KeyframePayload['post'];
    }
    out.push(base);
  }
  return out;
}

/** BB 内部 loop 三态直通（S2）：once/loop/hold；其它（旧工程脏值）→ once。 */
function mapLoop(loop: string): AnimationPayload['loop'] {
  return loop === 'loop' || loop === 'hold' ? loop : 'once';
}

function locators(group: Group): BonePayload['locators'] {
  const result: BonePayload['locators'] = [];
  for (const child of group.children ?? []) {
    if (child.type !== 'locator') continue;
    const loc = child as Locator & { position?: number[], from?: number[],
      origin?: number[], rotation?: number[], ignore_inherited_scale?: boolean };
    const pos = loc.position ?? loc.from ?? loc.origin;
    if (!pos) continue;
    result.push({ id: loc.uuid, name: loc.name, position: [...pos] as [number, number, number],
      rotation: [...(loc.rotation ?? [0, 0, 0])] as [number, number, number],
      ignore_inherited_scale: !!loc.ignore_inherited_scale });
  }
  return result;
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
          const transform = fnv1a(`${g.origin.join(',')}:${g.rotation.join(',')}:${parentBoneId}`);
          out.set(`b:${id}`, `${transform}:${fnv1a(`${g.name}:${g.visibility !== false}:${JSON.stringify(locators(g))}`)}`);
          if ((g as Group).children?.length) walk((g as Group).children, id);
        } else if (n.type === 'cube') {
          const c = n as Cube;
          const id = applier.getCubeId(c) ?? c.uuid;
          const stretch = (c.stretch ?? [1, 1, 1]).join(',');
          // UV 面与纹理进指纹：BB 改贴图/展开/面启用时增量 payload 必须带上
          //（否则 BL 端不重建 mesh，UV 永远旧）。texture 可为 Texture 对象或
          // uuid 字符串，统一取 uuid 参与签名（与 resolveTexture 路径无关）。
          // 纹理改名/改尺寸同样要进指纹：resolveTexture 解析出 name/width/
          // height 进 payload（BL 端材质名 + texture_size），uuid 不变但
          // name/尺寸变时若不进指纹，增量同步漏推 → BL 端材质名/尺寸不更新
          //（2026-08-07 修）。找不到纹理（uuid 无匹配）时回退 uuid 本身。
          const texRef = typeof (c as Cube & { texture?: string | Texture }).texture === 'string' ? (c as Cube & { texture?: string | Texture }).texture
            : ((c as Cube & { texture?: string | Texture }).texture && typeof (c as Cube & { texture?: string | Texture }).texture === 'object'
              ? String(((c as Cube & { texture?: string | Texture }).texture as Texture).uuid ?? '') : '');
          const texMeta = resolveTexture((c as Cube & { texture?: string | Texture }).texture, c.faces);
          const texSig = texMeta
            ? `${texMeta.name}:${texMeta.width}x${texMeta.height}:${texMeta.pixelWidth}x${texMeta.pixelHeight}`
            : (texRef ? `u:${texRef}` : '');
          const facesSig = FACE_DIRS.map((dir) => {
            const f = (c.faces as any)?.[dir];
            if (!f) return '';
            const texUuid = f.texture === null ? 'null'
              : (typeof f.texture === 'string' ? f.texture
                : (f.texture && typeof f.texture === 'object'
                  ? String((f.texture as Texture).uuid ?? '') : ''));
            return `${dir}:${f.enabled !== false && f.texture !== null}:${(f.uv ?? []).join(',')}:${f.rotation ?? 0}:${texUuid}`;
          }).join('|');
          // visibility 进指纹：只在 BB 里点了眼睛时几何毫无变化，不进指纹
          // 就检测不到「有变化」，增量同步直接漏推（与 BL 端 _uv_sig 对称）。
          out.set(`c:${id}`, fnv1a(
            `c:${c.name}:${c.from.join(',')}:${c.to.join(',')}:${c.origin.join(',')}:${c.rotation.join(',')}:${c.inflate}:${stretch}:${texSig}:${facesSig}:${c.visibility !== false}:${(c as Cube).mirror_uv === true}:${parentBoneId}`));
          if ((c as Cube).children?.length) walk((c as Cube).children ?? [], parentBoneId);
        } else if (n.type === 'mesh') {
          const m = n as Mesh;
          const p = meshPayload(m, parentBoneId);
          out.set(`m:${p.id}`, fnv1a(JSON.stringify(p)));
        }
      }
    };
    walk(Outliner.root, ROOT_ID);
  }
  if (typeof AnimationItem !== 'undefined') {
    for (const anim of animationItems()) {
      const kfParts: string[] = [];
      for (const id of Object.keys(anim.animators ?? {})) {
        const at = anim.animators[id] as Partial<BoneAnimator>;
        if (typeof at.getGroup !== 'function') continue;
        for (const ch of ['rotation', 'position', 'scale'] as const) {
          for (const k of ((at as any)?.[ch] ?? []) as _Keyframe[]) {
            // S3（2026-09-06）：与 extractChannel 对齐——表达式帧也入指纹
            // （原样字符串），2dp 附 post 段，防指纹与 payload 内容错位。
            const raw0 = [k.get('x', 0), k.get('y', 0), k.get('z', 0)];
            const has2 = (k.data_points?.length ?? 1) > 1;
            const raw1 = has2 ? [k.get('x', 1), k.get('y', 1), k.get('z', 1)] : [];
            kfParts.push(`${id}:${ch}:${k.time}:${raw0.join(',')}`
              + (has2 ? `|p:${raw1.join(',')}` : '')
              + `:${k.interpolation}:${k.uniform === true}:${JSON.stringify(handles(k))}`);
          }
        }
      }
      const aid = applier.getAnimId(anim) ?? anim.uuid;
      out.set(`a:${aid}`, fnv1a(
        `a:${anim.name}:${anim.length}:${anim.loop}:${JSON.stringify([anim.anim_time_update, anim.blend_weight, anim.start_delay, anim.loop_delay])}:${fnv1a(kfParts.join('|'))}`));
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
// 纹理位图（BB→BL，2026-08-18）：把 Project.textures 的位图数据（PNG base64）
// 放进 payload.textures，BL 端据此创建 Blender image 赋给材质节点——否则
// 同步过来的模型材质只有名字没有贴图，用户还得手动指定。canvas 是 4.9+ 的
// 主数据源，toDataURL 拿 PNG；位图源（desktop 路径）data: 开头直接用。
export function serializeTextures(onlyNames?: Set<string>): TexturePayload[] {
  if (typeof Project === 'undefined' || !Array.isArray(Project.textures)) {
    return [];
  }
  const out: TexturePayload[] = [];
  for (const t of Project.textures) {
    if (!t || (onlyNames && !onlyNames.has(t.name))) continue;
    let src = '';
    try {
      const canvas = (t as any).canvas;
      if (canvas && typeof canvas.toDataURL === 'function') {
        src = canvas.toDataURL('image/png') ?? '';
      }
    } catch { /* 忽略画布异常 */ }
    if (!src && typeof (t as any).source === 'string'
        && (t as any).source.startsWith('data:')) {
      src = (t as any).source;
    }
    if (!src) continue; // 拿不到位图（纯路径/异常）→ 不带，BL 端用户手动指定
    const side = (t as {render_sides?: string}).render_sides;
    const render_sides = side === 'front' || side === 'double' ? side : 'auto';
    out.push({
      name: t.name,
      width: t.width,
      height: t.height,
      source: src,
      render_sides,
      fingerprint: fnv1a(render_sides + ':' + src),
    });
  }
  return out;
}

export function serializeIncremental(
  prevFps: Map<string, string>,
  event = false,
): IncrementalResult {
  const currFps = objectFingerprints();

  // 首推（空表）→ 全量：先全量序列化（含 bb_root），不带 deleted
  if (!event && prevFps.size === 0) {
    const all = serializeAll();
    if ('error' in all) return { ok: false, error: all.error };
    const payload: SyncPayload = {
      protocol: 'blockblend',
      version: all.meshes.length ? 4 : 3,
      source: 'blockbench',
      scene_id: Project?.name ?? 'untitled',
      scale: 1.0,
      bones: all.bones,
      cubes: all.cubes,
      meshes: all.meshes,
      animations: all.animations,
      textures: serializeTextures(),
      centered_grid: centeredGrid(),
    };
    return { ok: true, payload, nextFps: currFps };
  }

  // 增量：先 diff 指纹找出变化 id 集，再只序列化这些对象——
  // 旧实现每次推送都 serializeAll() 全量序列化（含全部动画 keyframe
  // 提取），大工程每次编辑都白做全量活，改一处动全身。
  const changedBones = new Set<string>();
  const changedCubes = new Set<string>();
  const changedMeshes = new Set<string>();
  const changedAnims = new Set<string>();
  const deleted: string[] = [];
  for (const [key, fp] of currFps) {
    if (fp !== prevFps.get(key)) {
      const prefix = key[0];
      const id = key.slice(2);
      if (prefix === 'b') changedBones.add(id);
      else if (prefix === 'c') changedCubes.add(id);
      else if (prefix === 'm') changedMeshes.add(id);
      else if (prefix === 'a') changedAnims.add(id);
    }
  }
  for (const key of prevFps.keys()) {
    if (!currFps.has(key)) deleted.push(key.slice(2));
  }

  // 父链必须进 payload：变化对象的父 bone（及祖先）即使未变化也要带上，
  // 否则 BL 端 parenting 找不到父 → 把对象摘挂到根（层级丢失 + location
  // 错当世界坐标，既有 bug，2026-08-07 修）。bone 未变化时 BL 端 upsert
  // 幂等跳过写入，仅作为层级锚点。
  const parentOf = new Map<string, string>();
  const collectParents = (nodes: OutlinerNode[], parentBoneId: string) => {
    for (const n of nodes ?? []) {
      if (n.type === 'group') {
        const g = n as Group;
        parentOf.set(applier.getBoneId(g) ?? g.uuid, parentBoneId);
        if (g.children?.length) collectParents(g.children, applier.getBoneId(g) ?? g.uuid);
      } else if (n.type === 'cube') {
        const c = n as Cube;
        parentOf.set(applier.getCubeId(c) ?? c.uuid, parentBoneId);
        if (c.children?.length) collectParents(c.children, parentBoneId);
      } else if (n.type === 'mesh') {
        const m = n as Mesh;
        parentOf.set(applier.getMeshId(m) ?? m.uuid, parentBoneId);
      }
    }
  };
  if (typeof Outliner !== 'undefined' && Array.isArray(Outliner.root)) {
    collectParents(Outliner.root, ROOT_ID);
  }
  if (event) {
    // Moving a group's pivot can leave its children's model coordinates
    // unchanged. Send those coordinates so Blender can recompute local offsets.
    const affected = new Set([...changedBones].filter(id =>
      currFps.get(`b:${id}`)?.split(':')[0] !== prevFps.get(`b:${id}`)?.split(':')[0]));
    for (const [id, parent] of parentOf) {
      if (!affected.has(parent)) continue;
      if (currFps.has(`b:${id}`)) {
        changedBones.add(id);
        affected.add(id);
      } else if (currFps.has(`c:${id}`)) {
        changedCubes.add(id);
      } else if (currFps.has(`m:${id}`)) {
        changedMeshes.add(id);
      }
    }
  }
  const expandedBones = new Set(changedBones);
  const expandAncestors = (id: string) => {
    let cur = parentOf.get(id);
    while (cur && cur !== ROOT_ID) {
      expandedBones.add(cur);
      cur = parentOf.get(cur);
    }
  };
  if (!event) {
    for (const id of changedBones) expandAncestors(id);
    for (const id of changedCubes) expandAncestors(id);
    for (const id of changedMeshes) expandAncestors(id);
  }

  const all = serializeAll({
    bones: expandedBones,
    cubes: changedCubes,
    meshes: changedMeshes,
    anims: changedAnims,
  });
  if ('error' in all) return { ok: false, error: all.error };

  const payload: SyncPayload = {
    protocol: 'blockblend',
    version: all.meshes.length || [...prevFps.keys()].some(k => k.startsWith('m:')) ? 4 : 3,
    source: 'blockbench',
    scene_id: Project?.name ?? 'untitled',
    scale: 1.0,
    bones: all.bones,
    cubes: all.cubes,
    meshes: all.meshes,
    animations: all.animations,
    ...(!event && { textures: serializeTextures() }),
    deleted,
    centered_grid: centeredGrid(),
  };

  return { ok: true, payload, nextFps: currFps };
}

/** 当前序列化（bones/cubes/animations），serializeProject 与 serializeIncremental 共用。
 *
 * filter（增量模式）：只序列化指纹 diff 出的变化 id 集——旧实现每次编辑都
 * 全量序列化（含全部动画 keyframe 提取），大工程改一处动全身。过滤后
 * bb_root 合成根不进 payload（增量语义：bone 无变化即空数组，BL 端
 * 增量不依赖 bb_root 存在），调试限制（max_cubes）只约束全量对齐，
 * 增量变化对象必须完整发送（否则永远不同步）。
 */
function serializeAll(filter?: {
  bones: Set<string>; cubes: Set<string>; meshes: Set<string>; anims: Set<string>;
}):
  | { bones: BonePayload[]; cubes: CubePayload[]; meshes: PolyMeshPayload[]; animations: AnimationPayload[] }
  | { error: string } {
  // 2026-08-16：不再要求 Format.id==='bedrock'。序列化只遍历 outliner 的
  // group/cube 节点（通用 Blockbench 属性），与格式无关——用户在非 Bedrock
  // 工程（Generic 等）里打开模型也触发 BB→BL 导入，无需先切格式。仅要求
  // Outliner 就绪（有可遍历的 root 数组）。applier（BL→BB）方向同样已放宽
  // （bfcf329：apply 用通用 outliner API，非 Bedrock 工程也能连接）。
  if (typeof Outliner === 'undefined' || !Array.isArray(Outliner.root)) {
    return { error: 'Blockbench 工程未就绪（Outliner 不可用），请打开/新建一个工程后再同步' };
  }

  const bones: BonePayload[] = [];
  const meshes: PolyMeshPayload[] = [];
  if (!filter) {
    // 全量模式：合成根恒在（BB 端 rootGroup 引用）
    bones.push({ id: ROOT_ID, name: ROOT_ID, parent: null, pivot: [0, 0, 0], rotation: [0, 0, 0] });
  }
  const cubes: CubePayload[] = [];

  // Locator changes travel with their owner, including removal of the last child.
  // cube 若有 children 也以同 boneId 递归(防御)。
  // 调试限制：只序列化前 N 个 cube（bones 保留全部，父链完整）。
  // 仅影响本次 payload 内容；接收端配合跳过差集删除（见 applier/importer）。
  const limitCubes = filter ? null : maxCubes();
  let cubeCount = 0;
  const walk = (nodes: OutlinerNode[], parentBoneId: string) => {
    for (const node of nodes) {
      if (node.type === 'group') {
        const g = node as Group;
        const id = applier.getBoneId(g) ?? g.uuid;
        // 过滤模式只发变化的 bone；children 仍需递归（子可能变化）
        if (!filter || filter.bones.has(id)) {
          bones.push({
            id,
            name: g.name,
            visibility: g.visibility !== false,
            locators: locators(g),
            parent: parentBoneId,
            pivot: [...g.origin] as [number, number, number],
            rotation: [...g.rotation] as [number, number, number],
          });
          dbg(`[BB→BL] bone ${g.name}(${id}) pivot=${fmt(g.origin)} rot=${fmt(g.rotation)} parent=${parentBoneId}`);
        }
        if (g.children?.length) walk(g.children, id);
      } else if (node.type === 'cube') {
        const c = node as Cube;
        const id = applier.getCubeId(c) ?? c.uuid;
        if (filter && !filter.cubes.has(id)) {
          if (c.children?.length) walk(c.children, parentBoneId);
          continue;
        }
        if (limitCubes !== null && cubeCount >= limitCubes) {
          dbg(`[BB→BL] 调试限制：只同步前 ${limitCubes} 个 cube，跳过 ${c.name}`);
          // cube 的 children 仍递归（防御），父链不受影响
          if (c.children?.length) walk(c.children, parentBoneId);
          continue;
        }
        cubeCount++;
        const tex = resolveTexture((c as Cube & { texture?: string | Texture }).texture, c.faces);
        let uv: CubePayload['uv'] = null;
        // 六面 UV 与纹理解耦：无论有无纹理都发启用面的显式 UV——与 .bbmodel
        // 路径一致（bbmodel 文件显式存 face.uv，无纹理 cube 也带 UV；loader
        // payload_to_geometry 与 _bbmodel_to_geometry 同构消费）。退化矩形
        //（uv 全 0 / 未展开）跳过 → jsonimport 用默认 box UV 兜底（与
        // loader 的零尺寸矩形跳过对齐）。纹理只影响 texture/texture_size
        // 字段（BL 端材质名 + UV 归一化）。
        for (const dir of FACE_DIRS) {
          const face = c.faces?.[dir];
          // 只发启用面：Blockbench 用 enabled===false 或 texture===null 表示剔除面
          if (!face || (face.enabled !== false && face.texture !== null)) {
            const fuv = (face?.uv ?? [0, 0, 0, 0]) as [number, number, number, number];
            if (fuv[0] !== fuv[2] || fuv[1] !== fuv[3]) {
              const faceTexture = resolveTextureName(
                face?.texture as Texture | string | false | null | undefined);
              (uv ??= {})[dir] = {
                uv: [...fuv] as [number, number, number, number],
                rotation: face?.rotation ?? 0,
                ...(faceTexture ? { texture: faceTexture } : {}),
              };
            }
          }
        }
        // 与 Blockbench 源码 adjustFromAndToForInflateAndStretch（cube.js）
        // 一致：显示盒 = center ± (halfSize + inflate)·stretch。
        // stretch 恒 1 时退化为 [from−inflate, to+inflate]；
        // stretch ≠ 1（高级属性）时只有这条通用公式正确。
        const stretch = c.stretch ?? [1, 1, 1];
        const half: [number, number, number] = [
          (c.to[0] - c.from[0]) / 2,
          (c.to[1] - c.from[1]) / 2,
          (c.to[2] - c.from[2]) / 2,
        ];
        const center: [number, number, number] = [
          c.from[0] + half[0],
          c.from[1] + half[1],
          c.from[2] + half[2],
        ];
        const gorigin: [number, number, number] = [
          center[0] - (half[0] + c.inflate) * stretch[0],
          center[1] - (half[1] + c.inflate) * stretch[1],
          center[2] - (half[2] + c.inflate) * stretch[2],
        ];
        const gsize: [number, number, number] = [
          2 * (half[0] + c.inflate) * stretch[0],
          2 * (half[1] + c.inflate) * stretch[1],
          2 * (half[2] + c.inflate) * stretch[2],
        ];
        cubes.push({
          id,
          name: c.name,
          bone: parentBoneId,
          // inflate 烘焙进 origin/size 后恒发 0
          origin: gorigin,
          size: gsize,
          pivot: [...c.origin] as [number, number, number],
          rotation: [...c.rotation] as [number, number, number],
          inflate: 0,
          // BB cube.mirror_uv（水平镜像 UV）→ jsonimport CubePolygons/build
          // + default_uv_for 的 mirror 参数（与 .bbmodel mirror_uv 同源）
          mirror: (c as Cube).mirror_uv === true,
          uv,
          texture: tex ? tex.name : null,
          texture_size: tex ? [tex.width, tex.height] : null,
          // BB 大纲的眼睛 → BL 端对象隐藏（两端都是「藏起来」的原生开关）
          visibility: c.visibility !== false,
        });
        dbg(`[BB→BL] cube ${c.name}(${id}) origin=${fmt(gorigin)} size=${fmt(gsize)} pivot=${fmt(c.origin)} rot=${fmt(c.rotation)} bone=${parentBoneId}`);
        if (c.children?.length) walk(c.children, parentBoneId);
      } else if (node.type === 'mesh') {
        const m = node as Mesh;
        const id = applier.getMeshId(m) ?? m.uuid;
        if (!filter || filter.meshes.has(id)) meshes.push(meshPayload(m, parentBoneId));
      }
    }
  };
  walk(Outliner.root, ROOT_ID);

  const animations: AnimationPayload[] = [];
  for (const anim of animationItems()) {
    const aid = applier.getAnimId(anim) ?? anim.uuid;
    if (filter && !filter.anims.has(aid)) continue;
    const bonesByAnim: Record<string, BoneChannel> = {};
    for (const animatorId of Object.keys(anim.animators)) {
      const animator = anim.animators[animatorId];
      // 仅 BoneAnimator(有 getGroup)参与;EffectAnimator/NullObjectAnimator 等跳过
      if (typeof (animator as Partial<BoneAnimator>).getGroup !== 'function') continue;
      const group = (animator as BoneAnimator).getGroup();
      if (!group) continue;
      const boneId = applier.getBoneId(group) ?? group.uuid;
      bonesByAnim[boneId] = {
        rotation: extractChannel(animator.rotation),
        position: extractChannel(animator.position),
        scale: extractChannel(animator.scale),
      };
    }
    // S2：loop 三态直通（BB 内部 once/loop/hold）。
    // S3：动画级 Molang 字段非空才发（anim_time_update/blend_weight/
    // start_delay/loop_delay），BL 存注册表 entry 原样回推。
    animations.push({
      id: applier.getAnimId(anim) ?? anim.uuid,
      name: anim.name,
      length: anim.length,
      loop: mapLoop(anim.loop),
      fps: Number((anim as unknown as { snapping?: number }).snapping) > 0
        ? Number((anim as unknown as { snapping: number }).snapping)
        : 24,
      ...(anim.anim_time_update ? { anim_time_update: anim.anim_time_update } : {}),
      ...(anim.blend_weight ? { blend_weight: anim.blend_weight } : {}),
      ...(anim.start_delay ? { start_delay: anim.start_delay } : {}),
      ...(anim.loop_delay ? { loop_delay: anim.loop_delay } : {}),
      bones: bonesByAnim,
    });
  }

  return { bones, cubes, meshes, animations };
}

export function serializeProject(): SnapshotResult {
  const selected = typeof Animation === 'undefined' ? undefined
    : (Animation as unknown as { selected?: _Animation }).selected;
  const all = serializeAll();
  if ('error' in all) return { ok: false, error: all.error };
  const binding = applier.getProjectInfo();
  const payload: SyncPayload = {
    protocol: 'blockblend',
    version: all.meshes.length ? 4 : 3,
    source: 'blockbench',
    scene_id: Project?.name ?? 'untitled',
    ...(binding.project_id ? { project_id: binding.project_id } : {}),
    ...(binding.project_name ? { project_name: binding.project_name } : {}),
    session_id: binding.session_id,
    revision: binding.revision,
    scale: 1.0, // 恒发 1.0,Blender 端用本地偏好 scale 换算
    bones: all.bones,
    cubes: all.cubes,
    meshes: all.meshes,
    animations: all.animations,
    textures: serializeTextures(),
    centered_grid: centeredGrid(),
    active_animation_id: selected ? (applier.getAnimId(selected) ?? selected.uuid) : null,
    playing_animation_ids: animationItems().filter(a => a.playing)
      .map(a => applier.getAnimId(a) ?? a.uuid),
    timeline_time: typeof Timeline !== 'undefined' ? Number(Timeline.time || 0) : 0,
    molang_variables: String((Project as { variable_placeholders?: unknown })?.variable_placeholders ?? ''),
  };
  return { ok: true, payload };
}
