"""mcblend 几何构建工具移植（Nusiq/mcblend：common.py + uv.py + importer.py 的构建变换子集）。

本模块只保留 importer.py（反向同步/快照应用）复用的纯逻辑：坐标映射纯函数
（mc_vec / mc_rotation_components）、默认 UV 展开（default_uv_for）、
CubePolygonsSolver（bound_box 求解六面 + MC 循环序）、坐标 / UV 转换器、
顶点式 cube 构建变换（_mc_set_size / _mc_pivot / _mc_translate / _mc_rotate / _set_uv）。

MIT License
Copyright (c) 2020 Artur D. (Nusiq)
https://github.com/Nusiq/mcblend — 移植自 mcblend 的 operator_func/common.py、
operator_func/uv.py、operator_func/importer.py 的构建变换部分（保留原版权，仅裁剪无关代码）。

坐标映射（用户决策 2026-08-04 切回翻 X 预览一致）：位置 `[-x, z, y] / 16`
（翻 X + swap），旋转 Euler `(-rad(rx), rad(rz), rad(ry))` order='XZY'（翻 X + swap）。
UV：`CubePolygonsSolver` 从 bound_box 求解面朝向 + `MC_MAPPING_UV_ORDERS` 循环序 +
`CoordinatesConverter`（MC 像素 → 0..1，V 翻转）。

与项目约束兼容：顶层不 import bpy（离线 pytest 只测纯逻辑部分），bpy / mathutils
在构建函数内惰性导入。
"""
from __future__ import annotations

import math
from typing import (
    Any, Collection, Dict, Iterable, List, Literal, NamedTuple, Optional,
    Tuple, TypeAlias, cast)

import numpy as np

# ── 常量 / 类型 / 异常（mcblend common.py / extra_types.py / exception.py） ──

MINECRAFT_SCALE_FACTOR = 16.0

Vector3d: TypeAlias = Tuple[float, float, float]
Vector2d: TypeAlias = Tuple[float, float]
Vector3di: TypeAlias = Tuple[int, int, int]

FaceName: TypeAlias = Literal['north', 'east', 'south', 'west', 'up', 'down']
FacePattern: TypeAlias = Literal[
    '---', '+--', '-+-', '++-', '--+', '+-+', '-++', '+++']
NumpyTable: TypeAlias = np.ndarray


class ImporterException(Exception):
    """Something went wrong while importing the model."""




class CoordinatesConverter:
    """把 space_a 中的坐标线性映射到 space_b（mcblend uv.py 原版）。"""

    def __init__(self, space_a: NumpyTable, space_b: NumpyTable):
        self.space_a = np.copy(np.array(space_a).T)
        self.space_b = np.copy(np.array(space_b).T)
        self.scale_a = self.space_a[1] - self.space_a[0]
        self.scale_b = self.space_b[1] - self.space_b[0]

    def convert(self, x: Collection[float]) -> NumpyTable:
        x = np.array(x).T
        return (((x - self.space_a[0]) / self.scale_a) * self.scale_b) + self.space_b[0]


# ── 坐标纯函数（mcblend 变换的数学部分，离线可测） ─────────────────────────


def mc_vec(v: Collection[float]) -> Tuple[float, float, float]:
    """MC 坐标 → Blender 位置向量：`[-x, z, y]`（X 翻号 + swap），不缩放。

    与 coord.to_bl_vec 同步（用户决策 2026-08-04：切回翻 X 预览一致）。
    """
    arr = np.array(v)[[0, 2, 1]] * np.array([-1, 1, 1])
    return cast(Tuple[float, float, float], tuple(float(a) for a in arr))


def mc_rotation_components(r: Collection[float]) -> Tuple[float, float, float]:
    """MC 旋转（度）→ Blender Euler('XZY') 分量（弧度）：(-rx, rz, ry)。

    与 coord.rotation_to_blender_euler 同步（2026-08-04 翻 X）。
    """
    arr = np.array(r)[[0, 2, 1]] * np.array([-1, 1, 1])
    return cast(Tuple[float, float, float],
                tuple(float(a) * math.pi / 180.0 for a in arr))


def default_uv_for(size: Vector3d, mirror: bool = False,
                   uv: Vector2d = (0.0, 0.0)) -> Dict[str, Any]:
    """Bedrock 默认 box UV 展开（mcblend `ModelLoader._create_default_uv` 同款布局）。

    供同步（importer）在面缺失显式 UV（BB autouv 元素 → face.uv 为空）时
    生成可见 UV。
    """
    width, height, depth = (int(i) for i in size)

    def _face(size: Vector2d, uv: Vector2d):
        return {"uv_size": size, "uv": uv}

    face1 = _face((depth, height), (uv[0], uv[1] + depth))
    face2 = _face((width, height), (uv[0] + depth, uv[1] + depth))
    face3 = _face((depth, height), (uv[0] + depth + width, uv[1] + depth))
    face4 = _face((width, height), (uv[0] + 2 * depth + width, uv[1] + depth))
    face5 = _face((width, depth), (uv[0] + depth, uv[1]))
    face6 = _face((width, -depth), (uv[0] + depth + width, uv[1] + depth))
    if mirror:
        face_west, face_east = face1, face3
    else:
        face_east, face_west = face1, face3
    return {
        "north": face2, "south": face4, "east": face_east,
        "west": face_west, "up": face5, "down": face6}


# ── CubePolygonsSolver：从 bound_box 求解 cube 六面（mcblend common.py 原版） ──


class CubePolygonsSolver:
    """把 cube 网格的 8 顶点映射到 MC 立方体 8 角（'+++' 等命名）。"""

    FACE_PATTERNS: List[List[FacePattern]] = [
        ['---', '+--', '+-+', '--+'],  # Cube Front (north)
        ['--+', '-++', '-+-', '---'],  # Cube Right (east)
        ['-++', '+++', '++-', '-+-'],  # Cube Back (south)
        ['+--', '++-', '+++', '+-+'],  # Cube Left (west)
        ['--+', '+-+', '+++', '-++'],  # Cube Up (up)
        ['-+-', '++-', '+--', '---'],  # Cube Down (down)
    ]
    FACE_NAMES: List[FaceName] = [
        'north', 'east', 'south', 'west', 'up', 'down']

    MC_MAPPING_UV_ORDERS: Dict[Tuple[FaceName, bool], Tuple[str, str, str, str]] = {
        ('east', False): ('-+-', '---', '--+', '-++'),
        ('north', False): ('---', '+--', '+-+', '--+'),
        ('west', False): ('+--', '++-', '+++', '+-+'),
        ('south', False): ('++-', '-+-', '-++', '+++'),
        ('up', False): ('--+', '+-+', '+++', '-++'),
        ('down', False): ('-+-', '++-', '+--', '---'),
        ('west', True): ('++-', '+--', '+-+', '+++'),
        ('north', True): ('+--', '---', '--+', '+-+'),
        ('east', True): ('---', '-+-', '-++', '--+'),
        ('south', True): ('-+-', '++-', '+++', '-++'),
        ('up', True): ('+-+', '--+', '-++', '+++'),
        ('down', True): ('++-', '-+-', '---', '+--'),
    }

    def __init__(self, p_options: List[List[str]],
                 polygons: Iterable[Any]):
        self.p_options = p_options
        self.polygons = polygons
        self.solved = False
        self.solution: List[Optional[str]] = [None] * 8

    @staticmethod
    def _get_vertices_order(
            name: FaceName, mirror: bool,
            bound_box_vertices: List[Optional[str]]
    ) -> Tuple[int, int, int, int]:
        mc_mapping_uv_order = CubePolygonsSolver.MC_MAPPING_UV_ORDERS[
            (name, mirror)]
        result: List[int] = []
        for vertex_name in mc_mapping_uv_order:
            index = bound_box_vertices.index(vertex_name)  # may raise ValueError
            result.append(index)
        return cast(Tuple[int, int, int, int], tuple(result))

    def get_cube_polygons(self, mirror: bool) -> 'CubePolygons':
        if not self.solved:
            raise RuntimeError(
                "Trying to access solution before runing solve function")
        cube_polygons: Dict[str, CubePolygon] = {}
        for polygon in self.polygons:
            complete_face: List[Optional[str]] = []
            for vertex_index in polygon.vertices:
                complete_face.append(self.solution[vertex_index])
            for j, face_pattern in enumerate(
                    CubePolygonsSolver.FACE_PATTERNS):
                if cyclic_equiv(cast(List[str], face_pattern),
                                cast(List[str], complete_face)):
                    side_name = CubePolygonsSolver.FACE_NAMES[j]
                    order = CubePolygonsSolver._get_vertices_order(
                        side_name, mirror,
                        cast(List[Optional[str]], complete_face))
                    cube_polygons[side_name] = CubePolygon(
                        polygon, tuple(complete_face), order)
        return CubePolygons(**cube_polygons)

    def is_valid(self) -> bool:
        used_face_patterns = [False] * 6
        for polygon in self.polygons:
            complete_face: List[Optional[str]] = [None] * 4
            for i, vertex_index in enumerate(polygon.vertices):
                complete_face[i] = self.solution[vertex_index]
            if None in complete_face:
                continue  # 该面信息不全，跳过
            for j, face_pattern in enumerate(CubePolygonsSolver.FACE_PATTERNS):
                if used_face_patterns[j]:
                    continue
                if cyclic_equiv(cast(List[str], face_pattern),
                                cast(List[str], complete_face)):
                    used_face_patterns[j] = True
                    break
            else:
                return False  # 找不到匹配面模式
        return True

    def solve(self, vertex_index: int = 0) -> bool:
        """用 p_options 约束 + 面模式约束给 8 顶点赋值；成功返回 True。"""
        for position_code in self.p_options[vertex_index]:
            if position_code in self.solution:
                continue
            self.solution[vertex_index] = position_code
            if not self.is_valid():
                continue
            if vertex_index >= 7:
                self.solved = True
                return True
            if self.solve(vertex_index + 1):
                return True
        self.solution[vertex_index] = None
        return False


class CubePolygons(NamedTuple):
    """Blender cube 对象中对应 MC 六面的多边形。"""
    east: 'CubePolygon'
    north: 'CubePolygon'
    west: 'CubePolygon'
    south: 'CubePolygon'
    up: 'CubePolygon'
    down: 'CubePolygon'

    @staticmethod
    def build(cube: Any, mirror: bool) -> 'CubePolygons':
        """真实 Blender 下：从 cube 对象（bound_box + 网格）构造 CubePolygons。"""
        import bpy
        if not isinstance(cube.data, bpy.types.Mesh):
            raise ImporterException("Object is not a Mesh")
        if len(cube.data.edges) != 12:
            raise ImporterException(
                f"Object {cube.name.split('.')[0]} is not a cube. "
                "Number of edges != 12.")
        if len(cube.data.polygons) != 6:
            raise ImporterException(
                f"Object {cube.name.split('.')[0]} is not a cube. "
                "Number of faces != 6.")
        for polygon in cube.data.polygons:
            if len(polygon.vertices) != 4:
                raise ImporterException(
                    f"Object {cube.name.split('.')[0]} is not a cube. "
                    "Not all faces are quadrilateral.")
        # Blender 坐标系（bounding box）：
        # 0. ---; 1. --+; 2. -++; 3. -+-; 4. +--; 5. +-+; 6. +++; 7. ++-
        mmm, mmp, mpp, mpm, pmm, pmp, ppp, ppm = tuple(cube.bound_box)
        bb_crds = {
            "---": np.array(mmm), "--+": np.array(mmp),
            "-++": np.array(mpp), "-+-": np.array(mpm),
            "+--": np.array(pmm), "+-+": np.array(pmp),
            "+++": np.array(ppp), "++-": np.array(ppm),
        }
        p_options: List[List[str]] = []
        for vertex_id in range(8):
            vertex_crds = np.array(cube.data.vertices[vertex_id].co)
            shortest_distance: Optional[float] = None
            for k, v in bb_crds.items():
                p_options.append([])
                curr_distance: float = float(np.linalg.norm(v - vertex_crds))
                if shortest_distance is None:
                    shortest_distance = curr_distance
                    p_options[vertex_id] = [k]
                elif np.allclose(shortest_distance, curr_distance):
                    p_options[vertex_id].append(k)
                elif curr_distance < shortest_distance:
                    shortest_distance = curr_distance
                    p_options[vertex_id] = [k]
        solver = CubePolygonsSolver(p_options, list(cube.data.polygons))
        if not solver.solve():
            raise ImporterException(f'Object "{cube.name}" is not a cube.')
        try:
            return solver.get_cube_polygons(mirror)
        except TypeError:  # Missing argument
            raise ImporterException(
                f'Object "{cube.name}" is not a cube.') from None

    def __iter__(self):
        yield self.east
        yield self.north
        yield self.west
        yield self.south
        yield self.up
        yield self.down


class CubePolygon(NamedTuple):
    """cube 单个面：MeshPolygon + 顶点命名 + 循环序（0 左下、1 右下、2 右上、3 左上）。"""
    side: Any
    orientation: Tuple[str, str, str, str]
    order: Tuple[int, int, int, int]


def cyclic_equiv(u: List[Any], v: List[Any]) -> bool:
    """两个列表是否循环等价（长度相同，u 旋转若干步等于 v）。"""
    if len(u) != len(v):
        return False
    for i in range(len(u)):
        if all(u[(i + j) % len(u)] == v[j] for j in range(len(u))):
            return True
    return False


# ── 构建变换（mcblend importer.py 原版，惰性 bpy / mathutils） ──────────────


def _mcblend_swap(v: Collection[float]) -> Tuple[float, float, float]:
    """mcblend 原文 `np.array(v)[[0, 2, 1]]`：MC (x,y,z) → BL (x, z, y)，不翻号。"""
    return (float(v[0]), float(v[2]), float(v[1]))


def _mc_translate_delta(mctranslation: Vector3d, mcsize: Vector3d,
                        mcpivot: Vector3d) -> List[float]:
    """box 平移量 = mcblend `_mc_translate` 同式，再翻 X。

    mcblend importer.py 原文（读 geo.json，JSON X 已被 BB parseCube 翻过）：
        pivot_offset = mcpivot[[0,2,1]] / 16
        size_offset  = (mcsize[[0,2,1]] / 2) / 16
        translation  = mctranslation[[0,2,1]] / 16
        delta = translation - pivot_offset + size_offset
    即 MC 空间 `origin − pivot + size/2` 再 swap。

    我们读的是 BB 内部坐标（parseCube 已把 JSON X 翻回），所以在 mcblend
    delta 上再翻 X。Y/Z（swap 后的 BL Y=MC Z、BL Z=MC Y）与 mcblend 逐分量
    相同，不会单独产生 +Z / −Y 偏移。
    """
    s = MINECRAFT_SCALE_FACTOR
    pivot_offset = np.array(_mcblend_swap(mcpivot)) / s
    size_offset = np.array(_mcblend_swap(mcsize)) / 2.0 / s
    translation = np.array(_mcblend_swap(mctranslation)) / s
    delta = translation - pivot_offset + size_offset
    delta[0] = -delta[0]
    return [float(delta[0]), float(delta[1]), float(delta[2])]




def _mc_translate(obj: Any, mctranslation: Vector3d, mcsize: Vector3d,
                  mcpivot: Vector3d):
    """顶点整体平移：`(translation - pivot + size/2)` swap / S（mcblend 原版）。"""
    import mathutils
    delta = mathutils.Vector(_mc_translate_delta(mctranslation, mcsize, mcpivot))
    for vertex in obj.data.vertices:
        vertex.co += delta


def _mc_set_size(obj: Any, mcsize: Vector3d, inflate: Optional[float] = None):
    """顶点按 `±(size/2)/S + inflate/S` 摆放（1×1×1 primitive cube → 目标尺寸）。"""
    effective_inflate: float = 0.0
    if inflate is not None:
        effective_inflate = inflate / MINECRAFT_SCALE_FACTOR
    pos_delta = np.array(mcsize)[[0, 2, 1]] / 2 / MINECRAFT_SCALE_FACTOR
    pos_delta = np.array([float(x) for x in pos_delta])
    pos_delta += effective_inflate
    vertices = obj.data.vertices
    # 0. ---; 1. --+; 2. -+-; 3. -++; 4. +--; 5. +-+; 6. ++-; 7. +++
    for i, sign in enumerate((
            (-1, -1, -1), (-1, -1, 1), (-1, 1, -1), (-1, 1, 1),
            (1, -1, -1), (1, -1, 1), (1, 1, -1), (1, 1, 1))):
        vertices[i].co = pos_delta * np.array(sign)


def _mc_pivot(obj: Any, mcpivot: Vector3d):
    """把对象原点平移到 MC 枢轴（绝对坐标 swap / S）。"""
    import mathutils
    translation = mathutils.Vector(mc_vec(mcpivot)) / MINECRAFT_SCALE_FACTOR
    obj.location += translation


def _mc_rotate(obj: Any, mcrotation: Vector3d):
    """应用 MC 旋转到 rotation_euler：Euler((-rx, rz, ry) rad, 'XZY')。

    mcblend 原文是 `(rx, rz, -ry)`（读已翻 X/Y 的 geo.json）。我们读 BB
    内部角，对合为 `(-rx, rz, ry)`，见 mc_rotation_components。
    """
    import mathutils
    rotation = mathutils.Euler(mc_rotation_components(mcrotation), 'XZY')
    obj.rotation_euler.rotate(rotation)


def _set_uv(uv_converter: CoordinatesConverter, cube_polygons: CubePolygons,
            uv: Dict[str, Any], uv_layer: Any):
    """按 MC UV（uv/uv_size，像素）给 cube 各面循环赋 UV（0..1，V 翻转）。"""
    uv_data = uv_layer.data

    def set_uv(cube_polygon: CubePolygon, size: Vector2d, uv: Vector2d):
        cp_loop_indices = cube_polygon.side.loop_indices
        cp_order = cube_polygon.order
        left_down = cp_loop_indices[cp_order[0]]
        right_down = cp_loop_indices[cp_order[1]]
        right_up = cp_loop_indices[cp_order[2]]
        left_up = cp_loop_indices[cp_order[3]]
        uv_data[left_down].uv = uv_converter.convert(
            (uv[0], uv[1] + size[1]))
        uv_data[right_down].uv = uv_converter.convert(
            (uv[0] + size[0], uv[1] + size[1]))
        uv_data[right_up].uv = uv_converter.convert(
            (uv[0] + size[0], uv[1]))
        uv_data[left_up].uv = uv_converter.convert((uv[0], uv[1]))

    set_uv(cube_polygons.east, uv["east"]["uv_size"], uv["east"]["uv"])
    set_uv(cube_polygons.north, uv["north"]["uv_size"], uv["north"]["uv"])
    set_uv(cube_polygons.west, uv["west"]["uv_size"], uv["west"]["uv"])
    set_uv(cube_polygons.south, uv["south"]["uv_size"], uv["south"]["uv"])
    set_uv(cube_polygons.up, uv["up"]["uv_size"], uv["up"]["uv"])
    set_uv(cube_polygons.down, uv["down"]["uv_size"], uv["down"]["uv"])
