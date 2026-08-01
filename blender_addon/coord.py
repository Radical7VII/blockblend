"""坐标转换纯函数：Blender 坐标 → Blockbench/Bedrock 坐标。

坐标系约定：
- Blender：右手系，Z 轴朝上。轴 (Xb, Yb, Zb)。
- Blockbench/Bedrock：右手系，Y 轴朝上。轴 (Xq, Yq, Zq)。

为保持视觉一致（Blender 顶视图朝向与 Blockbench 预览一致），采用映射：
    Xb → -Xq   （X 翻号，补偿 swap 后的旋向反转）
    Zb →  Yq   （Blender 上方 → BB 上方）
    Yb →  Zq   （Blender 前方 → BB 前方）

即任意方向向量 v=[bx, by, bz] → [-bx, bz, by]。

尺寸 size 是沿各轴的长度（非负），不翻号，只 swap：[sx, sz, sy]。
"""
import math
from typing import Sequence, List

Vec3 = Sequence[float]


def to_bb_vec(v: Vec3) -> List[float]:
    """方向/位置向量 Blender → Blockbench：[-x, z, y]（纯轴映射，不含单位换算）。"""
    return [-float(v[0]), float(v[2]), float(v[1])]


def pivot_from_translation(t: Vec3, scale: float = 1.0) -> List[float]:
    """对象世界位置 → Blockbench pivot。

    先做轴映射 [-x, z, y]，再乘 scale（Blender 米 → BB 像素，1m=16px）。
    scale=1.0 时等价于纯 to_bb_vec，保持向后兼容。
    """
    s = float(scale)
    v = to_bb_vec(t)
    return [v[i] * s for i in range(3)]


def rotation_from_blender_euler(euler_xyz: Vec3) -> List[float]:
    """Blender 世界旋转（XYZ 轴欧拉弧度）→ Blockbench 旋转角度 [rx, ry, rz]。

    mathutils Euler 对象索引固定为 [X轴, Y轴, Z轴]，与构造时传入的旋转 mode 无关。
    结合轴映射 Xb→-Xq, Zb→Yq, Yb→Zq，旋转分量映射为：
        BB rx = -Blender X 分量   （X 轴翻号 → 绕该轴旋转反向）
        BB ry =  Blender Z 分量   （Blender 上方轴 → BB Y）
        BB rz =  Blender Y 分量   （Blender Y → BB Z）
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
    """BB cube 最小角点 = pivot - size/2。"""
    return [pivot[i] - size[i] / 2.0 for i in range(3)]


def rotation_delta_near(pose_deg: Vec3, rest_deg: Vec3) -> List[float]:
    """动画 keyframe 旋转相对 rest pose 的差值(度),就近消除 ±360° 缠绕。

    mcblend pick_closest_rotation 的简化版:对每个轴,d = pose − rest,
    把 d 规范到 (−180, 180] 区间(加减 360 取绝对值最小表示)。
    不做 mcblend 的 180° 翻转候选(欧拉奇异性缓解,二期不做)。

    输入为已套 [-x,z,y] 映射、已转度数的 BB 空间旋转。
    """
    out: List[float] = []
    for i in range(3):
        d = float(pose_deg[i]) - float(rest_deg[i])
        # 规范到 (-180, 180]
        d = (d + 180.0) % 360.0
        if d < 0:
            d += 360.0
        d -= 180.0
        if abs(d) < 1e-9:
            d = 0.0
        out.append(d)
    return out


# 向后兼容旧名（测试与外部调用可能仍用）
swizzle_xzy = to_bb_vec
rotation_from_xzy_euler = rotation_from_blender_euler
