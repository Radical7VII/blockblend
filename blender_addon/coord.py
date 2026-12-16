"""坐标转换纯函数：Blender 坐标 ↔ Blockbench/Bedrock 坐标。

坐标映射（用户决策 2026-08-04：切回翻 X，追求 Blender/Blockbench 预览一致）：
- 位置/向量：`[-x, z, y]`（X 翻号 + swap），保定向（行列式 +1）
- 旋转：Blender 分量 = `(-rad(rx), rad(rz), rad(ry))`，rotation_mode='XZY'
  （即正向 `[-deg(bx), deg(bz), deg(by)]`）
- 尺寸：`[x, z, y]` swap 不翻号（长度无方向）

2026-08-01 曾改为 mcblend 语义（`[x,z,y]` 不翻号 + 旋转翻 Y）以与 mcblend
导出算法同步，但其 swap 是镜像变换（行列式 −1），在 Blockbench 里模型
左右颠倒（绕垂直轴旋转方向相反）。2026-08-04 用户实测确认后切回翻 X。

Blender 单位换算：BB 像素 → Blender 米 = 除 scale（Blender 偏好换算系数，
默认 16，1m = 16px）。正向（Blender → BB）为反向的精确对合，round-trip 恒等。
"""
import hashlib
import json
import math
from typing import Dict, Sequence, List

Vec3 = Sequence[float]


# ── 正向映射（Blender → Blockbench）────────────────────────────────


def to_bb_vec(v: Vec3) -> List[float]:
    """方向/位置向量 Blender → Blockbench：[-x, z, y]（X 翻号 + swap）。

    X 翻号补偿 swap 的旋向反转（行列式 +1，保定向），Blender 与
    Blockbench 预览方向一致（用户决策 2026-08-04）。
    """
    return [-float(v[0]), float(v[2]), float(v[1])]


def pivot_from_translation(t: Vec3, scale: float = 1.0) -> List[float]:
    """对象世界位置 → Blockbench pivot。

    先做轴映射 [-x, z, y]，再乘 scale（Blender 米 → BB 像素，1m=16px）。
    scale=1.0 时等价于纯 to_bb_vec。
    """
    s = float(scale)
    v = to_bb_vec(t)
    return [v[i] * s for i in range(3)]


def rotation_from_blender_euler(euler_xyz: Vec3) -> List[float]:
    """Blender 世界旋转（XYZ 轴欧拉弧度）→ Blockbench 旋转角度 [rx, ry, rz]。

    用户决策 2026-08-04（切回翻 X）：BB = [-deg(X), deg(Z), deg(Y)]。
    与位置映射 [-x,z,y] 同为保定向（行列式 +1），预览方向一致。
    """
    bx, by, bz = float(euler_xyz[0]), float(euler_xyz[1]), float(euler_xyz[2])
    deg = math.degrees
    # + 0.0 规整 -0.0 → 0.0
    return [-deg(bx) + 0.0, deg(bz) + 0.0, deg(by) + 0.0]


def cube_size_from_dims(dims: Vec3, scale: float) -> List[float]:
    """Blender 对象 dimensions [dx,dy,dz] → BB cube size。

    size 是长度（非负），只 swap 不翻号：[dx, dz, dy]，再乘 scale。
    """
    s = float(scale)
    return [float(dims[0]) * s, float(dims[2]) * s, float(dims[1]) * s]


def cube_origin_from_pivot_size(pivot: Vec3, size: Vec3) -> List[float]:
    """BB cube 最小角点 = pivot - size/2（仅当 pivot 在盒子中心时正确）。

    保留作 bound_box 反推不可用时的回退（离线测试/异常对象）。
    """
    return [pivot[i] - size[i] / 2.0 for i in range(3)]


def cube_origin_from_bbox(bbox_bl: Sequence[Sequence[float]],
                          pivot: Vec3, scale: float = 1.0,
                          obj_scale: Vec3 = (1.0, 1.0, 1.0),
                          mirror: Sequence[float] | None = None) -> List[float]:
    """BB cube 最小角点（模型坐标）从 Blender bound_box 反推。

    Blender 端 mesh 顶点 = 角点 − pivot（对象空间，obj 原点在 pivot 处），
    因此 bound_box（对象空间 8 角）直接编码角点相对 pivot 的偏移。
    反推：8 顶点全映射回 BB 方向后逐轴取 min（不能先取 BL 最小角再映射——
    to_bb_vec 翻 X，BL 最小角不是 BB 最小角），origin = pivot + min·scale。

    与 cube_origin_from_pivot_size 的区别：pivot 不在盒子中心（BB 允许任意
    拖动 pivot）时，pivot−size/2 会改写角点 → 双向同步乒乓（round-trip
    不收敛）。bound_box 反推无损还原实际角点。

    obj_scale = 物体世界缩放（`matrix_world.to_scale()`）。**必须传**：
    `bound_box` 是局部空间原始网格角点，**不含物体缩放**，而 size 走的
    `obj.dimensions` **含**缩放（= bound_box 尺寸 × 世界缩放）。只缩 size
    不缩角点 → 用 S 缩放物体后盒子尺寸对、最小角不动，BB 里整体偏移
    （缩放 2 倍偏 +half，0.5 倍偏 −half；2026-08-13 修）。
    带符号相乘后再取 min：负缩放（镜像）下仍能取到真实最小角。

    mirror（2026-08-18）：镜像 cube（size 负轴）的 from 角在**最大**端——
    负 size 盒子的起始角是 8 角中该轴 max 的那一角。逐轴按符号选
    （mirror<0 → max，否则 min）。非镜像（mirror 缺省/全 +1）退化为全 min。
    """
    sx, sy, sz = (float(obj_scale[0]), float(obj_scale[1]), float(obj_scale[2]))
    mir = (1.0, 1.0, 1.0) if mirror is None else tuple(float(x) for x in mirror)
    rel = [to_bb_vec((v[0] * sx, v[1] * sy, v[2] * sz)) for v in bbox_bl]
    mn = []
    for i in range(3):
        vals = [float(p[i]) for p in rel]
        mn.append(max(vals) if mir[i] < 0 else min(vals))
    s = float(scale)
    return [float(pivot[i]) + mn[i] * s for i in range(3)]


def rotation_delta_near(pose_deg: Vec3, rest_deg: Vec3) -> List[float]:
    """动画 keyframe 旋转相对 rest pose 的差值(度),就近消除 ±360° 缠绕。

    对每个轴 d = pose − rest，把 d 规范到 [−180, 180)（±180 等价取 −180）。
    输入为已套 [x,z,y] 映射、已转度数的 BB 空间旋转。
    """
    out: List[float] = []
    for i in range(3):
        d = float(pose_deg[i]) - float(rest_deg[i])
        # Python 对正除数取模恒返回 [0, 360),故结果落在 [−180, 180)
        d = (d + 180.0) % 360.0 - 180.0
        if abs(d) < 1e-9:
            d = 0.0
        out.append(d)
    return out


# ── 反向映射（Blockbench → Blender）────────────────────────────────
# 以下函数与上方 forward 互为对合（单位换算除外）：同轴映射 + 乘/除 scale，
# round-trip 恒等。反向坐标契约（BB 像素 → Blender 米，scale = Blender 偏好
# 换算系数，默认 16）：
#   位置/向量: bl = [-x, z, y] / scale      （to_bb_vec 的对合 + 除 scale）
#   旋转: bl = (-rad(rx), rad(rz), rad(ry))，对象 rotation_mode 设 'XZY'
#   尺寸: bl = (x, z, y) / scale（不翻号）


def to_bl_vec(v: Vec3, scale: float = 1.0) -> List[float]:
    """Blockbench 位置/向量 → Blender：[-x, z, y]（X 翻号 + swap），各分量再除 scale。

    与 forward（to_bb_vec）互为对合，round-trip 恒等。
    """
    s = float(scale)
    return [-float(v[0]) / s, float(v[2]) / s, float(v[1]) / s]


def rotation_to_blender_euler(deg_xyz: Vec3) -> List[float]:
    """Blockbench 旋转（度）→ Blender 欧拉（弧度，rotation_mode='XZY'）。

    用户决策 2026-08-04（切回翻 X）：Blender 分量 [X, Y, Z] = (-rad(rx),
    rad(rz), rad(ry))。与 forward 互为对合。
    """
    rad = math.radians
    return [
        -rad(float(deg_xyz[0])) + 0.0,
        rad(float(deg_xyz[2])) + 0.0,
        rad(float(deg_xyz[1])) + 0.0,
    ]


def dims_from_bb_size(size_bb: Vec3, scale: float) -> List[float]:
    """BB cube size（像素）→ Blender 尺寸（米）：swap 不翻号，各除 scale。"""
    s = float(scale)
    return [float(size_bb[0]) / s, float(size_bb[2]) / s, float(size_bb[1]) / s]


# ── cube 面 / UV 映射（正反向共用的唯一事实源）──────────────────────
#
# 这些表原本只在 importer.py 里（反向 BB→BL 建网格用）。正向 BL→BB 要提取
# UV 时必须是它的**严格逆**，两份表各自维护迟早会漂。放在 coord（纯函数、
# 无 bpy）后：importer 与 serializer 同源，且可离线单测 round-trip 恒等。

# Bedrock/BB 六面名。BB 语义：north=-Z, south=+Z, east=+X, west=-X,
# up=+Y, down=-Y（Minecraft 约定）。
FACE_SIDES_MESH = ('north', 'south', 'down', 'up', 'west', 'east')

# cube 网格拓扑：顶点索引 i 的位编码 = BB 轴的哪一端
#   bit0 → BB X（0=origin 侧, 1=origin+size 侧），bit1 → BB Y，bit2 → BB Z
# 与 importer._rebuild_mesh_legacy 的 all_faces 逐项对应。
CUBE_MESH_FACES = ((0, 1, 3, 2), (5, 7, 6, 4), (0, 4, 5, 1),
                   (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))

# 每面 4 个 loop（按 CUBE_MESH_FACES 的顶点顺序）各取 UV 矩形的哪个角。
# 角索引 (u_idx, v_idx)：u_idx 0/1 → 矩形左/右；v_idx 0/1 → 顶/底（BB 纹理
# 坐标左上原点、v 向下）。推导自 Blockbench CubeFace.UVToLocal（渲染权威，
# 与 mcblend 的 MC_MAPPING_UV_ORDERS 交叉验证一致）。
FACE_UV_CORNERS = {
    'north': ((1, 1), (0, 1), (0, 0), (1, 0)),
    'south': ((1, 1), (1, 0), (0, 0), (0, 1)),
    'east': ((1, 1), (0, 1), (0, 0), (1, 0)),
    'west': ((0, 1), (0, 0), (1, 0), (1, 1)),
    'up': ((0, 0), (1, 0), (1, 1), (0, 1)),
    'down': ((0, 1), (0, 0), (1, 0), (1, 1)),
}

# Blender 局部轴 → BB 面名。由 to_bb_vec（[-x, z, y]）推出：
#   BL +X → BB -X = west      BL -X → BB +X = east
#   BL +Y → BB +Z = south     BL -Y → BB -Z = north
#   BL +Z → BB +Y = up        BL -Z → BB -Y = down
# 正向识别面用：用户自建的 Blender cube 面序/环序任意，只能靠法线定位，
# 不能像反向那样依赖 CUBE_MESH_FACES 的固定索引。
BL_AXIS_TO_FACE = {
    (0, 1): 'west', (0, -1): 'east',
    (1, 1): 'south', (1, -1): 'north',
    (2, 1): 'up', (2, -1): 'down',
}


def rot_uv_corner(corner, quarter_turns: int):
    """3D corner -> UV corner for Blockbench ``face.rotation`` (clockwise on 3D face).

    Blockbench ``CubeFace.UVToLocal`` maps UV -> 3D via ``[lx, ly] = [1 - ly, lx]``
    per 90° step (so ``uv_c_sw`` (0,1) lands at 3D TL (0,0) at 90°). The inverse
    3D -> UV mapping is ``(a, b) -> (b, 1 - a)``.
    """
    a, b = corner
    for _ in range(int(quarter_turns) % 4):
        a, b = b, 1 - a
    return a, b


def face_corner_uv_map() -> Dict[str, Dict[tuple, tuple]]:
    """{面名: {顶点 BB 位编码 (bx,by,bz): (u_idx, v_idx)}}。

    由 FACE_SIDES_MESH / CUBE_MESH_FACES / FACE_UV_CORNERS 三张表推导而非
    手写：正向按几何位置定位角点（自建网格的环序任意），需要「BB 空间的哪个
    角 → UV 矩形的哪个角」，而反向的表是按 loop 序号索引的。派生保证两个
    方向永远同源，改一处即同步。
    """
    out: Dict[str, Dict[tuple, tuple]] = {}
    for idx, side in enumerate(FACE_SIDES_MESH):
        table: Dict[tuple, tuple] = {}
        for off, vi in enumerate(CUBE_MESH_FACES[idx]):
            bits = (vi & 1, (vi >> 1) & 1, (vi >> 2) & 1)
            table[bits] = FACE_UV_CORNERS[side][off]
        out[side] = table
    return out


def face_from_local_normal(normal: Vec3) -> str:
    """Blender 局部法线 → BB 面名（取绝对值最大的轴）。

    盒子六面的法线严格沿 ±X/±Y/±Z；非盒子网格会落到最接近的轴（调用方
    自行判断是否可信）。全零法线（退化面）→ 'north' 兜底不抛。
    """
    n = [float(normal[0]), float(normal[1]), float(normal[2])]
    axis = max(range(3), key=lambda i: abs(n[i]))
    if abs(n[axis]) == 0.0:
        return 'north'
    return BL_AXIS_TO_FACE[(axis, 1 if n[axis] > 0 else -1)]


def bl_uv_to_bb(u: float, v: float, tex_w: float, tex_h: float) -> tuple:
    """Blender UV（0..1，v 向上）→ BB 纹理像素坐标（v 向下）。

    反向 importer 写的是 `(u/w, 1 - v/h)`，这里是它的逆。
    """
    return (float(u) * float(tex_w), (1.0 - float(v)) * float(tex_h))


def solve_face_uv(side: str, corners: Sequence[tuple],
                  tol: float = 1e-4):
    """从一个面的 4 个角求 BB UV 矩形与 face.rotation。

    corners: [(bits, (u_px, v_px)), ...]，bits = 顶点的 BB 位编码 (bx,by,bz)，
    (u_px, v_px) = 该角的 BB 像素 UV（已由 bl_uv_to_bb 换算）。

    返回 (rect, rotation)：rect = [u0, v0, u1, v1]，rotation ∈ {0,90,180,270}。
    解不出（UV 非轴对齐矩形，例如用户在 UV 编辑器里任意旋转/扭曲了岛）时
    返回 (包围矩形, 0) —— 视觉上仍是最接近的近似，不抛异常打断整次同步。

    做法：对 4 种 rotation 候选，用 face_corner_uv_map 反查每个角应该取
    矩形的哪条边（u0/u1、v0/v1），若同一条边上的角像素值一致即命中。
    这是 importer 写 UV 的严格逆运算，保证 BB→BL→BB round-trip 不漂。

    **表示二义性**：rotation 180° 与「矩形 u0↔u1、v0↔v1 对调」产生完全相同
    的 UV（rot_uv_corner 转两次 = 两个下标都取反），270° 与 90° 同理。故 4
    个候选里通常有 2 个成立。规范化取**未翻转矩形**（u0≤u1 且 v0≤v1）——
    BB 自己的 UV 编辑器就产出这种形式，选它才能让 BB→BL→BB 原样还原；否则
    每次 round-trip 都把 rot=180 改写成翻转矩形，指纹变化触发一次多余推送。
    真正镜像的面（BB 负尺寸 cube）没有未翻转解，此时回退首个成立的候选。
    """
    table = face_corner_uv_map().get(side)
    if not table or not corners:
        us = [c[1][0] for c in corners] or [0.0]
        vs = [c[1][1] for c in corners] or [0.0]
        return ([min(us), min(vs), max(us), max(vs)], 0)
    matches = []
    for quarter in range(4):
        # edges[0]=u0 候选值集合, [1]=u1, [2]=v0, [3]=v1
        edges: List[List[float]] = [[], [], [], []]
        ok = True
        for bits, (u_px, v_px) in corners:
            base = table.get(tuple(bits))
            if base is None:
                ok = False
                break
            u_idx, v_idx = rot_uv_corner(base, quarter)
            edges[0 if u_idx == 0 else 1].append(u_px)
            edges[2 if v_idx == 0 else 3].append(v_px)
        if not ok or any(len(e) == 0 for e in edges):
            continue
        if any(max(e) - min(e) > tol for e in edges):
            continue  # 同一条边上的角像素值不一致 → 该 rotation 不成立
        rect = [sum(e) / len(e) for e in (edges[0], edges[2], edges[1], edges[3])]
        matches.append((rect, quarter * 90))
    if matches:
        for rect, rot in matches:
            if rect[0] <= rect[2] and rect[1] <= rect[3]:
                return (rect, rot)
        return matches[0]
    us = [c[1][0] for c in corners]
    vs = [c[1][1] for c in corners]
    return ([min(us), min(vs), max(us), max(vs)], 0)

# 向后兼容旧名（测试与外部调用可能仍用）
swizzle_xzy = to_bb_vec
rotation_from_xzy_euler = rotation_from_blender_euler


def snap_value(v: float, scale: float) -> float:
    """把 Blender 长度吸附到 Bedrock 像素网格（步长 1/scale）。

    吸附像素网格算子的核心（原 validate.py 迁入，2026-08-22 检查模型
    功能移除后坐标工具仍需要）。scale<=0 或非有限值时没有网格可言，
    原值返回（不崩、不产生 inf/nan）。
    """
    try:
        v = float(v)
        scale = float(scale)
    except (TypeError, ValueError):
        return v
    if not math.isfinite(v) or not math.isfinite(scale) or scale <= 0.0:
        return v
    return round(v * scale) / scale


def payload_fingerprint(payload: Dict) -> str:
    """序列化产物的内容指纹（json 稳定 hash）。纯函数，可单测。

    watcher 方向感知（ack 基线）用：BL 端最后确认的序列化指纹。
    """
    return hashlib.md5(
        json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


# ── 动画时间（对齐 mcblend `frame_to_t`）────────────────────────────
#
# mcblend/operator_func/animation_utils.py:
#   timestamp = (frame - 1) / fps
# mcblend/operator_func/__init__.py export_animation:
#   effective_fps = scene.render.fps / scene.render.fps_base
#   length = (frame_end - 1) / effective_fps
#
# Minecraft/Blockbench 动画 JSON 存**秒**，不是 24 格。Blender 不必改成 24fps：
# 默认锚点为帧 1。动作库会显式传入每条动作的开始帧。


def effective_fps(scene, default: float = 24.0) -> float:
    """场景真实 fps（含 fps_base）。mcblend：`fps / fps_base`。"""
    render = getattr(scene, "render", None)
    fps = float(getattr(render, "fps", default) or default)
    base = float(getattr(render, "fps_base", 1.0) or 1.0)
    if fps <= 0.0:
        fps = default
    if base <= 0.0:
        return fps
    return fps / base


def frame_to_time(frame: float, fps: float, start: float = 1) -> float:
    """Blender 帧号 → 相对动作开始帧的秒数。"""
    f = float(fps) if float(fps) > 0.0 else 24.0
    return max((float(frame) - start) / f, 0.0)


def time_to_frame(time: float, fps: float, start: float = 1) -> float:
    """秒 → Blender 帧号。0s → 动作开始帧。"""
    f = float(fps) if float(fps) > 0.0 else 24.0
    frame = float(start) + float(time) * f
    # Older JSON exports used seven decimal places. E.g. 5 / 24 became
    # 0.2083333, landing just left of frame 6. Correct only that rounding
    # noise, never quantize genuine off-grid keys such as 0.12 s at 24 fps.
    nearest = round(frame)
    return float(nearest) if abs(frame-nearest) <= min(1.e-5, f*5.01e-8) else frame


def animation_length(frame_end: float, fps: float, start: float = 1) -> float:
    """Duration in seconds, measured in frame intervals."""
    return frame_to_time(frame_end, fps, start)


def camera_to_bb(position, target, ortho, *, centered_grid=True, zoom=None, fov=None):
    """Convert viewport points to Blockbench's Y-up model grid, in pixels."""
    offset = 0 if centered_grid else 8

    def point(v):
        return [offset - 16 * v[0], 16 * v[2], 16 * v[1] + offset]

    camera = {"position": point(position), "target": point(target), "ortho": ortho}
    if zoom is not None:
        camera["zoom"] = zoom
    if fov is not None:
        camera["fov"] = fov
    return camera


def camera_from_bb(camera, *, centered_grid=True):
    """Return the preview eye and orbit target in Blender scene units."""
    offset = 0 if centered_grid else 8

    def point(v):
        return ((offset - v[0]) / 16, (v[2] - offset) / 16, v[1] / 16)

    return point(camera["position"]), point(camera["target"])
