"""mcblend 导入功能移植（Nusiq/mcblend：operator_func/importer.py + common.py + uv.py 子集）。

用户要求：导入 JSON 模型功能代码全部替换为 mcblend 原版（2026-08-01）。本模块是
mcblend `ImportModel`（Bedrock geometry json → Blender）的忠实移植，含：

MIT License
Copyright (c) 2020 Artur D. (Nusiq)
https://github.com/Nusiq/mcblend — 移植自 mcblend 的 operator_func/importer.py、
operator_func/common.py、operator_func/uv.py（保留原版权，仅裁剪无关代码）。

功能：

- `ModelLoader`：Bedrock geometry json 解析 + 校验 + 缺失默认值（支持格式版本
  1.16.0 / 1.12.0 / 1.8.0），错误按 ErrorLevel 报异常或警告。
- `ImportGeometry.build_with_empties`：构建流程与 mcblend 原版一致——
  bone = SPHERE Empty（半径 0.2，mcblend 原版 0.2），cube = primitive cube 顶点式
  （`_mc_set_size` 定尺寸 + `_mc_pivot` 移枢轴 + `_mc_translate` 平移），
  poly_mesh / locator 支持，parenting 用 keep-transform
  （`matrix_parent_inverse = parent.matrix_world.inverted()`），最后统一应用旋转。
  根为 mcblend 原版的空 armature 容器（骨骼本身全部是 Empty）。
- 坐标映射（用户决策 2026-08-04 切回翻 X 预览一致）：位置 `[-x, z, y] / 16`
  （翻 X + swap），旋转 Euler `(-rad(rx), rad(rz), rad(ry))` order='XZY'（翻 X + swap）。
- UV：`CubePolygonsSolver` 从 bound_box 求解面朝向 + `MC_MAPPING_UV_ORDERS` 循环序 +
  `CoordinatesConverter`（MC 像素 → 0..1，V 翻转）。

与项目约束兼容：顶层不 import bpy（离线 pytest 只测纯逻辑部分），bpy / mathutils
在构建函数内惰性导入。skip：mcblend 的自定义属性写入（mcblend_mirror/inflate/
mesh_type 等仅供 mcblend 自身再导出读取，与导入几何无关）——几何/UV/层级完整保留。
"""
from __future__ import annotations

import math
from enum import Enum
from typing import (
    Any, Collection, Dict, Iterable, List, Literal, NamedTuple, Optional,
    Set, Tuple, TypeAlias, Union, cast)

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


class ErrorLevel(Enum):
    """ModelLoader 错误等级：ERROR 抛异常，WARNING 记警告继续。"""
    ERROR = 0
    WARNING = 1


def pick_version_parser(parsers: Tuple[str, ...], version: str) -> str:
    """选择 <= version 的最高已知格式版本（mcblend json_tools.py 原版）。"""
    def to_tuple(version: str) -> Tuple[int, ...]:
        try:
            return tuple(map(int, version.split('.')))
        except Exception as e:
            raise ImporterException(
                f'Unable to parse format version number: {version}') from e

    t_parsers = [to_tuple(parser) for parser in parsers]
    t_parsers.sort(reverse=True)
    t_version = to_tuple(version)

    best_choice = None
    for t_parser in t_parsers:
        if t_parser <= t_version:
            best_choice = t_parser
            break
    if best_choice is None:
        raise ImporterException(f'Unsupported format version: {version}')
    return '.'.join([str(i) for i in best_choice])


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


# ── ModelLoader：Bedrock geometry json 解析 + 默认值（mcblend importer.py 原版） ──


class ModelLoader:
    """从 JSON dict 加载 Minecraft 模型，补缺失默认值。

    :param data: 模型 JSON dict。
    :param geometry_name: 要加载的 geometry 名（空串取第一个）。
    """

    data: dict[str, Any]
    warnings: list[str]
    format_version: str
    parser_version: str
    geometry: dict[str, Any]
    geometry_path: list[str | int]

    def __init__(self, data: dict[str, Any], geometry_name: str = ""):
        self.data = data
        self.warnings = []
        self.format_version, self.parser_version = self._load_format_version(data)
        geometry, geometry_path = self._load_geometry(geometry_name, self.data)

        self.description = self._load_description(geometry, geometry_path)
        self.bones = self._load_bones(
            geometry['bones'], geometry_path + ['bones'])

    def append_warning(self, warning: str, json_path: List[Union[str, int]]):
        nice_path = '->'.join([str(i) for i in json_path])
        self.warnings.append(f'{nice_path}::{warning}')

    def _error_level_handler(
            self, message: str,
            error_level: ErrorLevel = ErrorLevel.ERROR):
        if error_level == ErrorLevel.ERROR:
            raise ImporterException(message)
        self.warnings.append(message)

    def _assert_vector_type(
            self, name: str, obj: Any, length: int, types: Tuple[type, ...],
            json_path: List[str | int],
            error_level: ErrorLevel = ErrorLevel.ERROR,
            more: str = "") -> bool:
        if not isinstance(obj, list):
            nice_path = '->'.join([str(i) for i in json_path])
            msg = f'{nice_path}::{name} is not a list.'
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        obj = cast(List, obj)
        if not len(obj) == length:
            nice_path = '->'.join([str(i) for i in json_path])
            msg = (f'{nice_path}::{name} has invalid length '
                   f'{len(obj)} != {length}.')
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        if not all(isinstance(i, types) for i in obj):
            nice_path = '->'.join([str(i) for i in json_path])
            msg = f'{nice_path}::{name} is not instance of List[{types}].'
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        return True

    def _assert_required_keys(
            self, what: str, has_keys: Set[str], required_keys: Set[str],
            json_path: List[str | int],
            error_level: ErrorLevel = ErrorLevel.ERROR,
            more: str = "") -> bool:
        missing_keys = required_keys - has_keys
        if len(missing_keys) != 0:
            nice_path = '->'.join([str(i) for i in json_path])
            msg = f'{nice_path}::{what} is missing properties: {missing_keys}.'
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        return True

    def _assert_type(
            self, name: str, obj: Any, types: Tuple[Any, ...],
            json_path: List[str | int],
            error_level: ErrorLevel = ErrorLevel.ERROR,
            more: str = "") -> bool:
        if not isinstance(obj, types):
            nice_path = '->'.join([str(i) for i in json_path])
            if len(types) == 1:
                msg = (f'{nice_path}::{name} ({type(name)}) is not instance of '
                       f'{types[0]}.')
                if more:
                    msg += f' {more}'
                self._error_level_handler(msg, error_level)
            else:
                msg = (
                    f'{nice_path}::{name} ({type(name)}) is not instance of '
                    f'any of the acceptable types: {types}.')
                if more:
                    msg += f' {more}'
                self._error_level_handler(msg, error_level)
            return False
        return True

    def _assert_acceptable_keys(
            self, what: str, has_keys: Set[str], accepted_keys: Set[str],
            json_path: List[str | int],
            error_level: ErrorLevel = ErrorLevel.ERROR,
            more: str = "") -> bool:
        additional_keys = has_keys - accepted_keys
        nice_path = '->'.join([str(i) for i in json_path])
        if len(additional_keys) > 1:
            msg = (f'{nice_path}::{what} has unexpected properties: '
                   f'{", ".join(additional_keys)}.')
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        if len(additional_keys) == 1:
            msg = (f'{nice_path}::{what} has unexpected '
                   f'property: {additional_keys.pop()}.')
            if more:
                msg += f' {more}'
            self._error_level_handler(msg, error_level)
            return False
        return True

    # ── 格式版本 ──────────────────────────────────────────────

    def _load_format_version(self, data: Dict[str, Any]) -> Tuple[str, str]:
        if 'format_version' in data:
            parser_version = pick_version_parser(
                ('1.16.0', '1.12.0', '1.8.0'), data['format_version'])
            true_format_version = data['format_version']
        elif 'minecraft:geometry' in data:  # Based on files structure
            parser_version = '1.16.0'
            true_format_version = '1.16.0'
        else:  # Based on files structure
            parser_version = '1.8.0'
            true_format_version = '1.8.0'

        if parser_version in ('1.16.0', '1.12.0'):
            self._assert_required_keys(
                'model file', set(data.keys()),
                {'minecraft:geometry'}, [])
            self._assert_acceptable_keys(
                'model file', set(data.keys()),
                {'minecraft:geometry', 'format_version', 'cape'}, [],
                ErrorLevel.WARNING)
            return true_format_version, parser_version
        if parser_version == '1.8.0':
            # All geometries must start with geometry.
            for k in data.keys():
                if not (k.startswith('geometry.') or k in ['debug', 'format_version']):
                    self.append_warning(
                        "Invalid geomtetry name. All 1.8.0 model names must "
                        "start with 'geometry.' prefix.", [k])
            return true_format_version, parser_version
        raise ImporterException('Unsupported format version')

    # ── geometry ──────────────────────────────────────────────

    def _load_geometry(
            self, geometry_name: str,
            data: Any) -> Tuple[Dict[str, Any], List[str | int]]:
        full_geometry_name = geometry_name
        if self.parser_version in ('1.16.0', '1.12.0'):
            result = None
            geometries = data['minecraft:geometry']
            path: List[str | int] = ['minecraft:geometry']
            self._assert_type('geometries', geometries, (list,), path)

            # 同时尝试带/不带 geometry. 前缀的名字
            for full_geometry_name in [geometry_name,
                                       f'geometry.{geometry_name}']:
                for i, geometry in enumerate(geometries):
                    path = ['minecraft:geometry', i]
                    if not self._assert_type(
                            'geometry', geometry, (dict,), path,
                            ErrorLevel.WARNING):
                        continue
                    if not self._assert_required_keys(
                            'geometry', set(geometry.keys()),
                            {'description', 'bones'}, path,
                            ErrorLevel.WARNING):
                        continue
                    self._assert_acceptable_keys(
                        'geometry', set(geometry.keys()),
                        {'description', 'bones'}, path, ErrorLevel.WARNING)
                    desc = geometry['description']
                    if 'identifier' not in desc:
                        self.append_warning(
                            "description is missing identifier", path)
                        continue
                    identifier = desc['identifier']
                    if full_geometry_name == '' and result is None:
                        result = geometry, path
                    elif full_geometry_name == identifier:
                        result = geometry, path
                if result is not None:
                    return result
            raise ImporterException(
                f'Unable to find geometry called {full_geometry_name}')

        if self.parser_version == '1.8.0':
            result = None
            geometries = data
            path = []
            self._assert_type('geometries', geometries, (dict,), path)
            for full_geometry_name in [geometry_name,
                                       f'geometry.{geometry_name}']:
                for k, geometry in geometries.items():
                    if k in ('format_version', 'debug'):
                        continue
                    path = [k]
                    if not self._assert_type(
                            'geometry', geometry, (dict,), path,
                            ErrorLevel.WARNING):
                        continue
                    self._assert_acceptable_keys(
                        'geometry', set(geometry.keys()),
                        {"debug", "visible_bounds_width",
                         "visible_bounds_height", "visible_bounds_offset",
                         "texturewidth", "textureheight", "cape", "bones"},
                        path, ErrorLevel.WARNING)
                    identifier = k
                    if full_geometry_name == '' and result is None:
                        result = geometry, path
                    elif full_geometry_name == identifier:
                        result = geometry, path
                if result is not None:
                    return result
            raise ImporterException(
                f'Unable to find geometry called {full_geometry_name}')
        raise ImporterException(
            f'Unsupported format version: {self.format_version}')

    # ── description ───────────────────────────────────────────

    def _load_description(
            self, geometry: Any,
            geometry_path: List[str | int]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "texture_width": 64,
            "texture_height": 64,
            "visible_bounds_offset": [0.0, 0.0, 0.0],
            "visible_bounds_width": 1,
            "visible_bounds_height": 1,
        }
        if self.parser_version in ('1.16.0', '1.12.0'):
            desc = geometry['description']
            path = geometry_path + ['description']

            self._assert_required_keys(
                'description', set(desc.keys()), {'identifier'}, path)
            acceptable_keys = {
                'identifier', 'texture_width', 'texture_height',
                'visible_bounds_offset', 'visible_bounds_width',
                'visible_bounds_height'}
            self._assert_acceptable_keys(
                'description', set(desc.keys()), acceptable_keys, path,
                ErrorLevel.WARNING)

            self._assert_type(
                'identifier', desc['identifier'], (str,),
                geometry_path + ['identifier'])
            result['identifier'] = desc['identifier']
            for what in ('texture_width', 'texture_height'):
                if what in desc:
                    obj, obj_path = desc[what], geometry_path + [what]
                    success = self._assert_type(
                        what, obj, (int, float), obj_path, ErrorLevel.WARNING,
                        more="Replaced with default value: 64.")
                    success = success and self._assert_type(
                        what, obj, (int,), obj_path, ErrorLevel.WARNING,
                        more="Rounded down to nearest integer.")
                    if success:
                        result[what] = int(desc[what])
            if 'visible_bounds_offset' in desc:
                what = 'visible_bounds_offset'
                obj, obj_path = desc[what], geometry_path + [what]
                success = self._assert_vector_type(
                    what, obj, 3, (int, float), obj_path, ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0].")
                if success:
                    result[what] = desc[what]
            for what in ('visible_bounds_width', 'visible_bounds_height'):
                if what in desc:
                    obj, obj_path = desc[what], geometry_path + [what]
                    success = self._assert_type(
                        what, obj, (int, float), obj_path, ErrorLevel.WARNING,
                        more="Replaced with default value: 1.")
                    if success:
                        result[what] = desc[what]
            return result
        if self.parser_version == '1.8.0':
            desc = geometry
            path = geometry_path

            acceptable_keys = {
                "debug", "visible_bounds_width",
                "visible_bounds_height", "visible_bounds_offset",
                "texturewidth", "textureheight", "cape", "bones"}
            self._assert_acceptable_keys(
                'geometry', set(desc.keys()), acceptable_keys, path,
                ErrorLevel.WARNING)

            self._assert_type(
                'identifier', path[-1], (str,),
                geometry_path + ['identifier'])
            result['identifier'] = path[-1]
            if 'debug' in desc:
                self.append_warning(
                    "Debug property is not supported. Ignored.",
                    geometry_path + ["debug"])
            for what, what_new in (
                    ('texturewidth', 'texture_width'),
                    ('textureheight', 'texture_height')):
                if what in desc:
                    success = self._assert_type(
                        what, desc[what], (int, float),
                        geometry_path + [what], ErrorLevel.WARNING,
                        more="Replaced with default value: 64.")
                    success = success and self._assert_type(
                        what, desc[what], (int,),
                        geometry_path + [what], ErrorLevel.WARNING,
                        more="Rounded down to nearest integer.")
                    if success:
                        result[what_new] = int(desc[what])
            if 'visible_bounds_offset' in desc:
                self._assert_vector_type(
                    'visible_bounds_offset', desc['visible_bounds_offset'], 3,
                    (int, float), geometry_path + ['visible_bounds_offset'])
                result['visible_bounds_offset'] = desc['visible_bounds_offset']
            for what in ('visible_bounds_width', 'visible_bounds_height'):
                if what in desc:
                    obj, obj_path = desc[what], geometry_path + [what]
                    success = self._assert_type(
                        what, obj, (int, float), obj_path, ErrorLevel.WARNING,
                        more="Replaced with default value: 1.")
                    if success:
                        result[what] = desc[what]
            return result
        raise ImporterException('Unsupported format version')

    # ── bones / cubes ─────────────────────────────────────────

    def _load_bones(
            self, bones: Any, bones_path: List[str | int]
    ) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        if self.parser_version in ('1.16.0', '1.12.0', '1.8.0'):
            self._assert_type('bones property', bones, (list,), bones_path)
            for i, bone in enumerate(bones):
                bone_path = bones_path + [i]
                result.append(self._load_bone(bone, bone_path))
            return result
        raise ImporterException('Unsupported format version')

    def _load_bone(
            self, bone: Any, bone_path: List[str | int]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "parent": None,
            "pivot": [0, 0, 0],
            "rotation": [0, 0, 0],
            "mirror": False,
            "inflate": 0.0,
            "debug": False,
            "cubes": [],
            "locators": {},
            "poly_mesh": None,
            "texture_meshes": [],
            "binding": None,
        }
        if self.parser_version in ('1.16.0', '1.12.0'):
            self._assert_type('bone', bone, (dict,), bone_path)

            self._assert_required_keys('bone', set(bone.keys()), {'name'},
                                       bone_path)
            acceptable_keys = {
                'name', 'parent', 'pivot', 'rotation', 'mirror', 'inflate',
                'cubes', 'locators', 'poly_mesh'}
            if self.parser_version == '1.16.0':
                acceptable_keys.add('binding')
            self._assert_acceptable_keys(
                'bone', set(bone.keys()), acceptable_keys, bone_path,
                ErrorLevel.WARNING)

            if 'name' in bone:
                self._assert_type(
                    'name', bone['name'], (str,), bone_path + ['name'])
                result['name'] = bone['name']
            if 'binding' in bone:
                success = self._assert_type(
                    'binding', bone['binding'], (str,),
                    bone_path + ['binding'], ErrorLevel.WARNING,
                    more="Skipped.")
                if success:
                    result['binding'] = bone['binding']
            if 'parent' in bone:
                success = self._assert_type(
                    'parent', bone['parent'], (str,), bone_path + ['parent'],
                    ErrorLevel.WARNING, more="Skipped.")
                if success:
                    if 'name' in bone and bone['name'] == bone['parent']:
                        self.append_warning(
                            f"Bone {bone['name']} is parent is itself."
                            " Skipped.", bone_path + ['parent'])
                    else:
                        result['parent'] = bone['parent']
            if 'pivot' in bone:
                success = self._assert_vector_type(
                    'pivot', bone['pivot'], 3, (int, float),
                    bone_path + ['pivot'], ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0].")
                if success:
                    result['pivot'] = bone['pivot']
            if 'rotation' in bone:
                success = self._assert_vector_type(
                    'rotation', bone['rotation'], 3, (int, float),
                    bone_path + ['rotation'], ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0].")
                if success:
                    result['rotation'] = bone['rotation']
            if 'mirror' in bone:
                success = self._assert_type(
                    'mirror', bone['mirror'], (bool,), bone_path + ['mirror'],
                    ErrorLevel.WARNING,
                    more="Replaced with default value: false.")
                if success:
                    result['mirror'] = bone['mirror']
            if 'inflate' in bone:
                success = self._assert_type(
                    'inflate', bone['inflate'], (float, int),
                    bone_path + ['inflate'], ErrorLevel.WARNING,
                    more="Skipped.")
                if success:
                    result['inflate'] = bone['inflate']
            if 'debug' in bone:
                self.append_warning(
                    "Debug property is not supported. Ignored.",
                    bone_path + ["debug"])
            if 'cubes' in bone:
                # default mirror for cube is the bones mirror property
                result['cubes'] = self._load_cubes(
                    bone['cubes'], bone_path + ['cubes'], result['mirror'],
                    result['inflate'])
            if 'locators' in bone:
                result['locators'] = self._load_locators(
                    bone['locators'], bone_path + ['locators'])
            if 'poly_mesh' in bone:
                result['poly_mesh'] = self._load_poly_mesh(
                    bone['poly_mesh'], bone_path + ['poly_mesh'])
            return result
        if self.parser_version == '1.8.0':
            self._assert_type('bone', bone, (dict,), bone_path)

            self._assert_required_keys(
                'bone', set(bone.keys()), {'name'}, bone_path)
            acceptable_keys = {
                'name', 'parent', 'pivot', 'rotation',
                'mirror', 'inflate', 'cubes', 'locators',
                'poly_mesh'}
            self._assert_acceptable_keys(
                'bone', set(bone.keys()), acceptable_keys, bone_path,
                ErrorLevel.WARNING)

            if 'name' in bone:
                self._assert_type(
                    'name', bone['name'], (str,), bone_path + ['name'])
                result['name'] = bone['name']
            if 'parent' in bone:
                success = self._assert_type(
                    'parent', bone['parent'], (str,), bone_path + ['parent'],
                    ErrorLevel.WARNING, more="Skipped.")
                if success:
                    result['parent'] = bone['parent']
            if 'pivot' in bone:
                success = self._assert_vector_type(
                    'pivot', bone['pivot'], 3, (int, float),
                    bone_path + ['pivot'], ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0].")
                if success:
                    result['pivot'] = bone['pivot']
            if 'rotation' in bone:
                success = self._assert_vector_type(
                    'rotation', bone['rotation'], 3, (int, float),
                    bone_path + ['rotation'], ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0].")
                if success:
                    result['rotation'] = bone['rotation']
            if 'mirror' in bone:
                success = self._assert_type(
                    'mirror', bone['mirror'], (bool,), bone_path + ['mirror'],
                    ErrorLevel.WARNING,
                    more="Replaced with default value: false.")
                if success:
                    result['mirror'] = bone['mirror']
            if 'inflate' in bone:
                success = self._assert_type(
                    'inflate', bone['inflate'], (float, int),
                    bone_path + ['inflate'], ErrorLevel.WARNING,
                    more="Skipped.")
                if success:
                    result['inflate'] = bone['inflate']
            if 'cubes' in bone:
                result['cubes'] = self._load_cubes(
                    bone['cubes'], bone_path + ['cubes'], result['mirror'],
                    result['inflate'])
            if 'locators' in bone:
                result['locators'] = self._load_locators(
                    bone['locators'], bone_path + ['locators'])
            if 'poly_mesh' in bone:
                result['poly_mesh'] = self._load_poly_mesh(
                    bone['poly_mesh'], bone_path + ['poly_mesh'])
            return result
        raise ImporterException('Unsupported format version')

    def _create_default_uv(
            self, size: Vector3d, mirror: bool,
            uv: Vector2d = (0.0, 0.0)) -> Dict[str, Any]:
        """基于尺寸/镜像/起点生成 Bedrock 默认 UV 展开（mcblend 原版布局）。"""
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

    def _load_cubes(
            self, cubes: Any, cubes_path: List[Any], default_mirror: bool,
            default_inflate: float) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        if self.parser_version in ('1.16.0', '1.12.0', '1.8.0'):
            if not self._assert_type(
                    'cubes property', cubes, (list,),
                    cubes_path, ErrorLevel.WARNING, more="Skipped."):
                return result
            for i, cube in enumerate(cubes):
                cube_path = cubes_path + [i]
                result.append(
                    self._load_cube(
                        cube, cube_path, default_mirror, default_inflate))
            return result
        raise ImporterException('Unsupported format version')

    def _load_cube(
            self, cube: Any, cube_path: List[str | int], default_mirror: bool,
            default_inflate: float) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "origin": (0, 0, 0),
            "size": (0, 0, 0),
            "rotation": (0, 0, 0),
            "pivot": (0, 0, 0),
            "inflate": default_inflate,
            "mirror": default_mirror,
            # 默认 UV 在 return 前按尺寸/镜像生成
            "uv": None,
        }
        if self.parser_version in ('1.16.0', '1.12.0'):
            self._assert_type('cube', cube, (dict,), cube_path)
            # {} is a valid cube (no required keys)
            acceptable_keys = {
                "mirror", "inflate", "pivot", "rotation", "origin",
                "size", "uv"}
            self._assert_acceptable_keys(
                'cube', set(cube.keys()), acceptable_keys, cube_path,
                ErrorLevel.WARNING)
            for k in ('origin', 'size', 'rotation', 'pivot'):
                if k in cube:
                    success = self._assert_vector_type(
                        k, cube[k], 3, (int, float),
                        cube_path + [k], ErrorLevel.WARNING,
                        more="Replaced with default value: [0, 0, 0]")
                    if success:
                        result[k] = cube[k]
            if 'inflate' in cube:
                success = self._assert_type(
                    'inflate', cube['inflate'], (int, float),
                    cube_path + ['inflate'], ErrorLevel.WARNING,
                    more="Replaced with default value.")
                if success:
                    result['inflate'] = cube['inflate']
            if 'mirror' in cube:
                success = self._assert_type(
                    'mirror', cube['mirror'], (bool,), cube_path + ['mirror'],
                    ErrorLevel.WARNING, more="Replaced with default value.")
                if success:
                    result['mirror'] = cube['mirror']
            if 'uv' in cube:
                success = self._assert_type(
                    'uv', cube['uv'], (list, dict),
                    cube_path + ['uv'], ErrorLevel.WARNING,
                    more="Replaced with default value.")
                if success:
                    if isinstance(cube['uv'], dict):
                        result['uv'] = self._load_uv(
                            cube['uv'], cube_path + ['uv'],
                            cast(Vector3d, tuple(result['size'])))
                    elif isinstance(cube['uv'], list):
                        success = self._assert_vector_type(
                            'uv', cube['uv'], 2, (int, float),
                            cube_path + ['uv'], ErrorLevel.WARNING,
                            more="Replaced with default value.")
                        if success:
                            result['uv'] = self._create_default_uv(
                                cast(Vector3d, tuple(result['size'])),
                                result['mirror'],
                                cast(Vector2d, tuple(cube['uv'])))
            if result['uv'] is None:
                result['uv'] = self._create_default_uv(
                    cast(Vector3d, tuple(result['size'])),
                    result['mirror'])
            return result
        if self.parser_version == '1.8.0':
            self._assert_type('cube', cube, (dict,), cube_path)
            acceptable_keys = {"origin", "size", "uv", "inflate", "mirror"}
            self._assert_acceptable_keys(
                'cube', set(cube.keys()), acceptable_keys, cube_path,
                ErrorLevel.WARNING)
            for k in ('origin', 'size'):
                if k in cube:
                    success = self._assert_vector_type(
                        k, cube[k], 3, (int, float),
                        cube_path + [k], ErrorLevel.WARNING,
                        more="Replaced with default value: [0, 0, 0]")
                    if success:
                        result[k] = cube[k]
            if 'inflate' in cube:
                success = self._assert_type(
                    'inflate', cube['inflate'], (int, float),
                    cube_path + ['inflate'], ErrorLevel.WARNING,
                    more="Replaced with default value.")
                if success:
                    result['inflate'] = cube['inflate']
            if 'mirror' in cube:
                success = self._assert_type(
                    'mirror', cube['mirror'], (bool,), cube_path + ['mirror'],
                    ErrorLevel.WARNING, more="Replaced with default value.")
                if success:
                    result['mirror'] = cube['mirror']
            if 'uv' in cube:
                success = self._assert_type(
                    'uv', cube['uv'], (list,), cube_path + ['uv'],
                    ErrorLevel.WARNING, more="Replaced with default value.")
                success = success and self._assert_vector_type(
                    'uv', cube['uv'], 2, (int, float), cube_path + ['uv'],
                    ErrorLevel.WARNING, more="Replaced with default value.")
                if success:
                    result['uv'] = self._create_default_uv(
                        cast(Vector3d, tuple(result['size'])),
                        result['mirror'],
                        cast(Vector2d, tuple(cube['uv'])))
            if result['uv'] is None:
                result['uv'] = self._create_default_uv(
                    cast(Vector3d, tuple(result['size'])),
                    result['mirror'])
            return result
        raise ImporterException('Unsupported format version')

    def _load_uv(
            self, uv: Any, uv_path: List[str | int],
            cube_size: Vector3d) -> Dict[str, Any]:
        width, height, depth = cube_size

        def _face(size: Vector2d, uv: Vector2d):
            return {"uv_size": size, "uv": uv}

        result = {
            # 纹理外的面不可见，导出时跳过
            "north": _face((0, 0), (0, -1)),
            "south": _face((0, 0), (0, -1)),
            "east": _face((0, 0), (0, -1)),
            "west": _face((0, 0), (0, -1)),
            "up": _face((0, 0), (0, -1)),
            "down": _face((0, 0), (0, -1)),
        }
        if self.parser_version in ('1.16.0', '1.12.0'):
            success = self._assert_type(
                'uv', uv, (dict,), uv_path, ErrorLevel.WARNING,
                more="Replaced with default value.")
            if not success:
                return result
            acceptable_keys = {"north", "south", "east", "west", "up", "down"}
            self._assert_acceptable_keys(
                'uv', set(uv.keys()), acceptable_keys, uv_path,
                ErrorLevel.WARNING)
            sides = (
                ("north", (depth, height)),
                ("south", (width, height)),
                ("east", (depth, height)),
                ("west", (width, height)),
                ("up", (width, depth)),
                ("down", (width, depth)),
            )
            for k, dimensions in sides:
                if k in uv:
                    result[k] = self._load_uv_face(
                        uv[k], uv_path + [k],
                        cast(Vector2d, tuple(dimensions)))
            return result
        raise ImporterException('Unsupported format version')

    def _load_uv_face(
            self, uv_face: Any, uv_face_path: List[str | int],
            default_size: Vector2d) -> Dict[str, Any]:
        result = {"uv_size": default_size, "uv": [0, 0]}
        if self.parser_version in ('1.16.0', '1.12.0'):
            success = self._assert_type(
                'uv_face', uv_face, (dict,), uv_face_path,
                ErrorLevel.WARNING, more="Replaced with default value.")
            if not success:
                return result
            self._assert_required_keys(
                'uv', set(uv_face.keys()), {'uv'}, uv_face_path,
                ErrorLevel.WARNING, more="Replaced with default value [0, 0]")
            self._assert_acceptable_keys(
                'uv_face', set(uv_face.keys()), {"uv", "uv_size"},
                uv_face_path, ErrorLevel.WARNING)
            success = self._assert_vector_type(
                'uv', uv_face['uv'], 2, (int, float),
                uv_face_path + ['uv'], error_level=ErrorLevel.WARNING,
                more="Replaced with default value [0, 0]")
            if success:
                result["uv"] = uv_face["uv"]
            if "uv_size" in uv_face:
                success = self._assert_vector_type(
                    'uv_size', uv_face['uv_size'], 2, (int, float),
                    uv_face_path + ['uv_size'], ErrorLevel.WARNING,
                    more=f"Replaced with default value {default_size}")
                if success:
                    result["uv_size"] = uv_face["uv_size"]
            return result
        raise ImporterException('Unsupported format version')

    # ── poly_mesh ─────────────────────────────────────────────

    def _load_poly_mesh(
            self, poly_mesh: Any,
            poly_mesh_path: List[str | int]) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            'normalized_uvs': False,
            'positions': [],
            'normals': [],
            'uvs': [],
            'polys': [],  # 'tri_list' / 'quad_list' / list with data
        }
        if self.parser_version in ('1.16.0', '1.12.0', '1.8.0'):
            success = self._assert_type(
                'poly_mesh', poly_mesh, (dict,), poly_mesh_path,
                ErrorLevel.WARNING, more="Replaced with default value.")
            if not success:
                return result
            # {} is a valid poly_mesh except for the required "polys"
            success = self._assert_required_keys(
                'poly_mesh', set(poly_mesh.keys()), {'polys'},
                poly_mesh_path, ErrorLevel.WARNING,
                more="Replaced with default value.")
            if not success:
                return result
            acceptable_keys = {
                "normalized_uvs", "positions", "normals", "uvs", "polys"}
            self._assert_acceptable_keys(
                'poly_mesh', set(poly_mesh.keys()), acceptable_keys,
                poly_mesh_path, ErrorLevel.WARNING)
            if 'normalized_uvs' in poly_mesh:
                success = self._assert_type(
                    'normalized_uvs', poly_mesh['normalized_uvs'], (bool,),
                    poly_mesh_path + ['normalized_uvs'], ErrorLevel.WARNING,
                    more="Replaced with default value: false")
                if success:
                    result['normalized_uvs'] = poly_mesh['normalized_uvs']
            if 'positions' in poly_mesh:
                positions = poly_mesh['positions']
                positions_path = poly_mesh_path + ['position']
                success = self._assert_type(
                    'positions', positions, (list,), positions_path,
                    ErrorLevel.WARNING, more="Ignored.")
                if success:
                    for position_id, position in enumerate(positions):
                        success = self._assert_vector_type(
                            'position', position, 3, (float, int),
                            positions_path + [position_id],
                            ErrorLevel.WARNING,
                            more="Ignored entire polymesh positions list.")
                        if not success:
                            result['positions'] = []
                            break
                        result['positions'].append(tuple(position))
            if 'normals' in poly_mesh:
                normals = poly_mesh['normals']
                normals_path = poly_mesh_path + ['normal']
                success = self._assert_type(
                    'normals', normals, (list,), normals_path,
                    ErrorLevel.WARNING, more="Ignored.")
                if success:
                    for normal_id, normal in enumerate(normals):
                        success = self._assert_vector_type(
                            'normal', normal, 3, (float, int),
                            normals_path + [normal_id], ErrorLevel.WARNING,
                            more="Ignored entire polymesh normals list.")
                        if not success:
                            result['normals'] = []
                            break
                        result['normals'].append(tuple(normal))
            if 'uvs' in poly_mesh:
                uvs = poly_mesh['uvs']
                uvs_path = poly_mesh_path + ['uv']
                success = self._assert_type(
                    'uvs', uvs, (list,), uvs_path, ErrorLevel.WARNING,
                    more="Ignored.")
                if success:
                    for uv_id, uv in enumerate(uvs):
                        self._assert_vector_type(
                            'uv', uv, 2, (float, int),
                            uvs_path + [uv_id], ErrorLevel.WARNING,
                            more="Ignored entire polymesh uvs list.")
                        if not success:
                            result['uvs'] = []
                            break
                        result['uvs'].append(tuple(uv))
            self._assert_type(
                'polys', poly_mesh['polys'], (str, list),
                poly_mesh_path + ['polys'])
            if isinstance(poly_mesh['polys'], str):
                result['polys'] = self._create_default_polys(
                    poly_mesh['polys'],
                    result['positions'], result['normals'], result['uvs'],
                    poly_mesh_path)
            elif isinstance(poly_mesh['polys'], list):
                polys_path = poly_mesh_path + ['polys']
                for poly_id, poly in enumerate(poly_mesh['polys']):
                    curr_result_poly: List[Vector3di] = []
                    poly_path = polys_path + [poly_id]
                    success = self._assert_type(
                        'poly', poly, (list,), poly_path, ErrorLevel.WARNING,
                        more="Ignored polygon.")
                    if not success:
                        continue
                    result['polys'].append(curr_result_poly)
                    for poly_vertex_id, poly_vertex in enumerate(poly):
                        success = self._assert_vector_type(
                            'vertex', poly_vertex, 3, (int,),
                            poly_path + [poly_vertex_id],
                            ErrorLevel.WARNING,
                            more="Replaced with default value: [0, 0, 0]")
                        if success:
                            curr_result_poly.append(tuple(poly_vertex))
                        else:
                            curr_result_poly.append((0, 0, 0))
            return result
        raise ImporterException('Unsupported format version')

    def _create_default_polys(
            self, grouping_mode: str, positions: List[List[float]],
            normals: List[List[float]], uvs: List[List[float]],
            poly_mesh_path: List[str | int]) -> List[List[List[int]]]:
        if grouping_mode == 'tri_list':
            group_size = 3
        elif grouping_mode == 'quad_list':
            group_size = 4
        else:
            raise ImporterException(
                f'{poly_mesh_path + ["polys"]}::{"polys"} is not an a list of '
                'polys or a literal string "quad_list" or "tri_list"')
        pos_length = len(positions)
        if not pos_length == len(normals) == len(uvs):
            raise ImporterException(
                f'{poly_mesh_path}::"positions", "normals" and "uvs" are not '
                'the same lengths. They must be the same lengths in '
                '"tri_list" and "quad_list" polys grouping mode.')
        if not pos_length % group_size == 0:
            raise ImporterException(
                f'{poly_mesh_path}::"positions" list length must be '
                f'divisible by {group_size} when you use grouping mode: '
                f'{grouping_mode}.')
        result = np.repeat(
            range(pos_length), 3
        ).reshape(-1, group_size, 3).tolist()
        return result

    # ── locators ──────────────────────────────────────────────

    def _load_locators(
            self, locators: Any,
            locators_path: List[str | int]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        if self.parser_version in ['1.16.0', '1.12.0', '1.8.0']:
            success = self._assert_type(
                'locators property', locators, (dict,), locators_path,
                ErrorLevel.WARNING, more="Ignored.")
            if not success:
                return result
            for i, locator in locators.items():
                locator_path = locators_path + [i]
                result[i] = self._load_locator(locator, locator_path)
            return result
        raise ImporterException('Unsupported format version')

    def _load_locator(
            self, locator: Any, locator_path: List[str | int]) -> Any:
        if self.parser_version in ['1.16.0', '1.12.0']:
            result: Dict[str, Any] = {"offset": [0, 0, 0],
                                      "rotation": [0, 0, 0]}
            if isinstance(locator, list):
                success = self._assert_vector_type(
                    'locator', locator, 3, (int, float), locator_path,
                    ErrorLevel.WARNING,
                    more="Replaced with default value: [0, 0, 0]")
                if not success:
                    return result
                return {"offset": locator, "rotation": [0, 0, 0]}
            if isinstance(locator, dict):
                self._assert_acceptable_keys(
                    'locator', set(locator.keys()), {'offset', 'rotation'},
                    locator_path, ErrorLevel.WARNING)
                if "offset" in locator:
                    success = self._assert_vector_type(
                        'offset', locator['offset'], 3, (int, float),
                        locator_path + ['offset'], ErrorLevel.WARNING,
                        more="Replaced with default value: [0, 0, 0]")
                    if success:
                        result["offset"] = locator["offset"]
                if "rotation" in locator:
                    success = self._assert_vector_type(
                        'rotation', locator['rotation'], 3, (int, float),
                        locator_path + ['rotation'], ErrorLevel.WARNING,
                        more="Replaced with default value: [0, 0, 0]")
                    if success:
                        result["rotation"] = locator["rotation"]
                return result
            self.append_warning(
                'locator is not a list or dict. Replaced with default value.',
                locator_path)
            return result
        if self.parser_version == '1.8.0':
            success = self._assert_vector_type(
                'locator', locator, 3, (int, float), locator_path,
                ErrorLevel.WARNING,
                more="Replaced with default value: [0, 0, 0]")
            if not success:
                return {"offset": [0, 0, 0], "rotation": [0, 0, 0]}
            return {"offset": locator, "rotation": [0, 0, 0]}
        raise ImporterException('Unsupported format version')


# ── Import* 数据类（mcblend importer.py 原版） ──────────────────────────────


class ImportLocator:
    def __init__(self, name: str, position: Vector3d, rotation: Vector3d):
        self.name = name
        self.position = position
        self.rotation = rotation
        self.blend_empty = None


class ImportCube:
    def __init__(self, data: Dict[str, Any]):
        self.blend_cube = None
        self.uv = data['uv']
        self.mirror = data['mirror']
        self.inflate = data['inflate']
        self.origin = tuple(data['origin'])
        self.pivot = tuple(data['pivot'])
        self.size = tuple(data['size'])
        self.rotation = tuple(data['rotation'])


class ImportPolyMesh:
    def __init__(self, data: Dict[str, Any]):
        self.blend_object = None
        self.normalized_uvs = data['normalized_uvs']
        self.positions = data['positions']
        self.normals = data['normals']
        self.uvs = data['uvs']
        self.polys = data['polys']


class ImportBone:
    def __init__(self, data: Dict[str, Any]):
        self.blend_empty = None
        locators: List[ImportLocator] = []
        for k, v in data['locators'].items():
            locators.append(
                ImportLocator(k, v['offset'], v['rotation']))
        import_cubes: List[ImportCube] = []
        for cube in data['cubes']:
            import_cubes.append(ImportCube(cube))
        self.name = data['name']
        self.parent = data['parent']
        self.binding = data['binding']
        self.cubes = import_cubes
        self.poly_mesh = None
        if data['poly_mesh'] is not None:
            self.poly_mesh = ImportPolyMesh(data['poly_mesh'])
        self.locators = locators
        self.pivot = tuple(data['pivot'])
        self.rotation = tuple(data['rotation'])
        self.mirror = data['mirror']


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


def _mc_translate(obj: Any, mctranslation: Vector3d, mcsize: Vector3d,
                  mcpivot: Vector3d):
    """顶点整体平移：`(translation - pivot + size/2)` swap / S（mcblend 原版）。"""
    import mathutils
    pivot_offset = mathutils.Vector(mc_vec(mcpivot)) / MINECRAFT_SCALE_FACTOR
    size_offset = mathutils.Vector(
        np.array(mcsize)[[0, 2, 1]] / 2) / MINECRAFT_SCALE_FACTOR
    translation = mathutils.Vector(
        mc_vec(mctranslation)) / MINECRAFT_SCALE_FACTOR
    for vertex in obj.data.vertices:
        vertex.co += (translation - pivot_offset + size_offset)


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
    """应用 MC 旋转（度）到对象的 rotation_euler：Euler((rx, rz, -ry) rad, 'XZY')。"""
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


# ── ImportGeometry：几何装配（mcblend importer.py 原版） ─────────────────────


class ImportGeometry:
    """代表导入中的整个 Minecraft geometry。

    :param loader: 已解析的 ModelLoader（含 description / bones 默认值）。
    """

    identifier: str
    texture_width: int
    texture_height: int
    visible_bounds_offset: Vector3d
    visible_bounds_width: float
    visible_bounds_height: float
    bones: Dict[str, ImportBone]
    uv_converter: CoordinatesConverter

    def __init__(self, loader: ModelLoader):
        self.identifier = loader.description['identifier']
        self.texture_width = int(loader.description['texture_width'])
        self.texture_height = int(loader.description['texture_height'])
        self.visible_bounds_offset = loader.description[
            'visible_bounds_offset']
        self.visible_bounds_width = loader.description['visible_bounds_width']
        self.visible_bounds_height = loader.description[
            'visible_bounds_height']
        self.bones = {}
        self.uv_converter = CoordinatesConverter(
            np.array([[0, self.texture_width], [0, self.texture_height]]),
            np.array([[0, 1], [1, 0]]))
        for bone in loader.bones:
            import_bone = ImportBone(bone)
            self.bones[import_bone.name] = import_bone

    def build_with_empties(self, context: Any) -> None:
        """真实 Blender：用 Empty 表示 bone 构建场景（mcblend 原版流程）。

        bone = SPHERE Empty（半径 0.2）；cube = primitive cube 顶点式重建；
        poly_mesh / locator 支持。顺序：创建 → keep-transform parenting →
        最后统一旋转。

        无 armature 容器（偏离 mcblend 原版：其 armature 无骨骼且 bones 不挂
        它，仅存自定义属性——用户决策去掉，bone 全用场景级 Empty，
        与同步按钮结构一致）。
        """
        import bpy

        # 1. 创建对象并设置枢轴
        for bone in self.bones.values():
            bpy.ops.object.empty_add(
                type='SPHERE', location=[0, 0, 0], radius=0.2)
            bone_obj: Any = context.object
            bone.blend_empty = bone_obj
            _mc_pivot(bone_obj, bone.pivot)
            bone_obj.name = bone.name
            for cube in bone.cubes:
                bpy.ops.mesh.primitive_cube_add(
                    size=1, enter_editmode=False, location=[0, 0, 0])
                cube_obj: Any = context.object
                cube.blend_cube = cube_obj

                # UV 必须在几何变换前设置（bound_box 采样依赖未变换网格）
                if cube_obj.data.uv_layers.active is None:
                    raise ImporterException('No UV layer found in the cube!')
                _set_uv(
                    self.uv_converter,
                    CubePolygons.build(cube_obj, cube.mirror),
                    cube.uv, cube_obj.data.uv_layers.active)

                _mc_set_size(cube_obj, cube.size, inflate=cube.inflate)
                _mc_pivot(cube_obj, cube.pivot)
                _mc_translate(cube_obj, cube.origin, cube.size, cube.pivot)

            if bone.poly_mesh is not None:
                # 顶点/法线/UV 数据整理（顶点/法线翻 X + swap——与坐标映射同步）
                blender_polygons: List[List[int]] = []
                blender_normals: List[Any] = []
                blender_uvs: List[Vector2d] = []
                blender_vertices: List[Vector3d] = []
                for vertex in bone.poly_mesh.positions:
                    blender_vertices.append((
                        -vertex[0] / MINECRAFT_SCALE_FACTOR,
                        vertex[2] / MINECRAFT_SCALE_FACTOR,
                        vertex[1] / MINECRAFT_SCALE_FACTOR))
                for poly in bone.poly_mesh.polys:
                    curr_polygon: List[int] = []
                    for vertex_id, normal_id, uv_id in poly:
                        if vertex_id in curr_polygon:
                            # 导出器有时把顶点加两次（MC 不能正确处理三角形）
                            continue
                        curr_polygon.append(vertex_id)
                        curr_normal = bone.poly_mesh.normals[normal_id]
                        blender_normals.append(
                            bpy.mathutils.Vector((
                                -curr_normal[0],
                                curr_normal[2],
                                curr_normal[1])).normalized())
                        blender_uvs.append(bone.poly_mesh.uvs[uv_id])
                    blender_polygons.append(curr_polygon)

                mesh = bpy.data.meshes.new(name='poly_mesh')
                mesh.from_pydata(blender_vertices, [], blender_polygons)
                if not mesh.validate():
                    poly_mesh_obj = bpy.data.objects.new('poly_mesh', mesh)
                    context.collection.objects.link(poly_mesh_obj)
                    bone.poly_mesh.blend_object = poly_mesh_obj
                    mesh.normals_split_custom_set(blender_normals)
                    if mesh.uv_layers.active is None:
                        uv_layer = mesh.uv_layers.new().data
                    else:
                        uv_layer = mesh.uv_layers.active.data
                    for i, uv in enumerate(blender_uvs):
                        uv_layer[i].uv = uv
                else:
                    del mesh
                    raise ImporterException('Invalid poly_mesh geometry!')

            for locator in bone.locators:
                bpy.ops.object.empty_add(
                    type='SPHERE', location=[0, 0, 0], radius=0.1)
                locator_obj: Any = context.object
                locator.blend_empty = locator_obj
                _mc_pivot(locator_obj, locator.position)
                _mc_rotate(locator_obj, locator.rotation)
                locator_obj.name = locator.name

        # 3. Parenting（keep transform：matrix_parent_inverse 抵消父变换）
        for bone in self.bones.values():
            bone_obj = bone.blend_empty
            if (bone.parent is not None and bone.parent in self.bones):
                parent_obj = self.bones[bone.parent].blend_empty
                context.view_layer.update()
                bone_obj.parent = parent_obj
                bone_obj.matrix_parent_inverse = (
                    parent_obj.matrix_world.inverted())
            for cube in bone.cubes:
                cube_obj = cube.blend_cube
                context.view_layer.update()
                cube_obj.parent = bone_obj
                cube_obj.matrix_parent_inverse = (
                    bone_obj.matrix_world.inverted())
            if bone.poly_mesh is not None:
                poly_mesh_obj = bone.poly_mesh.blend_object
                context.view_layer.update()
                poly_mesh_obj.parent = bone_obj
                poly_mesh_obj.matrix_parent_inverse = (
                    bone_obj.matrix_world.inverted())
            for locator in bone.locators:
                locator_obj = locator.blend_empty
                context.view_layer.update()
                locator_obj.parent = bone_obj
                locator_obj.matrix_parent_inverse = (
                    bone_obj.matrix_world.inverted())

        # 4. 旋转（parenting 之后统一应用）
        for bone in self.bones.values():
            bone_obj = bone.blend_empty
            context.view_layer.update()
            _mc_rotate(bone_obj, bone.rotation)
            for cube in bone.cubes:
                _mc_rotate(cube.blend_cube, cube.rotation)

    # ── 入口（mcblend operator_func/__init__.py import_model 对应） ─────────────


def import_model(data: Dict[str, Any], geometry_name: str = "",
                 context: Any = None) -> Tuple[List[str], Dict[str, int]]:
    """Bedrock geometry json dict → Blender 场景（build_with_empties）。

    :param data: 模型 JSON dict。
    :param geometry_name: geometry 名（空串取第一个）。
    :param context: 真实 Blender 的 bpy Context（operator 的 context）。
    :returns: (warnings, 统计 dict：bones/cubes/poly_mesh/locators 数)。
    """
    model_loader = ModelLoader(data, geometry_name)
    geometry = ImportGeometry(model_loader)
    geometry.build_with_empties(context)
    return model_loader.warnings, {
        "bones": len(geometry.bones),
        "cubes": sum(len(b.cubes) for b in geometry.bones.values()),
        "poly_mesh": sum(1 for b in geometry.bones.values()
                          if b.poly_mesh is not None),
        "locators": sum(len(b.locators) for b in geometry.bones.values()),
    }
