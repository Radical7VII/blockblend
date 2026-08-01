"""坐标转换纯函数：Blender 坐标 ↔ Blockbench/Bedrock 坐标。

坐标映射与 mcblend 完全同步（用户决策 2026-08-01：json 导入算法跟 mcblend
同步，但不用 armature 根、bone 组用 Empty 表示）：
- 位置/向量：`[x, z, y]` 纯 swap，**不翻号**（mcblend `np.array(v)[[0, 2, 1]]`）
- 旋转：Blender 分量 = `(rad(rx), rad(rz), -rad(ry))`，rotation_mode='XZY'
  （mcblend `_mc_rotate`：swap + 翻 Y）
- 尺寸：`[x, z, y]` swap 不翻号

Blender 单位换算：BB 像素 → Blender 米 = 除 scale（Blender 偏好换算系数，
默认 16，1m = 16px）。正向（Blender → BB）为反向的精确对合，round-trip 恒等。

注：swap 无翻号 + 旋转翻 Y 的组合在 Blender 预览中是引擎镜像（mcblend 同款）；
mcblend 写文件给引擎解析（引擎补偿）。旧版 blockblend 曾用 [-x,z,y] 翻 X
追求预览一致，用户明确要求改为 mcblend 算法后废弃。
"""
import math
from typing import Sequence, List

Vec3 = Sequence[float]


# ── 正向映射（Blender → Blockbench）────────────────────────────────


def to_bb_vec(v: Vec3) -> List[float]:
    """方向/位置向量 Blender → Blockbench：[x, z, y] 纯 swap（不含单位换算）。

    mcblend 语义：`np.array(v)[[0, 2, 1]]`，不翻号。
    """
    return [float(v[0]), float(v[2]), float(v[1])]


def pivot_from_translation(t: Vec3, scale: float = 1.0) -> List[float]:
    """对象世界位置 → Blockbench pivot。

    先做轴映射 [x, z, y]，再乘 scale（Blender 米 → BB 像素，1m=16px）。
    scale=1.0 时等价于纯 to_bb_vec。
    """
    s = float(scale)
    v = to_bb_vec(t)
    return [v[i] * s for i in range(3)]


def rotation_from_blender_euler(euler_xyz: Vec3) -> List[float]:
    """Blender 世界旋转（XYZ 轴欧拉弧度）→ Blockbench 旋转角度 [rx, ry, rz]。

    mcblend 语义（_mc_rotate 的逆）：Blender 分量 [X, Y, Z]（rotation_mode
    'XZY'）→ BB = [deg(X), -deg(Z), deg(Y)]。mathutils Euler 对象索引固定为
    [X轴, Y轴, Z轴]，与旋转 mode 无关。
    """
    bx, by, bz = float(euler_xyz[0]), float(euler_xyz[1]), float(euler_xyz[2])
    deg = math.degrees
    # + 0.0 规整 -0.0 → 0.0
    return [deg(bx) + 0.0, -deg(bz) + 0.0, deg(by) + 0.0]


def cube_size_from_dims(dims: Vec3, scale: float) -> List[float]:
    """Blender 对象 dimensions [dx,dy,dz] → BB cube size。

    size 是长度（非负），只 swap 不翻号：[dx, dz, dy]，再乘 scale。
    """
    s = float(scale)
    return [float(dims[0]) * s, float(dims[2]) * s, float(dims[1]) * s]


def cube_origin_from_pivot_size(pivot: Vec3, size: Vec3) -> List[float]:
    """BB cube 最小角点 = pivot - size/2。"""
    return [pivot[i] - size[i] / 2.0 for i in range(3)]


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
#   位置/向量: bl = [x, z, y] / scale          （to_bb_vec 的对合 + 除 scale）
#   旋转: bl = (rad(rx), rad(rz), -rad(ry))，对象 rotation_mode 设 'XZY'
#   尺寸: bl = (x, z, y) / scale（不翻号）


def to_bl_vec(v: Vec3, scale: float = 1.0) -> List[float]:
    """Blockbench 位置/向量 → Blender：[x, z, y] 纯 swap，各分量再除 scale。

    mcblend 语义（_mc_pivot/_mc_translate）：`np.array(v)[[0, 2, 1]] / S`，
    不翻号。与 forward 互为对合。
    """
    s = float(scale)
    return [float(v[0]) / s, float(v[2]) / s, float(v[1]) / s]


def rotation_to_blender_euler(deg_xyz: Vec3) -> List[float]:
    """Blockbench 旋转（度）→ Blender 欧拉（弧度，rotation_mode='XZY'）。

    mcblend 语义（_mc_rotate）：Blender 分量 [X, Y, Z] = (rad(rx), rad(rz),
    -rad(ry))。与 forward 互为对合。
    """
    rad = math.radians
    return [
        rad(float(deg_xyz[0])) + 0.0,
        rad(float(deg_xyz[2])) + 0.0,
        -rad(float(deg_xyz[1])) + 0.0,
    ]


def dims_from_bb_size(size_bb: Vec3, scale: float) -> List[float]:
    """BB cube size（像素）→ Blender 尺寸（米）：swap 不翻号，各除 scale。"""
    s = float(scale)
    return [float(size_bb[0]) / s, float(size_bb[2]) / s, float(size_bb[1]) / s]


# 向后兼容旧名（测试与外部调用可能仍用）
swizzle_xzy = to_bb_vec
rotation_from_xzy_euler = rotation_from_blender_euler
