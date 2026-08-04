/// <reference types="blockbench-types" />
import { applier } from './applier.ts';
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, BoneChannel, KeyframePayload, Domain } from './types.ts';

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

export function serializeProject(domains?: Domain[]): SnapshotResult {
  if (typeof Format === 'undefined' || Format.id !== 'bedrock') {
    return { ok: false, error: '当前项目格式不是 Bedrock，请在 Blockbench 切换到 Bedrock 格式' };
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

  const payload: SyncPayload = {
    protocol: 'blockblend',
    version: 2,
    source: 'blockbench',
    scene_id: Project?.name ?? 'untitled',
    scale: 1.0, // 恒发 1.0,Blender 端用本地偏好 scale 换算
    bones,
    cubes,
    animations,
  };
  return { ok: true, payload };
}
