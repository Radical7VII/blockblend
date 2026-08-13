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
                          obj_scale: Vec3 = (1.0, 1.0, 1.0)) -> List[float]:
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
    """
    sx, sy, sz = (float(obj_scale[0]), float(obj_scale[1]), float(obj_scale[2]))
    rel = [to_bb_vec((v[0] * sx, v[1] * sy, v[2] * sz)) for v in bbox_bl]
    mn = [min(float(p[i]) for p in rel) for i in range(3)]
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


# 向后兼容旧名（测试与外部调用可能仍用）
swizzle_xzy = to_bb_vec
rotation_from_xzy_euler = rotation_from_blender_euler


def payload_fingerprint(payload: Dict) -> str:
    """序列化产物的内容指纹（json 稳定 hash）。纯函数，可单测。

    watcher 方向感知（ack 基线）用：BL 端最后确认的序列化指纹。
    """
    return hashlib.md5(
        json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
