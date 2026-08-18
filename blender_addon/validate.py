"""建模规范校验纯函数：把「导出后才发现模型不对」的问题前移到 Blender 侧。

正向序列化对 cube 的处理是 size 取 `obj.dimensions`、origin 从 `obj.bound_box`
反推（见 CLAUDE.md 硬边界），**完全不看 mesh 拓扑**。于是球/圆柱/雕刻网格会静默
退化成轴对齐包围盒，一个 mesh 里的多个分离盒子岛会被压成一个大盒子，mesh 上的
action 会被整条忽略——用户只能到 Blockbench 里肉眼发现。本模块把这些「会发生
什么」提前讲清楚。

不得 import bpy：所有输入都是标量/元组，调用方（ui.py）负责从 bpy 数据取值。
这样离线 pytest 能直接覆盖全部规则。
"""
import math
from typing import List, Optional, Sequence, Tuple

# 问题类别。前三类是「导出形状/动画确实会变」的实质问题；grid 只是精度提示——
# README 明确写了「cube 的 size 保留小数，不强制取整」，所以它不是错误，
# 调用方据此区分 report 的 WARNING / INFO。
KIND_NOT_BOX = "not_box"
KIND_LOOSE_PARTS = "loose_parts"
KIND_MESH_ACTION = "mesh_action"
KIND_GRID = "grid"

HINT_KINDS = frozenset({KIND_GRID})

# 盒子网格的拓扑：8 顶点 6 面。多一个顶点就说明包围盒近似会丢形状。
BOX_VERTS = 8
BOX_POLYS = 6

# 像素网格容差：dims*scale 与最近整数的距离超过它才算「不在网格上」。
# 取 1e-3 px，远小于用户能察觉的尺寸差，又能吸收浮点累积误差。
GRID_EPS = 1e-3


def snap_value(v: float, scale: float) -> float:
    """把 Blender 长度吸附到 Bedrock 像素网格（步长 1/scale）。

    scale<=0 或非有限值时没有网格可言，原值返回（不崩、不产生 inf/nan）。
    """
    try:
        v = float(v)
        scale = float(scale)
    except (TypeError, ValueError):
        return v
    if not math.isfinite(v) or not math.isfinite(scale) or scale <= 0.0:
        return v
    return round(v * scale) / scale


def box_center_pivot_offset_bb(bound_box, scale: float = 16.0):
    """盒体中心相对对象原点（= BB cube 枢轴）的偏移，BB 像素 + BB 轴序。

    输入的 bound_box 是对象空间包围盒 8 角（原点在对象 origin，即导入时
    放在 BB pivot 处）。盒体中心相对枢轴的偏移 = AABB 中心（BL 轴序），
    再映射回 BB 轴序并乘 scale（米→像素）：BL (-x, z, y)。

    返回值 [ox, oy, oz]（BB x/y/z，像素）——在 Blockbench 里把该 cube 的
    pivot 沿对应轴向移动 -offset 即可让 pivot 落到盒体中心。bound_box 缺失
    /为空返回 None。轴对齐包围盒对旋转/镜像 cube 仍是盒体几何中心的可口径，
    不因 obj.rotation/scale 变化（bound_box 恒为对象空间、不含 obj.scale）。
    """
    if not bound_box:
        return None
    try:
        mn = [min(float(c[i]) for c in bound_box) for i in range(3)]
        mx = [max(float(c[i]) for c in bound_box) for i in range(3)]
    except (TypeError, ValueError, IndexError):
        return None
    # BL 轴序盒体中心相对原点
    cx = (mn[0] + mx[0]) / 2.0
    cy = (mn[1] + mx[1]) / 2.0
    cz = (mn[2] + mx[2]) / 2.0
    s = float(scale)
    # BL → BB：(-x, z, y) 再乘 scale
    return [-cx * s, cz * s, cy * s]


def check_cube_object_kinds(
    *,
    name: str,
    vert_count: int,
    poly_count: int,
    dims: Optional[Sequence[float]],
    scale: float,
    has_action: bool,
    loose_parts: int = 1,
) -> List[Tuple[str, str]]:
    """同 `check_cube_object`，但每条附带类别（见 KIND_* / HINT_KINDS）。"""
    label = name or "(未命名)"
    issues: List[Tuple[str, str]] = []

    if vert_count != BOX_VERTS or poly_count != BOX_POLYS:
        issues.append((KIND_NOT_BOX, (
            f"「{label}」不是盒子网格（{vert_count} 顶点 / {poly_count} 面，"
            f"盒子应为 {BOX_VERTS}/{BOX_POLYS}），导出时会被它的轴对齐包围盒"
            f"顶替，圆角、斜面、雕刻细节全部消失"
        )))

    if loose_parts > 1:
        issues.append((KIND_LOOSE_PARTS, (
            f"「{label}」含 {loose_parts} 个互不相连的部分，它们只会合成一个"
            f"包围盒导出；想要 {loose_parts} 个 cube 需先按 P 拆成独立对象"
        )))

    if has_action:
        issues.append((KIND_MESH_ACTION, (
            f"「{label}」上挂了动画，但 Bedrock 只有 bone 能动画，这条 mesh "
            f"动画会被整条忽略；把关键帧移到它的父 Empty 上才会同步"
        )))

    # 网格对齐只有在 scale 定义了网格、且拿得到三个分量时才有意义
    if dims is not None and len(dims) >= 3 and math.isfinite(scale) and scale > 0.0:
        px = [float(dims[i]) * scale for i in range(3)]
        if all(math.isfinite(p) for p in px):
            off = max(abs(p - round(p)) for p in px)
            if off > GRID_EPS:
                issues.append((KIND_GRID, (
                    f"「{label}」尺寸不在像素整数上（{px[0]:.3f}×{px[1]:.3f}×"
                    f"{px[2]:.3f} px），导出得到小数尺寸的 cube——这是提示不是"
                    f"错误，需要整数可用「吸附到像素网格」"
                )))

    return issues


def check_cube_object(
    *,
    name: str,
    vert_count: int,
    poly_count: int,
    dims: Optional[Sequence[float]],
    scale: float,
    has_action: bool,
    loose_parts: int = 1,
) -> List[str]:
    """返回该对象的问题描述列表（空 = 无问题）。"""
    return [msg for _kind, msg in check_cube_object_kinds(
        name=name, vert_count=vert_count, poly_count=poly_count, dims=dims,
        scale=scale, has_action=has_action, loose_parts=loose_parts,
    )]


def has_real_problem(kinds: Sequence[Tuple[str, str]]) -> bool:
    """`check_cube_object_kinds` 结果里是否含非提示类问题（决定 WARNING/INFO）。"""
    return any(kind not in HINT_KINDS for kind, _msg in kinds)
