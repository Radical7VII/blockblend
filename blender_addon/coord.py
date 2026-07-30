"""坐标转换纯函数：Blender 坐标 → Bedrock 坐标。

约定：
- 输入向量均为 Blender 世界坐标 [x, y, z]（Z up）。
- 输出均为 Bedrock 坐标 [x, y, z]（Y up）。
- 旋转输入为 XZY 欧拉弧度，输出为角度。
不依赖 bpy/mathutils，保证可离线单测。
"""
import math
from typing import Sequence, List

Vec3 = Sequence[float]


def swizzle_xzy(v: Vec3) -> List[float]:
    """[x, y, z] -> [x, z, y]。"""
    return [float(v[0]), float(v[2]), float(v[1])]


def pivot_from_translation(t: Vec3) -> List[float]:
    """对象世界位置 → Bedrock pivot。"""
    return swizzle_xzy(t)


def rotation_from_xzy_euler(euler_xyz: Vec3) -> List[float]:
    """Blender 世界旋转（XYZ 轴欧拉弧度）→ Bedrock 旋转角度 [rx, ry, rz]。

    输入是对象 matrix_world.to_euler('XZY') 的三个分量。mathutils Euler 对象
    索引固定为 [X轴, Y轴, Z轴]，与构造时传入的旋转 mode 无关。
    映射（mcblend 实证 .xzy 重排 + 翻第二位）：
        Bedrock rx = Blender X 分量
        Bedrock ry = -Blender Z 分量
        Bedrock rz = Blender Y 分量
    """
    bx, by, bz = float(euler_xyz[0]), float(euler_xyz[1]), float(euler_xyz[2])
    deg = math.degrees
    # + 0.0 规整 -0.0 -> 0.0，避免输出里出现负零
    return [deg(bx) + 0.0, deg(-bz) + 0.0, deg(by) + 0.0]


def cube_size_from_dims(dims: Vec3, scale: float) -> List[float]:
    """Blender 对象 dimensions [x,y,z] → Bedrock cube size，乘 scale。"""
    s = float(scale)
    return [float(dims[0]) * s, float(dims[2]) * s, float(dims[1]) * s]


def cube_origin_from_pivot_size(pivot: Vec3, size: Vec3) -> List[float]:
    """Bedrock cube 最小角点 = pivot - size/2。"""
    return [pivot[i] - size[i] / 2.0 for i in range(3)]
