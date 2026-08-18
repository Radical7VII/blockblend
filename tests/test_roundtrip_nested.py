"""多层嵌套 + 旋转父 + 偏中心 pivot 的端到端 round-trip 回归测试。

用户实测（2026-08-16）：在 Blockbench 打开多层嵌套的新模型，Blender 导入后
错位（整体偏移 + 个别 cube/bone 位置错乱）。本测试用 bpy 校准的矩阵
（同 test_serializer 的 FakeMatrix 实现）驱动真实 serializer + importer 代码，
验证 BB→BL 导入再 BL→BB 序列化能恢复原始 bone pivot / cube 位置。

fake 覆盖两种需求：
- importer：data.objects.new / scene.objects / matrix_world(inverted,to_euler) /
  bound_box / dimensions 等
- serializer：matrix_world(@,inverted,to_euler('XZY'),to_scale,decompose) /
  bound_box(8 角) / dimensions / name / blockblend_id / parent / hide_get
"""
import math
import pytest
from blender_addon.importer import apply_snapshot
from blender_addon.serializer import serialize_scene, _geom_cache


def _ident():
    return [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
            for i in range(4)]


def _rot_x(a):
    c, s = math.cos(a), math.sin(a); m = _ident()
    m[1][1], m[1][2], m[2][1], m[2][2] = c, -s, s, c; return m


def _rot_y(a):
    c, s = math.cos(a), math.sin(a); m = _ident()
    m[0][0], m[0][2], m[2][0], m[2][2] = c, s, -s, c; return m


def _rot_z(a):
    c, s = math.cos(a), math.sin(a); m = _ident()
    m[0][0], m[0][1], m[1][0], m[1][1] = c, -s, s, c; return m


def _from_euler_scale(e, scale):
    """XYZ euler 分量合成（旋转部分），右乘缩放。"""
    rx, ry, rz = (float(e[0]), float(e[1]), float(e[2]))
    m = _matmul(_rot_z(rz), _matmul(_rot_y(ry), _rot_x(rx)))
    for j in range(3):
        for i in range(3):
            m[i][j] *= scale[j]
    return m


def _trans(t):
    m = _ident()
    for i in range(3):
        m[i][3] = float(t[i])
    return m


def _det3(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def _adjugate3(m):
    cof = [[0.0] * 3 for _ in range(3)]
    for i in range(3):
        for j in range(3):
            sub = [[m[r][c] for c in range(3) if c != j]
                   for r in range(3) if r != i]
            cof[i][j] = (sub[0][0] * sub[1][1] - sub[0][1] * sub[1][0]) \
                * (1 if (i + j) % 2 == 0 else -1)
    return [[cof[j][i] for j in range(3)] for i in range(3)]


def _invert4(m):
    det = _det3(m)
    inv_det = 1.0 / det
    adj = _adjugate3(m)
    r = [[adj[i][j] * inv_det for j in range(3)] for i in range(3)]
    out = _ident()
    for i in range(3):
        for j in range(3):
            out[i][j] = r[i][j]
    t = [m[i][3] for i in range(3)]
    for i in range(3):
        out[i][3] = -sum(r[i][k] * t[k] for k in range(3))
    return out


class FakeMatrix:
    """同 test_serializer.FakeMatrix（to_euler 实测校准 2026-08-05）+ decompose。"""
    def __init__(self, translation=(0.0, 0.0, 0.0),
                 eul_xyz=(0.0, 0.0, 0.0), scale_xyz=(1.0, 1.0, 1.0)):
        m = _from_euler_scale(eul_xyz, scale_xyz)
        for i in range(3):
            m[i][3] = float(translation[i])
        self._m = m

    @classmethod
    def _from_rows(cls, rows):
        o = cls.__new__(cls); o._m = [list(r) for r in rows]; return o

    def __matmul__(self, other):
        if isinstance(other, FakeMatrix):
            return FakeMatrix._from_rows(_matmul(self._m, other._m))
        m = self._m
        return (m[0][0]*other[0] + m[0][1]*other[1] + m[0][2]*other[2],
                m[1][0]*other[0] + m[1][1]*other[1] + m[1][2]*other[2],
                m[2][0]*other[0] + m[2][1]*other[1] + m[2][2]*other[2])

    def inverted(self):
        return FakeMatrix._from_rows(_invert4(self._m))

    def __getitem__(self, row):
        return self._m[row]

    def to_translation(self):
        return (self._m[0][3], self._m[1][3], self._m[2][3])

    def to_scale(self):
        m = self._m
        return (math.sqrt(m[0][0]**2 + m[1][0]**2 + m[2][0]**2),
                math.sqrt(m[0][1]**2 + m[1][1]**2 + m[2][1]**2),
                math.sqrt(m[0][2]**2 + m[1][2]**2 + m[2][2]**2))

    def to_euler(self, order):
        assert order == 'XZY'
        m = self._m
        r10 = m[1][0]
        if -1.0 < r10 < 1.0:
            def err(e):
                m2 = _matmul(_rot_z(e[2]), _matmul(_rot_y(e[1]), _rot_x(e[0])))
                return sum((m2[i][j] - m[i][j]) ** 2
                           for i in range(3) for j in range(3))
            e1 = (math.atan2(-m[1][2], m[1][1]), math.atan2(-m[2][0], m[0][0]),
                  math.asin(max(-1.0, min(1.0, r10))))
            e2 = (math.atan2(m[1][2], -m[1][1]), math.atan2(m[2][0], -m[0][0]),
                  math.pi - math.asin(max(-1.0, min(1.0, r10))))
            return e1 if err(e1) <= err(e2) else e2
        rz = math.pi / 2.0 * (1.0 if r10 >= 1.0 else -1.0)
        return (0.0, math.atan2(-m[2][0], m[0][0]), rz)

    def decompose(self):
        loc = self.to_translation()
        s = self.to_scale()
        m = self._m
        rot = [[0.0] * 4 for _ in range(4)]
        for j in range(3):
            for i in range(3):
                rot[i][j] = m[i][j] / s[j] if s[j] else m[i][j]
        return (loc, FakeMatrix._from_rows(rot), s)


class FakeObj:
    """同时满足 importer 与 serializer 需求的 fake 对象。"""
    def __init__(self, name, otype, blockblend_id, mesh=None):
        self.name = name
        self.type = otype
        self.blockblend_id = blockblend_id
        self.parent = None
        self.location = (0.0, 0.0, 0.0)
        self.rotation_mode = 'XZY'
        self.rotation_euler = (0.0, 0.0, 0.0)
        self.scale = (1.0, 1.0, 1.0)
        self.empty_display_type = 'SPHERE'
        self.empty_display_size = 0.2
        self.animation_data = None
        self.data = mesh
        self.dimensions = (1.0, 1.0, 1.0)
        self.matrix_parent_inverse = FakeMatrix()
        self.hide_viewport = False
        self._c = {}

    def __getitem__(self, k):
        return self._c[k]
    def __setitem__(self, k, v):
        self._c[k] = v
    def get(self, k, default=None):
        return self._c.get(k, default)
    def hide_get(self):
        return False

    @property
    def bound_box(self):
        # 真实 bpy：mesh 对象的 bound_box 由网格数据自动计算（对象空间 AABB 8 角）
        if self.data is None or not getattr(self.data, "vertices", None):
            return None
        vs = self.data.vertices
        mins = [min(v[i] for v in vs) for i in range(3)]
        maxs = [max(v[i] for v in vs) for i in range(3)]
        return [[mins[0], mins[1], mins[2]],
                [maxs[0], mins[1], mins[2]],
                [mins[0], maxs[1], mins[2]],
                [maxs[0], maxs[1], mins[2]],
                [mins[0], mins[1], maxs[2]],
                [maxs[0], mins[1], maxs[2]],
                [mins[0], maxs[1], maxs[2]],
                [maxs[0], maxs[1], maxs[2]]]

    @property
    def matrix_world(self):
        # 标准 parent：parent_mw @ (T(loc) @ R(euler, XZY) @ S)
        R = FakeMatrix((0, 0, 0), eul_xyz=self.rotation_euler)
        L = FakeMatrix(self.location) @ R
        m = _matmul(L._m, _from_euler_scale((0, 0, 0), self.scale))
        L = FakeMatrix._from_rows(m)
        if self.parent is None:
            return L
        return self.parent.matrix_world @ L

    def animation_data_create(self):
        if self.animation_data is None:
            self.animation_data = FakeAnimationData()
        return self.animation_data


class FakeMesh:
    def __init__(self, name):
        self.name = name
        self.users = 1
        self.vertices = []
        self.faces = []
        self.uv_layers = None
        self.materials = []

    def clear_geometry(self):
        self.vertices = []
        self.faces = []

    def from_pydata(self, verts, edges, faces):
        self.vertices = [tuple(v) for v in verts]
        self.faces = [tuple(f) for f in faces]


class FakeAnimationData:
    def __init__(self):
        self._action = None
    @property
    def action(self):
        return self._action
    @action.setter
    def action(self, value):
        self._action = value


class FakeObjects:
    def __init__(self):
        self.items = []
        self.removed = []
    def new(self, name, object_data=None):
        o = FakeObj(name, 'MESH' if object_data else 'EMPTY', '', object_data)
        self.items.append(o)
        return o
    def remove(self, obj, do_unlink=True):
        if obj in self.items:
            self.items.remove(obj)
        self.removed.append(obj)
    def __iter__(self):
        return iter(self.items)
    def __len__(self):
        return len(self.items)


class _Named:
    def __init__(self, factory):
        self._factory = factory
        self._holder = []
    def new(self, name):
        item = self._factory(name)
        self._holder.append(item)
        return item
    def get(self, name):
        return next((i for i in self._holder if getattr(i, 'name', None) == name), None)
    def remove(self, item):
        if item in self._holder:
            self._holder.remove(item)
    def __iter__(self):
        return iter(self._holder)
    def __len__(self):
        return len(self._holder)


class FakeData:
    def __init__(self):
        self.objects = FakeObjects()
        self.meshes = _Named(FakeMesh)
        self.actions = _Named(lambda n: type('A', (), {
            'name': n, 'blockblend_id': None, 'use_cyclic': False,
            'fcurves': [], 'users': 0})())
        self.materials = _Named(lambda n: type('M', (), {'name': n})())
    def __eq__(self, other):
        return self is other


class FakeScene:
    def __init__(self, objects=None):
        self.objects = objects if objects is not None else []
        self.name = 'x'
        self.render = type('R', (), {'fps': 24})()
        self.frame_start = 1
        self.frame_end = 250
        self.blockblend_time_mode = 'frame'


def _bone(bid, parent='bb_root', pivot=(0, 0, 0), rotation=(0, 0, 0)):
    return {"id": bid, "name": bid, "parent": parent,
            "pivot": list(pivot), "rotation": list(rotation)}


def _cube(cid, bone='bb_root', origin=(0, 0, 0), size=(16, 16, 16),
          pivot=(8, 8, 8), rotation=(0, 0, 0)):
    return {"id": cid, "name": cid, "bone": bone, "origin": list(origin),
            "size": list(size), "pivot": list(pivot),
            "rotation": list(rotation), "inflate": 0.0}


def _payload(bones, cubes):
    return {"protocol": "blockblend", "version": 3, "source": "blockbench",
            "scene_id": "m", "scale": 1.0, "bones": bones, "cubes": cubes,
            "animations": []}


@pytest.fixture(autouse=True)
def _clear_geom():
    _geom_cache.clear()
    yield
    _geom_cache.clear()


def test_multi_layer_rotated_roundtrip_preserves_positions():
    """多层嵌套 + 旋转父 + 偏中心 pivot cube：BB→BL 导入再 BL→BB 序列化，
    bone pivot 与 cube 位置必须恢复原始值（用户实测新模型导入错位）。

    结构（复刻用户 素体.bbmodel 的手臂/躯干）：
      root(0,-4,0)
        body(0,16,0)
          leftArm(-3.65,25.95,0) rot=[0,0,-18]
            leftForearm(-3.88,21.0,0.02)
              cube XiaoBi box from=[-4.875,13.97,-1.475] pivot=[2.125,7.9,0]
            cube DaBi box from=[-4.9,19.99,-1.5] pivot=[2.15,7.9,0]
    """
    bones = [
        _bone("bb_root"),
        _bone("root", pivot=(0, -4, 0)),
        _bone("body", parent="root", pivot=(0, 16, 0)),
        _bone("leftArm", parent="body", pivot=(-3.65, 25.95, 0), rotation=(0, 0, -18)),
        _bone("leftForearm", parent="leftArm", pivot=(-3.88, 21.0, 0.02)),
    ]
    cubes = [
        _cube("XiaoBi", bone="leftForearm",
              origin=(-4.875, 13.97, -1.475), size=(2.5, 7.0, 3.0),
              pivot=(2.125, 7.9, 0), rotation=(0, 0, 0)),
        _cube("DaBi", bone="leftArm",
              origin=(-4.9, 19.99, -1.5), size=(2.55, 6.0, 3.0),
              pivot=(2.15, 7.9, 0), rotation=(0, 0, 0)),
    ]
    SCALE = 16.0
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _payload(bones, cubes), SCALE, data=data)

    # BL→BB 重新序列化
    fwd = serialize_scene({"objects": scene.objects, "name": "x"}, scale=SCALE)
    fwd_bones = {b["id"]: b for b in fwd["bones"]}
    fwd_cubes = {c["id"]: c for c in fwd["cubes"]}

    # bone pivot 必须恢复原始 oc
    for b in bones:
        if b["id"] == "bb_root":
            continue
        fp = fwd_bones[b["id"]]["pivot"]
        for i in range(3):
            assert abs(fp[i] - b["pivot"][i]) < 1e-2, \
                f'bone {b["id"]} pivot[{i}] 漂移: {fp[i]} vs {b["pivot"][i]}'

    # cube origin（from）必须恢复
    for c in cubes:
        fc = fwd_cubes[c["id"]]
        for i in range(3):
            assert abs(fc["origin"][i] - c["origin"][i]) < 1e-1, \
                f'cube {c["id"]} origin[{i}] 漂移: {fc["origin"][i]} vs {c["origin"][i]}'

    # 视觉：BL 合成世界网格中心（BB 坐标）必须等于 BB 按父旋转绕 pivot 转出来的位置。
    import math
    from blender_addon import coord as _coord

    def _rz(deg, v):
        a = math.radians(deg)
        c, s = math.cos(a), math.sin(a)
        return (v[0] * c - v[1] * s, v[0] * s + v[1] * c, v[2])

    def _bb_visual(p, chain):
        for pivot, rz in reversed(chain):
            d = (p[0] - pivot[0], p[1] - pivot[1], p[2] - pivot[2])
            d = _rz(rz, d)
            p = (pivot[0] + d[0], pivot[1] + d[1], pivot[2] + d[2])
        return p

    dabi = next(o for o in scene.objects if o.blockblend_id == "DaBi")
    vs = dabi.data.vertices
    ctr = tuple(sum(v[i] for v in vs) / len(vs) for i in range(3))
    mw = dabi.matrix_world
    w = (
        mw[0][0] * ctr[0] + mw[0][1] * ctr[1] + mw[0][2] * ctr[2] + mw[0][3],
        mw[1][0] * ctr[0] + mw[1][1] * ctr[1] + mw[1][2] * ctr[2] + mw[1][3],
        mw[2][0] * ctr[0] + mw[2][1] * ctr[1] + mw[2][2] * ctr[2] + mw[2][3],
    )
    got = _coord.pivot_from_translation(w, SCALE)
    box_c = (-4.9 + 2.55 / 2, 19.99 + 6.0 / 2, -1.5 + 3.0 / 2)
    exp = _bb_visual(box_c, [((0, -4, 0), 0), ((0, 16, 0), 0), ((-3.65, 25.95, 0), -18)])
    for i in range(3):
        assert abs(got[i] - exp[i]) < 1e-4, f"DaBi 视觉中心[{i}] {got[i]} vs {exp[i]}"

