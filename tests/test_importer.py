"""importer（反向同步）离线测试：fake bpy.data/scene/objects，无需真实 Blender。

沿用 tests/test_serializer.py 的 fake 对象模式：importer 顶层不 import bpy，
通过 apply_snapshot(scene, payload, scale, data=fake_data) 注入。
"""
import math
import pytest
from blender_addon.importer import apply_snapshot, _topo_order

try:
    import bpy  # noqa: F401  （UV 用例走 mcblend 原版 CubePolygons.build，需真实 bpy）
    _HAS_BPY = True
except ImportError:
    _HAS_BPY = False

_REQUIRES_BPY = pytest.mark.skipif(
    not _HAS_BPY, reason="需要真实 Blender (bpy)，离线跳过")


class FakeFCurves:
    """模拟 4.3 风格 action.fcurves 容器（含 remove）。"""
    def __init__(self):
        self.items = []
    def __iter__(self):
        return iter(self.items)
    def __len__(self):
        return len(self.items)
    def append(self, fc):
        self.items.append(fc)
    def remove(self, fc):
        self.items.remove(fc)


class FakeKeyframePoint:
    def __init__(self, frame, value, interpolation='BEZIER'):
        self.co = (frame, value)
        self.interpolation = interpolation


class FakeFCurve:
    def __init__(self, data_path, array_index=0):
        self.data_path = data_path
        self.array_index = array_index
        self.keyframe_points = []


class FakeAction:
    def __init__(self, name, blockblend_id=None):
        self.name = name
        self.blockblend_id = blockblend_id
        self.fcurves = FakeFCurves()
        self.use_cyclic = False
        # 真实 bpy 的 ID 用户计数：>0 时 data.actions.remove() 抛 RuntimeError。
        # 由 FakeAnimationData.action 的赋值维护（见下）。
        self.users = 0


class FakeAnimationData:
    """action 赋值维护 users 计数——真实 bpy 里 action 被 animation_data
    引用即 users≥1，此时 remove() 抛 RuntimeError: must have zero users。
    早先的桩不计数、remove 恒成功，导致「删 action 前忘了解绑」这类 bug
    在离线测试里完全不可见（2026-08-13）。"""

    def __init__(self):
        self._action = None
        self.action_slot = None

    @property
    def action(self):
        return self._action

    @action.setter
    def action(self, value):
        if self._action is not None:
            self._action.users = max(0, self._action.users - 1)
        self._action = value
        if value is not None:
            value.users += 1


class FakeMatrix:
    """极简 4x4 矩阵：仅平移（parenting 测试用 inverted/to_translation/索引）。"""
    def __init__(self, translation=(0.0, 0.0, 0.0)):
        self._t = tuple(float(x) for x in translation)

    def __getitem__(self, idx):
        # 左上 3x3 = identity（仅平移模型），第 4 行 [0,0,0,1]
        if idx == 3:
            return (0.0, 0.0, 0.0, 1.0)
        row = [0.0, 0.0, 0.0, 0.0]
        row[idx] = 1.0
        return tuple(row)

    def inverted(self):
        return FakeMatrix((-self._t[0], -self._t[1], -self._t[2]))

    def to_translation(self):
        return self._t

    def to_euler(self, order):
        """零旋转（仅平移模型）；供 serializer._matrix_parts 读局部旋转用。"""
        return (0.0, 0.0, 0.0)


class FakeObj:
    def __init__(self, name, otype='EMPTY', blockblend_id='', mesh=None):
        self.name = name
        self.type = otype
        self.blockblend_id = blockblend_id
        self.parent = None
        self.location = (0.0, 0.0, 0.0)
        self.rotation_mode = 'XYZ'
        self.rotation_euler = (0.0, 0.0, 0.0)
        self.scale = (1.0, 1.0, 1.0)
        self.empty_display_type = 'ARROWS'
        self.empty_display_size = 1.0
        self.animation_data = None
        self.data = mesh
        self.dimensions = (1.0, 1.0, 1.0)
        self.matrix_parent_inverse = FakeMatrix()
        self._custom = {}

    def __getitem__(self, key):
        return self._custom[key]

    def __setitem__(self, key, value):
        self._custom[key] = value

    def get(self, key, default=None):
        return self._custom.get(key, default)

    @property
    def matrix_world(self):
        """世界位置：Blender 公式 parent.matrix_world @ parent_inverse @ local
        （简化：仅平移部分）。标准 parent（inverse 平移 0）下 world = 父位置 + local。"""
        if self.parent is None:
            return FakeMatrix(self.location)
        p = self.parent.matrix_world.to_translation()
        pi = self.matrix_parent_inverse.to_translation()
        loc = self.location
        return FakeMatrix((p[0] + pi[0] + loc[0],
                           p[1] + pi[1] + loc[1],
                           p[2] + pi[2] + loc[2]))

    def animation_data_create(self):
        if self.animation_data is None:
            self.animation_data = FakeAnimationData()
        return self.animation_data

    def _component(self, data_path, idx):
        if data_path == 'location':
            return self.location[idx]
        if data_path == 'rotation_euler':
            return self.rotation_euler[idx]
        if data_path == 'scale':
            return self.scale[idx]
        return 0.0

    def keyframe_insert(self, data_path, frame=1.0):
        ad = self.animation_data_create()
        if ad.action is None:
            ad.action = FakeAction("ObjectAction")
        fcs = ad.action.fcurves
        for idx in range(3):
            fc = next((f for f in fcs
                       if f.data_path == data_path and f.array_index == idx), None)
            if fc is None:
                fc = FakeFCurve(data_path, idx)
                fcs.append(fc)
            fc.keyframe_points.append(
                FakeKeyframePoint(frame, self._component(data_path, idx)))


class FakeUVCell:
    def __init__(self):
        self.uv = (0.0, 0.0)


class FakeUVLayer:
    def __init__(self):
        self.data = []


class FakeUVLayers:
    def __init__(self, mesh=None):
        self.active = None
        self._items = []
        self._mesh = mesh

    def new(self):
        layer = FakeUVLayer()
        # 模拟真实 Blender：新建 UV 层时 data 同步到当前 loops 数
        n = 4 * len(self._mesh.faces) if self._mesh is not None else 0
        while len(layer.data) < n:
            layer.data.append(FakeUVCell())
        self._items.append(layer)
        self.active = layer
        return layer

    def remove(self, layer):
        if layer in self._items:
            self._items.remove(layer)
        if self.active is layer:
            self.active = None


class FakeMesh:
    def __init__(self, name):
        self.name = name
        self.users = 1
        self.vertices = []
        self.faces = []
        self.uv_layers = FakeUVLayers(mesh=self)
        self.materials = []

    def clear_geometry(self):
        self.vertices = []
        self.faces = []

    def from_pydata(self, verts, edges, faces):
        self.vertices = [tuple(v) for v in verts]
        self.faces = [tuple(f) for f in faces]
        # 模拟真实 Blender：几何重建后 UV 层数据同步到 loops 数
        n = 4 * len(self.faces)
        for layer in self.uv_layers._items:
            while len(layer.data) < n:
                layer.data.append(FakeUVCell())
            while len(layer.data) > n:
                layer.data.pop()


class FakeNode:
    def __init__(self, ntype, bl_idname=None):
        self.type = ntype
        self.name = bl_idname or ntype
        self.outputs = {}
        self.inputs = {}
        self.image = None
        self.interpolation = "Linear"
        # 常见 socket（真实 bpy 的 TEX_IMAGE 一定有 Color 输出、Principled
        # 一定有 Base Color 输入）——_ensure_material_nodes 用 ["Color"] 索引
        if ntype == 'TEX_IMAGE':
            self.outputs['Color'] = object()
        elif ntype == 'BSDF_PRINCIPLED':
            self.inputs['Base Color'] = object()


class FakeNodeTree:
    """极简节点树桩：nodes.new(type) / links.new(a, b)，模拟 bpy 节点树。

    nodes.new(注册名) 后 node.type 是 Blender 简写（'ShaderNodeTexImage' →
    'TEX_IMAGE'，'ShaderNodeBsdfPrincipled' → 'BSDF_PRINCIPLED'）——真实
    bpy 如此，检查代码用简写（_ensure_material_nodes 找 TEX_IMAGE）。
    """

    _TYPE_MAP = {
        'ShaderNodeTexImage': 'TEX_IMAGE',
        'ShaderNodeBsdfPrincipled': 'BSDF_PRINCIPLED',
    }

    class _NodeList(list):
        def __init__(self, tree):
            super().__init__()
            self._tree = tree

        def new(self, ntype):
            n = FakeNode(FakeNodeTree._TYPE_MAP.get(ntype, ntype), ntype)
            self.append(n)
            return n

    class _LinkList(list):
        def new(self, a, b):
            self.append((a, b))

    def __init__(self):
        self.nodes = FakeNodeTree._NodeList(self)
        self.links = FakeNodeTree._LinkList()


class FakeMaterial:
    def __init__(self, name):
        self.name = name
        self._use_nodes = False
        self.node_tree = None

    @property
    def use_nodes(self):
        return self._use_nodes

    @use_nodes.setter
    def use_nodes(self, v):
        self._use_nodes = bool(v)
        # 模拟 Blender：use_nodes=True 自动建默认节点树
        if v and self.node_tree is None:
            self.node_tree = FakeNodeTree()


class FakeObjects:
    def __init__(self):
        self.items = []
        self.removed = []  # 记录删除顺序，验证「子先于父」

    def new(self, name, object_data=None):
        otype = 'EMPTY' if object_data is None else 'MESH'
        obj = FakeObj(name, otype, mesh=object_data)
        self.items.append(obj)
        return obj

    def remove(self, obj, do_unlink=True):
        if obj in self.items:
            self.items.remove(obj)
        self.removed.append(obj)

    def __iter__(self):
        return iter(self.items)

    def __len__(self):
        return len(self.items)


class FakeImage:
    def __init__(self, name):
        self.name = name
        self.pixels = []
        self.packed_file = object()  # 模拟 pack() 后非 None


class FakeImages:
    """模拟 bpy.data.images：get/load/remove + 记录 load 调用。"""

    def __init__(self):
        self._items = {}
        self.loaded = []  # (path, image) 记录

    def get(self, name):
        return self._items.get(name)

    def load(self, path):
        img = FakeImage(path)
        self._items[path] = img
        self.loaded.append((path, img))
        return img

    def remove(self, img):
        for k, v in list(self._items.items()):
            if v is img:
                del self._items[k]

    def __iter__(self):
        return iter(self._items.values())


class FakeData:
    """模拟 bpy.data：objects / meshes / actions / materials / images。"""
    def __init__(self):
        self.objects = FakeObjects()
        self.meshes = self._NamedCollection(lambda n: FakeMesh(n))
        self.actions = self._ActionCollection(lambda n: FakeAction(n))
        self.materials = self._NamedCollection(lambda n: FakeMaterial(n))
        self.images = FakeImages()

    class _NamedCollection:
        def __init__(self, factory):
            self._factory = factory
            self._holder = []
        def new(self, name):
            item = self._factory(name)
            self._holder.append(item)
            return item
        def get(self, name):
            return next((i for i in self._holder
                         if getattr(i, "name", None) == name), None)
        def remove(self, item):
            if item in self._holder:
                self._holder.remove(item)
        def __iter__(self):
            return iter(self._holder)
        def __len__(self):
            return len(self._holder)
        def __eq__(self, other):
            if isinstance(other, list):
                return self._holder == other
            return NotImplemented

    class _ActionCollection(_NamedCollection):
        """真实 bpy 语义：action 仍被引用（users>0）时 remove 抛 RuntimeError。"""
        def remove(self, item):
            if getattr(item, "users", 0) > 0:
                raise RuntimeError(
                    "Action must have zero users before it can be removed")
            super().remove(item)


class FakeScene:
    def __init__(self, objects=None, name='x', fps=24, frame_start=1,
                 frame_end=250):
        self.objects = objects if objects is not None else []
        self.name = name
        self.render = type('R', (), {'fps': fps})()
        self.frame_start = frame_start
        self.frame_end = frame_end
        self.blockblend_time_mode = 'frame'


def _payload(bones=None, cubes=None, animations=None, deleted=None):
    p = {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "model", "scale": 1.0,
        "bones": bones if bones is not None else [
            {"id": "bb_root", "name": "bb_root", "parent": None,
             "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]}],
        "cubes": cubes if cubes is not None else [],
        "animations": animations if animations is not None else [],
    }
    if deleted is not None:
        p["deleted"] = deleted
    return p


def _bone(bid, name=None, parent='bb_root', pivot=(0.0, 0.0, 0.0),
          rotation=(0.0, 0.0, 0.0)):
    return {"id": bid, "name": name or bid, "parent": parent,
            "pivot": list(pivot), "rotation": list(rotation)}


def _cube(cid, name=None, bone='bb_root', origin=(0.0, 0.0, 0.0),
          size=(16.0, 16.0, 16.0), pivot=(8.0, 8.0, 8.0),
          rotation=(0.0, 0.0, 0.0)):
    return {"id": cid, "name": name or cid, "bone": bone,
            "origin": list(origin), "size": list(size), "pivot": list(pivot),
            "rotation": list(rotation), "inflate": 0.0}


def _animation(aid, name=None, bones=None, loop="once"):
    return {"id": aid, "name": name or aid, "length": 2.0, "loop": loop,
            "fps": 24, "bones": bones if bones is not None else {}}


# ── bones → Empty ────────────────────────────────────────────────


def test_empty_payload_creates_nothing():
    scene = FakeScene()
    data = FakeData()
    stats, warnings = apply_snapshot(scene, _payload(), 16.0, data=data)
    assert len(scene.objects) == 0
    assert stats == {"bones": 0, "cubes": 0, "animations": 0, "deleted": 0}
    assert warnings == []


def test_bb_root_never_creates_object():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(bones=[_bone("bb_root", pivot=(0.0, 0.0, 0.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    assert len(scene.objects) == 0


def test_bone_creates_empty_with_mapped_transform():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(bones=[
        _bone("bb_root"),
        _bone("b1", pivot=(0.0, 16.0, 0.0), rotation=(0.0, 0.0, 90.0)),
    ])
    stats, _ = apply_snapshot(scene, payload, 16.0, data=data)
    assert stats["bones"] == 1
    by_id = {o.blockblend_id: o for o in scene.objects}
    empty = by_id["b1"]
    assert empty.type == 'EMPTY'
    assert empty.blockblend_id == "b1"
    assert empty.name == "b1"
    # pivot [0,16,0] → [-0, 0, 1] 米；rotation BB rz=90 → Blender Y = +90°
    assert [abs(empty.location[i] - e) < 1e-9
            for i, e in enumerate((0.0, 0.0, 1.0))] == [True] * 3
    assert empty.rotation_mode == 'XZY'
    assert abs(empty.rotation_euler[1] - math.radians(90)) < 1e-9
    assert empty.empty_display_type == 'SPHERE', "mcblend 风格 bone 显示"
    assert abs(empty.empty_display_size - 0.2) < 1e-9
    assert empty.parent is None, "顶层 bone 不挂任何对象（bb_root 不建对象）"


def test_bone_parenting_topological_even_if_child_first():
    scene = FakeScene()
    data = FakeData()
    # 子在前、父在后：拓扑序保证父先创建
    payload = _payload(bones=[
        _bone("bb_root"),
        _bone("child", parent="parent"),
        _bone("parent"),
    ])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert by_id["child"].parent is by_id["parent"]
    assert by_id["parent"].parent is None


def test_bone_update_reuses_existing_object():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 16.0, 0.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    first = next(o for o in scene.objects if o.blockblend_id == "b1")
    payload2 = _payload(bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 32.0, 0.0))])
    stats, _ = apply_snapshot(scene, payload2, 16.0, data=data)
    assert len(scene.objects) == 1
    assert next(o for o in scene.objects if o.blockblend_id == "b1") is first
    assert abs(first.location[2] - 2.0) < 1e-9  # [0,32,0] → [0,0,2]


# ── cubes → Mesh ─────────────────────────────────────────────────


def test_cube_creates_mesh_with_mapped_vertices():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(cubes=[_cube("c1")])
    stats, _ = apply_snapshot(scene, payload, 16.0, data=data)
    assert stats["cubes"] == 1
    by_id = {o.blockblend_id: o for o in scene.objects}
    obj = by_id["c1"]
    assert obj.type == 'MESH'
    assert obj.blockblend_id == "c1"
    # pivot [8,8,8] → 对象原点 [-0.5, 0.5, 0.5]（[-x,z,y]/16，X 翻号）
    assert [abs(obj.location[i] - e) < 1e-9
            for i, e in enumerate((-0.5, 0.5, 0.5))] == [True] * 3
    mesh = obj.data
    assert len(mesh.vertices) == 8
    assert len(mesh.faces) == 6
    # 角点 (0,0,0) 的顶点 = pivot 偏移 (-8,-8,-8) 映射 = [0.5, -0.5, -0.5]（[-x,z,y]/16）
    assert [abs(mesh.vertices[0][i] - e) < 1e-9
            for i, e in enumerate((0.5, -0.5, -0.5))] == [True] * 3


def test_cube_world_corners_match_bb_corners():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(cubes=[_cube("c1", size=(8.0, 16.0, 32.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    obj = by_id["c1"]
    origin, size, pivot = (0.0, 0.0, 0.0), (8.0, 16.0, 32.0), (8.0, 8.0, 8.0)
    for i in range(8):
        corner = [origin[j] + (size[j] if i & (1 << j) else 0.0) for j in range(3)]
        # BB 角点 c → Blender 世界 = to_bl_vec(c,16) = [-x,z,y]/16（X 翻号）
        expected = [-corner[0] / 16.0, corner[2] / 16.0, corner[1] / 16.0]
        world = [obj.location[k] + obj.data.vertices[i][k] for k in range(3)]
        assert all(abs(world[k] - expected[k]) < 1e-9 for k in range(3)), i


def test_import_keeps_joint_pivot_not_box_center():
    """回归：BB cube pivot 在盒底（关节），导入必须停在关节，不得挪到盒心。

    实体模型常见：from=[0,0,0] size=16 pivot=[8,0,8]（底面中心）。
    盒心相对关节 = BB +Y 8px = BL +Z 0.5m。自动归中会让所有这类 cube
    朝 +Z 漂；序列化再把 from 算成相对新枢轴 → BB 看起来朝 -Y。
    Blockbench cube.js：mesh.position = origin，几何 = from−origin；
    Group.use_absolute_position=true，导入应对齐这个语义。
    """
    scene = FakeScene()
    data = FakeData()
    origin, size, pivot = (0.0, 0.0, 0.0), (16.0, 16.0, 16.0), (8.0, 0.0, 8.0)
    apply_snapshot(
        scene,
        _payload(cubes=[_cube("c1", origin=origin, size=size, pivot=pivot)]),
        16.0, data=data)
    obj = next(o for o in scene.objects if o.blockblend_id == "c1")
    # 对象原点 = 关节 pivot，不是盒心 [8,8,8]→(-0.5, 0.5, 0.5)
    assert [abs(obj.location[i] - e) < 1e-9
            for i, e in enumerate((-0.5, 0.5, 0.0))] == [True] * 3, obj.location
    # 盒底角仍在 to_bl(origin)=0；若归中后只改 location 不改顶点，角会漂 +Z
    world0 = [obj.location[k] + obj.data.vertices[0][k] for k in range(3)]
    assert all(abs(world0[k]) < 1e-9 for k in range(3)), world0



def test_cube_parented_to_bone_empty():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 8.0, 0.0))],
        cubes=[_cube("c1", bone="b1")])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert by_id["c1"].parent is by_id["b1"]


def test_cube_bb_root_parent_means_no_parent():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(cubes=[_cube("c1", bone="bb_root")])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert by_id["c1"].parent is None


def test_cube_update_rebuilds_mesh():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(cubes=[_cube("c1", size=(16.0, 16.0, 16.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    obj = by_id["c1"]
    mesh = obj.data
    payload2 = _payload(cubes=[_cube("c1", size=(32.0, 16.0, 16.0))])
    apply_snapshot(scene, payload2, 16.0, data=data)
    assert len(scene.objects) == 1
    assert next(o for o in scene.objects if o.blockblend_id == "c1") is obj
    assert obj.data is mesh  # 复用同一 mesh，原地重建
    assert len(mesh.vertices) == 8
    # 角点 (32,0,0)：d=(24,-8,-8) → [-x,z,y]/16 → [-1.5, -0.5, -0.5]
    assert [abs(mesh.vertices[1][i] - e) < 1e-9
            for i, e in enumerate((-1.5, -0.5, -0.5))] == [True] * 3


def _uv_cube(cid, **kw):
    """带纹理/六面 UV 的 cube payload。"""
    base = _cube(cid)
    base.update({
        "uv": {
            "north": {"uv": [0, 0, 8, 8], "rotation": 0},
            "south": {"uv": [8, 0, 16, 8], "rotation": 0},
            "east": {"uv": [16, 0, 24, 8], "rotation": 0},
            "west": {"uv": [24, 0, 32, 8], "rotation": 0},
            "up": {"uv": [32, 0, 40, 8], "rotation": 0},
            "down": {"uv": [40, 0, 48, 8], "rotation": 0},
        },
        "texture": "skin",
        "texture_size": [64, 32],
    })
    base.update(kw)
    return base


def _uvs(mesh):
    return [c.uv for c in mesh.uv_layers.active.data]


@_REQUIRES_BPY
def test_cube_with_texture_writes_uv_layer_and_material():
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _payload(cubes=[_uv_cube("c1")]), 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    mesh = by_id["c1"].data
    assert mesh.uv_layers.active is not None
    uv = _uvs(mesh)
    assert len(uv) == 24  # 6 面 × 4 loop
    # north 面 (0,1,3,2)、矩形 [0,0,8,8]/[64,32]：
    # loop0(v0) → 角(1,1) = (u1,v1) = (8,8) → (0.125, 0.75)
    # loop3(v2) → 角(1,0) = (u1,v0) = (8,0) → (0.125, 1.0)
    assert uv[0] == (8 / 64, 1 - 8 / 32)
    assert uv[3] == (8 / 64, 1 - 0 / 32)
    # 材质：名保留，可重复获取
    assert [m.name for m in mesh.materials] == ['skin']
    assert data.materials.get('skin') is mesh.materials[0]


@_REQUIRES_BPY
def test_uv_skips_disabled_faces():
    scene = FakeScene()
    data = FakeData()
    cube = _uv_cube("c1")
    del cube["uv"]["north"]  # BB 端只发 enabled 面
    apply_snapshot(scene, _payload(cubes=[cube]), 16.0, data=data)
    mesh = next(o for o in scene.objects if o.blockblend_id == "c1").data
    assert len(mesh.faces) == 5
    assert len(_uvs(mesh)) == 20


def test_uv_face_rotation_swaps_corners():
    scene = FakeScene()
    data = FakeData()
    cube = _uv_cube("c1")
    cube["uv"]["north"] = {"uv": [0, 0, 8, 8], "rotation": 90}
    apply_snapshot(scene, _payload(cubes=[cube]), 16.0, data=data)
    uv = _uvs(next(o for o in scene.objects if o.blockblend_id == "c1").data)
    # rotation=90：角 (a,b) → (1−b, a)；north 原 (1,1),(0,1),(0,0),(1,0)
    # loop0 → (0,1) = (u0,v1) = (0,8) → (0.0, 0.75)
    assert uv[0] == (0.0, 1 - 8 / 32)


def test_cube_without_texture_has_no_uv_layer_or_material():
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _payload(cubes=[_cube("c1")]), 16.0, data=data)
    mesh = next(o for o in scene.objects if o.blockblend_id == "c1").data
    assert mesh.uv_layers.active is None
    assert mesh.materials == []


def test_apply_textures_creates_images_from_base64():
    """payload.textures → Blender images（base64 → images.load）。

    2026-08-18：BB→BL 位图传输——同步过来的模型材质自动带贴图，不再让
    用户手动指定。Blender 5.x 无 PIL，用自带 images.load 解码临时 PNG。
    """
    from blender_addon.importer import _apply_textures
    data = FakeData()
    # 无 textures → 0
    assert _apply_textures(data, None) == 0
    assert _apply_textures(data, []) == 0

    b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    count = _apply_textures(data, [
        {"name": "skin", "width": 1, "height": 1,
         "source": "data:image/png;base64," + b64},
        {"name": "no-src", "width": 1, "height": 1, "source": ""},  # 跳过
    ])
    assert count == 1, "有效位图创建 image，无源跳过"
    assert len(data.images.loaded) == 1
    img = data.images.loaded[0][1]
    assert img.name == "skin", "image 名设为纹理名"
    # 幂等：重拉取同名 → 更新像素（load 新临时 + remove 旧的）
    count2 = _apply_textures(data, [
        {"name": "skin", "width": 1, "height": 1,
         "source": "data:image/png;base64," + b64}])
    assert count2 == 1


def test_apply_material_replaces_existing_slot_on_texture_rename():
    """BB 改 cube 纹理（skin → steel）→ Blender 材质槽必须跟着换。

    回归（2026-08-13）：`_apply_material` 只在 `len(mats)==0` 时 append。
    改纹理会经 `_cube_geom_sig` 触发 `_rebuild_mesh`，但 `clear_geometry()`
    不清材质槽 → 槽里还是旧材质，出现「UV 按新纹理重建、材质槽是旧纹理名」
    的不一致，用户手动指定贴图时看到的是错的名字。
    直接单测 `_apply_material`：走完整 apply 需要真实 bpy（UV 重建路径）。
    """
    from blender_addon.importer import _apply_material
    data = FakeData()
    mesh = FakeMesh("c1")
    _apply_material(data, mesh, {"texture": "skin"})
    assert [m.name for m in mesh.materials] == ['skin']

    _apply_material(data, mesh, {"texture": "steel"})
    assert [m.name for m in mesh.materials] == ['steel'], "材质槽跟随纹理改名"
    assert len(mesh.materials) == 1, "替换而非追加"
    assert data.materials.get('steel') is mesh.materials[0]

    # 幂等：同名重复应用不新增槽
    _apply_material(data, mesh, {"texture": "steel"})
    assert len(mesh.materials) == 1


def test_apply_material_creates_node_tree_with_tex_image():
    """BB 同步的材质必须建标准节点树：Image Texture 节点连 Principled。

    回归（2026-08-18）：`_apply_material` 只建材质名，没有节点树——用户
    手动指定图像后还得自己建节点、接线。现在确保有 Image Texture 节点
    （图像留空由用户指定），有 Principled 时连 Base Color。
    """
    from blender_addon.importer import _apply_material
    data = FakeData()
    mesh = FakeMesh("c1")
    _apply_material(data, mesh, {"texture": "skin"})
    mat = mesh.materials[0]
    assert mat.use_nodes is True, "材质必须启用节点"
    assert mat.node_tree is not None, "材质必须有节点树"
    tex_nodes = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE"]
    assert len(tex_nodes) == 1, "必须有 Image Texture 节点"
    assert tex_nodes[0].name == "skin_texture"


def test_ensure_material_nodes_sets_closest_on_existing_image():
    """已有图像的材质：采样必须设 Closest（Minecraft 像素风）。"""
    from blender_addon.importer import _ensure_material_nodes
    mat = FakeMaterial("skin")
    mat.use_nodes = True
    mat.node_tree = FakeNodeTree()
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.interpolation = "Linear"
    tex.image = object()  # 有图像
    _ensure_material_nodes(mat, "skin")
    assert tex.interpolation == "Closest", "已有图像采样设 Closest"
    # 幂等：已 Closest 不再动
    _ensure_material_nodes(mat, "skin")
    assert tex.interpolation == "Closest"


def test_ensure_material_nodes_creates_tex_node_when_missing():
    """材质无 Image Texture 节点时补建，不重建用户已有节点树。"""
    from blender_addon.importer import _ensure_material_nodes
    mat = FakeMaterial("skin")
    mat.use_nodes = True
    mat.node_tree = FakeNodeTree()
    principled = mat.node_tree.nodes.new("BSDF_PRINCIPLED")
    _ensure_material_nodes(mat, "skin")
    tex_nodes = [n for n in mat.node_tree.nodes if n.type == "TEX_IMAGE"]
    assert len(tex_nodes) == 1, "补建 Image Texture 节点"
    # 新节点连到 Principled Base Color：fake 的 links.new 存 (socket, socket)，
    # 归属由 Blender 内部保证，这里验证「确实发生了链接」
    assert len(mat.node_tree.links) >= 1, "新节点必须连 Principled"


def test_set_material_closest_scene_wide():
    """场景级采样修复：遍历所有 mesh 材质的图像，设 Closest。"""
    from blender_addon.importer import _set_material_closest
    scene = FakeScene()
    # 两个 mesh，一个材质有 Linear 图像，一个无图像
    m1 = FakeMaterial("a")
    m1.use_nodes = True
    m1.node_tree = FakeNodeTree()
    t1 = m1.node_tree.nodes.new("ShaderNodeTexImage")
    t1.interpolation = "Linear"
    t1.image = object()
    o1 = FakeObj("A", otype='MESH')
    o1.data = FakeMesh("A")
    o1.data.materials = [m1]

    m2 = FakeMaterial("b")
    m2.use_nodes = True
    m2.node_tree = FakeNodeTree()
    m2.node_tree.nodes.new("ShaderNodeTexImage").interpolation = "Linear"  # 无图像
    o2 = FakeObj("B", otype='MESH')
    o2.data = FakeMesh("B")
    o2.data.materials = [m2]

    scene.objects = [o1, o2]
    changed = _set_material_closest(scene)
    # 两个材质都有 TEX_IMAGE 节点（一个 Linear 一个已设），全部设为 Closest
    assert changed == 2, "所有 TEX_IMAGE 节点都设为 Closest"
    assert t1.interpolation == "Closest"


# ── 嵌套层级：标准 parent（location 存父局部，world = 绝对 pivot）──────


def test_nested_bones_absolute_pivot_standard_parent():
    """多层 Empty 嵌套：location = 父局部（标准 parent，2026-08-05 从
    keep-transform 改），world = 绝对 pivot（BB 渲染公式）。
    移动/旋转父时子世界跟随，与 BB 一致。"""
    scene = FakeScene()
    data = FakeData()
    payload = _payload(bones=[
        _bone("bb_root"),
        _bone("b1", pivot=(0.0, 16.0, 0.0)),
        _bone("b2", parent="b1", pivot=(0.0, 32.0, 0.0)),
        _bone("b3", parent="b2", pivot=(0.0, 48.0, 0.0)),
    ], cubes=[_cube("c1", bone="b3", pivot=(0.0, 56.0, 0.0),
                    origin=(0.0, 48.0, 0.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    # location 存父局部（[-x,z,y]/16，父无旋转时 = 与父的绝对差）
    assert abs(by_id["b1"].location[2] - 1.0) < 1e-9   # 顶层 = 绝对 pivot
    assert abs(by_id["b2"].location[2] - 1.0) < 1e-9   # 相对 b1
    assert abs(by_id["b3"].location[2] - 1.0) < 1e-9   # 相对 b2
    assert abs(by_id["c1"].location[2] - 0.5) < 1e-9   # 相对 b3
    # 标准 parent：世界位置 = 绝对 pivot（父链叠加）
    for bid, z in (("b1", 1.0), ("b2", 2.0), ("b3", 3.0), ("c1", 3.5)):
        t = by_id[bid].matrix_world.to_translation()
        assert abs(t[2] - z) < 1e-9, f"{bid}: world {t}"
    # matrix_parent_inverse 全部重置为 identity（无 keep-transform 残留）
    for bid in ("b2", "b3", "c1"):
        pi = by_id[bid].matrix_parent_inverse.to_translation()
        assert all(abs(v) < 1e-9 for v in pi), bid


def test_nested_bone_under_rotated_parent_standard_parent():
    """父 bone 有旋转：子 location = 父局部（绝对差经父旋转逆映射），
    world = 绝对 pivot（round-trip 保持）。Fake 无旋转矩阵 → 局部 = 绝对差；
    旋转的真实数学（R⁻¹·diff）由真实 Blender 冒烟覆盖。"""
    scene = FakeScene()
    data = FakeData()
    payload = _payload(bones=[
        _bone("bb_root"),
        _bone("b1", pivot=(0.0, 16.0, 0.0), rotation=(0.0, 0.0, 90.0)),
        _bone("b2", parent="b1", pivot=(16.0, 16.0, 0.0)),
    ])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    b1, b2 = by_id["b1"], by_id["b2"]
    # BB rz=90 → Blender Y = +90°（映射：(-rad(rx), rad(rz), rad(ry))）
    assert abs(b1.rotation_euler[1] - math.pi / 2) < 1e-9
    # location = 父局部（Fake 无旋转 → 绝对差）
    assert [abs(b2.location[i] - e) < 1e-9
            for i, e in enumerate((-1.0, 0.0, 0.0))] == [True] * 3, str(b2.location)
    # 世界位置 = 绝对 pivot（父位置 + 局部）
    t = b2.matrix_world.to_translation()
    assert [abs(t[i] - e) < 1e-9 for i, e in enumerate((-1.0, 0.0, 1.0))] == [True] * 3, str(t)
    # parent_inverse 重置 identity
    pi = b2.matrix_parent_inverse.to_translation()
    assert all(abs(v) < 1e-9 for v in pi)


def test_negative_size_flips_faces():
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _payload(cubes=[_cube("c1", size=(-8.0, 16.0, 16.0))]),
                   16.0, data=data)
    mesh = next(o for o in scene.objects if o.blockblend_id == "c1").data
    assert len(mesh.faces) == 6
    # 面翻转：north (0,1,3,2) → (0,2,3,1)（法线反向）
    assert mesh.faces[0] == (0, 2, 3, 1)


@_REQUIRES_BPY
def test_uv_idempotent_replay_single_layer():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(cubes=[_uv_cube("c1")])
    apply_snapshot(scene, payload, 16.0, data=data)
    mesh = next(o for o in scene.objects if o.blockblend_id == "c1").data
    assert len(mesh.uv_layers._items) == 1
    apply_snapshot(scene, payload, 16.0, data=data)
    assert len(mesh.uv_layers._items) == 1, "重放不重复建 UV 层"
    assert len(_uvs(mesh)) == 24


def test_type_mismatch_deletes_and_rebuilds():
    scene = FakeScene()
    data = FakeData()
    old = FakeObj("old", otype='MESH', blockblend_id="b1", mesh=FakeMesh("m"))
    scene.objects.append(old)
    payload = _payload(bones=[_bone("bb_root"), _bone("b1")])
    stats, _ = apply_snapshot(scene, payload, 16.0, data=data)
    assert len(scene.objects) == 1
    by_id = {o.blockblend_id: o for o in scene.objects}
    obj = by_id["b1"]
    assert obj is not old
    assert obj.type == 'EMPTY'
    assert obj.blockblend_id == "b1"
    assert old in data.objects.removed


# ── 删除 ─────────────────────────────────────────────────────────


def test_stale_objects_deleted_child_first():
    scene = FakeScene()
    data = FakeData()
    parent = FakeObj("p", otype='EMPTY', blockblend_id="x1")
    child = FakeObj("c", otype='EMPTY', blockblend_id="x2")
    child.parent = parent
    user = FakeObj("user", otype='EMPTY', blockblend_id="")  # 无 id 不动
    scene.objects += [parent, child, user]
    stats, _ = apply_snapshot(scene, _payload(), 16.0, data=data)
    assert stats["deleted"] == 2
    assert scene.objects == [user]
    assert data.objects.removed == [child, parent], "必须子先于父删除"


def test_objects_without_blockblend_id_untouched():
    scene = FakeScene()
    data = FakeData()
    user = FakeObj("user", otype='MESH', blockblend_id="", mesh=FakeMesh("m"))
    scene.objects.append(user)
    stats, _ = apply_snapshot(scene, _payload(), 16.0, data=data)
    assert stats["deleted"] == 0
    assert scene.objects == [user]


def test_stale_parent_unparents_new_children_before_removal():
    scene = FakeScene()
    data = FakeData()
    stale = FakeObj("s", otype='EMPTY', blockblend_id="x1")
    fresh = FakeObj("n", otype='EMPTY', blockblend_id="b1")
    fresh.parent = stale
    scene.objects += [stale, fresh]
    payload = _payload(bones=[_bone("bb_root"), _bone("b1")])
    apply_snapshot(scene, payload, 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert "x1" not in by_id
    assert by_id["b1"].parent is None  # 顶层挂 bb_root（不建对象），未被级联删除


# ── animations → actions ─────────────────────────────────────────


def _anim_payload():
    return _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A1", bones={
            "b1": {
                "rotation": [{"time": 0.0, "value": [90.0, 0.0, 0.0],
                              "interpolation": "linear"}],
                "position": [{"time": 1.0, "value": [16.0, 0.0, 0.0],
                              "interpolation": "step"}],
                "scale": [{"time": 0.5, "value": [2.0, 1.0, 1.0],
                           "interpolation": "catmullrom"}],
            },
        })])


def _fcurve(action, data_path, idx):
    return next((fc for fc in action.fcurves
                 if fc.data_path == data_path and fc.array_index == idx), None)


def test_animation_creates_action_with_mapped_keyframes():
    scene = FakeScene(fps=24, frame_start=1)
    data = FakeData()
    stats, warnings = apply_snapshot(scene, _anim_payload(), 16.0, data=data)
    assert stats["animations"] == 1
    assert warnings == []
    (action,) = data.actions
    assert action.blockblend_id == "A1"
    assert action.name == "A1"
    assert action.use_cyclic is False
    empty = next(o for o in scene.objects if o.blockblend_id == "b1")
    assert empty.animation_data.action is action
    # rotation: frame 1+0*24=1，值 = rest(0) + (-rad(90), 0, 0)（映射 (-rad(rx), rad(rz), rad(ry))）
    rot = _fcurve(action, "rotation_euler", 0)
    assert rot.keyframe_points[0].co == (1.0, -math.pi / 2)
    assert rot.keyframe_points[0].interpolation == "LINEAR"
    # position: frame 1+24=25，值 = rest(0) + to_bl_vec([16,0,0],16) = (-1,0,0)
    loc = _fcurve(action, "location", 0)
    assert loc.keyframe_points[0].co == (25.0, -1.0)
    assert loc.keyframe_points[0].interpolation == "CONSTANT"
    # scale: frame 1+12=13，值 = rest(1,1,1)×(2,1,1)
    scl = _fcurve(action, "scale", 0)
    assert scl.keyframe_points[0].co == (13.0, 2.0)
    assert scl.keyframe_points[0].interpolation == "BEZIER"


def test_animation_position_offsets_from_bone_rest():
    scene = FakeScene(fps=24, frame_start=1)
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 16.0, 0.0))],
        animations=[_animation("A1", bones={
            "b1": {"position": [{"time": 0.0, "value": [16.0, 0.0, 0.0],
                                 "interpolation": "linear"}],
                   "rotation": [], "scale": []}})])
    apply_snapshot(scene, payload, 16.0, data=data)
    empty = next(o for o in scene.objects if o.blockblend_id == "b1")
    action = empty.animation_data.action
    # rest loc = [0,0,1]；delta = [-1,0,0]（[-x,z,y]/16）→ 值 (-1, 0, 1)，按轴分 fcurve
    for idx, expected in enumerate((-1.0, 0.0, 1.0)):
        loc = _fcurve(action, "location", idx)
        assert loc.keyframe_points[0].co == (1.0, expected)


def test_animation_loop_sets_use_cyclic():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A1", loop="loop", bones={
            "b1": {"rotation": [{"time": 0.0, "value": [0.0, 0.0, 0.0],
                                 "interpolation": "linear"}],
                   "position": [], "scale": []}})])
    apply_snapshot(scene, payload, 16.0, data=data)
    (action,) = data.actions
    assert action.use_cyclic is True


def test_normalized_time_mode_frames():
    scene = FakeScene(fps=24, frame_start=1)
    scene.blockblend_time_mode = 'normalized'
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A1", bones={
            "b1": {"position": [{"time": 1.0, "value": [16.0, 0.0, 0.0],
                                 "interpolation": "linear"}],
                   "rotation": [], "scale": []}})])
    apply_snapshot(scene, payload, 16.0, data=data)
    empty = next(o for o in scene.objects if o.blockblend_id == "b1")
    action = empty.animation_data.action
    loc = _fcurve(action, "location", 0)
    assert loc.keyframe_points[0].co[0] == 24.0  # time*fps，无 frame_start 偏移


def test_stale_action_removed():
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _anim_payload(), 16.0, data=data)
    assert [a.blockblend_id for a in data.actions] == ["A1"]
    payload2 = _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A2", bones={
            "b1": {"rotation": [], "position": [], "scale": []}})])
    apply_snapshot(scene, payload2, 16.0, data=data)
    assert [a.blockblend_id for a in data.actions] == ["A2"]
    empty = next(o for o in scene.objects if o.blockblend_id == "b1")
    assert empty.animation_data.action.blockblend_id == "A2"


def test_animation_missing_bone_warns_and_skips():
    scene = FakeScene()
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A1", bones={
            "ghost": {"rotation": [], "position": [], "scale": []}})])
    stats, warnings = apply_snapshot(scene, payload, 16.0, data=data)
    assert stats["animations"] == 0
    assert data.actions == []
    assert any("ghost" in w for w in warnings)


def test_action_assignment_conflict_warns_and_skips():
    scene = FakeScene()
    data = FakeData()
    empty = FakeObj("b1", otype='EMPTY', blockblend_id="b1")
    user_action = FakeAction("UserAction", blockblend_id=None)
    empty.animation_data_create().action = user_action
    scene.objects.append(empty)
    payload = _anim_payload()
    stats, warnings = apply_snapshot(scene, payload, 16.0, data=data)
    assert stats["animations"] == 0
    assert data.actions == []  # 冲突 → 不创建孤儿 action
    assert empty.animation_data.action is user_action
    assert any("用户自建" in w for w in warnings)


def test_stats_counts_full_payload():
    scene = FakeScene()
    data = FakeData()
    stale = FakeObj("s", otype='EMPTY', blockblend_id="x1")
    scene.objects.append(stale)
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1"), _bone("b2", parent="b1")],
        cubes=[_cube("c1", bone="b1")],
        animations=[_animation("A1", bones={
            "b1": {"rotation": [], "position": [], "scale": []}})])
    stats, warnings = apply_snapshot(scene, payload, 16.0, data=data)
    assert stats == {"bones": 2, "cubes": 1, "animations": 1, "deleted": 1}
    assert warnings == []


# ── 拓扑排序纯函数 ───────────────────────────────────────────────


def test_topo_order_parents_before_children():
    bones = [_bone("bb_root"),
             _bone("c", parent="a"),
             _bone("a"),
             _bone("d", parent="c")]
    order = [b["id"] for b in _topo_order(bones)]
    assert order.index("a") < order.index("c") < order.index("d")


def test_topo_order_cycle_falls_back_without_crashing():
    bones = [_bone("bb_root"), _bone("a", parent="b"), _bone("b", parent="a")]
    order = [b["id"] for b in _topo_order(bones)]
    assert set(order) == {"a", "b"}


def test_animation_extends_frame_end_not_shrinks():
    # 契约：拉取后 frame_end 只扩不缩，保证动画可完整播放
    scene = FakeScene(fps=24, frame_start=1, frame_end=30)
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root"), _bone("b1")],
        animations=[_animation("A1", bones={
            "b1": {"rotation": [{"time": 0.0, "value": [0.0, 0.0, 0.0], "interpolation": "linear"}],
                    "position": [], "scale": []},
        })],
    )
    apply_snapshot(scene, payload, 16.0, data=data)
    # 需要 1 + 2*24 = 49 > 30 → 扩到 49
    assert scene.frame_end == 49

    # 已有更大的 frame_end 不缩
    scene2 = FakeScene(fps=24, frame_start=1, frame_end=100)
    data2 = FakeData()
    apply_snapshot(scene2, payload, 16.0, data=data2)
    assert scene2.frame_end == 100

    # 无动画不动
    scene3 = FakeScene(fps=24, frame_start=1, frame_end=30)
    data3 = FakeData()
    apply_snapshot(scene3, _payload(bones=[_bone("bb_root")]), 16.0, data=data3)
    assert scene3.frame_end == 30


# ── 分域权威（spec 2026-08-04）：domains 裁剪 / 增量对账 / rest 重映射 ──



def test_rest_remap_preserves_animation_delta():
    """BB 改 bone pivot 且 bone 有动画：rest 更新时 fcurve 平移，动画 delta 保持。

    场景：b1 位置动画（keyframe 绝对 = rest + delta）。pivot (0,16,0) → (0,32,0)
    后 rest Blender 从 (0,0,1) 变 (0,0,2)，location z fcurve 平移 +1；
    delta（相对新 rest）不变，后续正向推送 BB 动画数据不漂移。
    """
    scene = FakeScene(fps=24, frame_start=1)
    data = FakeData()
    payload1 = _payload(
        bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 16.0, 0.0))],
        animations=[_animation("A1", bones={
            "b1": {"position": [{"time": 0.0, "value": [16.0, 0.0, 0.0],
                                   "interpolation": "linear"}],
                   "rotation": [], "scale": []}})],
    )
    apply_snapshot(scene, payload1, 16.0, data=data)
    empty = next(o for o in scene.objects if o.blockblend_id == "b1")
    action = empty.animation_data.action
    # rest loc = (0,0,1)（pivot (0,16,0)）；delta = to_bl_vec([16,0,0],16) = (-1,0,0)
    assert tuple(empty.location) == (0.0, 0.0, 1.0)
    loc_x = _fcurve(action, "location", 0)
    assert loc_x.keyframe_points[0].co == (1.0, -1.0)
    loc_z = _fcurve(action, "location", 2)
    assert loc_z.keyframe_points[0].co == (1.0, 1.0)

    # BB 改 pivot → 模型域跟随（不应用动画域）：rest (0,0,2)，fcurve 平移 (0,0,+1)
    payload2 = _payload(
        bones=[_bone("bb_root"), _bone("b1", pivot=(0.0, 32.0, 0.0))])
    stats, warnings = apply_snapshot(scene, payload2, 16.0, data=data)
    assert stats["animations"] == 0
    assert tuple(empty.location) == (0.0, 0.0, 2.0)
    assert loc_z.keyframe_points[0].co == (1.0, 2.0), "fcurve 随 rest 平移，delta 保持"
    assert loc_x.keyframe_points[0].co == (1.0, -1.0), "x 通道不受 y 方向 rest 变化影响"


def test_upsert_cube_skips_rebuild_when_unchanged():
    """dims/transform/name 一致时跳过重建（增量对账）：网格数据不被重写。

    fake 无 dimensions（depsgraph 依赖）→ 默认重建（方向安全）；手动设上后
    未变化 cube 跳过重建（哨兵顶点保留），几何变化时重建（哨兵被冲掉）。
    """
    scene = FakeScene()
    data = FakeData()
    payload = _payload(
        bones=[_bone("bb_root")],
        cubes=[_cube("c1", size=(16.0, 16.0, 16.0), pivot=(8.0, 8.0, 8.0))])
    apply_snapshot(scene, payload, 16.0, data=data)
    obj = next(o for o in scene.objects if o.blockblend_id == "c1")
    assert len(obj.data.vertices) == 8, "顶点式 cube = 8 角点"
    # 模拟真实 bpy（depsgraph 刷新后 dimensions 准确）
    obj.dimensions = (1.0, 1.0, 1.0)
    obj.data.vertices[0] = ("SENTINEL",)
    stats, warnings = apply_snapshot(scene, payload, 16.0, data=data)
    assert obj.data.vertices[0] == ("SENTINEL",), "未变化 cube 不应重建网格"

    # 几何变化（size 16→32 x 轴）→ 重建，哨兵被冲掉
    payload2 = _payload(
        bones=[_bone("bb_root")],
        cubes=[_cube("c1", size=(32.0, 16.0, 16.0), pivot=(8.0, 8.0, 8.0))])
    apply_snapshot(scene, payload2, 16.0, data=data)
    assert obj.data.vertices[0] != ("SENTINEL",), "几何变化应重建"


def test_upsert_cube_zero_size_uses_legacy_path():
    """0 尺寸轴 cube（如瞳孔贴片 z=0）必须走 legacy 重建，不抛 "is not a cube"。

    回归（2026-08-18）：0 厚度薄片顶点重合 → CubePolygons.build 的边数检查
    (<12) 抛 ImporterException → 整个 apply 500 → BB 无限退避重试。分派条件
    加 degenerate（任意轴 |size| < 1e-6）→ 走 legacy 按角点建退化面。
    """
    scene = FakeScene()
    data = FakeData()
    zero = _uv_cube("pupil", size=(4.0, 2.0, 0.0), origin=(0.0, 0.0, -2.0),
                    pivot=(2.0, 1.0, -2.0))
    apply_snapshot(scene, _payload(cubes=[zero]), 16.0, data=data)
    obj = next(o for o in scene.objects if o.blockblend_id == "pupil")
    assert obj is not None, "0 尺寸 cube 也要建出来"
    assert len(obj.data.vertices) == 8, "legacy 按 8 角点建顶点"


def test_upsert_cube_rebuilds_on_origin_move():
    """BB 移动 cube 盒子（from/to += Δ，pivot 不动）→ payload origin 变化、
    size/pivot/rotation 全不变 → mesh 必须重建（顶点 = 角点 − pivot）。

    回归（2026-08-07）：旧实现只比较 name/rotation/dimensions，origin 变化
    不触发重建，Blender 里 cube 纹丝不动。BB 源码（js/modeling/transform.js
    moveElementsInSpace + cube.js moveVector）证实：移动 cube 只改 from/to，
    origin(pivot) 仅在根节点无旋转父时才跟随移动。
    """
    scene = FakeScene()
    data = FakeData()
    apply_snapshot(scene, _payload(cubes=[_cube("c1")]), 16.0, data=data)
    obj = next(o for o in scene.objects if o.blockblend_id == "c1")
    # 角(0,0,0)−pivot(8,8,8) = (−8,−8,−8) → [-x,z,y]/16 = (0.5,−0.5,−0.5)
    assert obj.data.vertices[0] == (0.5, -0.5, -0.5)

    # BB 移动盒子：origin += Δ，size/pivot 不变（等价 from/to += Δ）
    apply_snapshot(
        scene, _payload(cubes=[_cube("c1", origin=(16.0, 0.0, 0.0))]),
        16.0, data=data)
    # 角(16,0,0)−pivot(8,8,8) = (8,−8,−8) → [-x,z,y]/16 = (−0.5,−0.5,−0.5)
    assert obj.data.vertices[0] == (-0.5, -0.5, -0.5), "origin 变化必须重建 mesh"
    # 相同 payload 再次 apply：签名一致 → 不再重建（幂等）
    obj.data.vertices[0] = ("SENTINEL",)
    apply_snapshot(
        scene, _payload(cubes=[_cube("c1", origin=(16.0, 0.0, 0.0))]),
        16.0, data=data)
    assert obj.data.vertices[0] == ("SENTINEL",), "同签名应跳过重建"


def test_cube_geom_sig_covers_geometry_and_uv():
    """_cube_geom_sig 覆盖重建输入：origin/size/pivot/UV/纹理任一变化 → 签名变；
    无关字段（rotation 由对象旋转表达）不变。"""
    from blender_addon.importer import _cube_geom_sig
    base = _cube("c1")
    base.update({"uv": {"north": {"uv": [0, 0, 8, 8], "rotation": 0}},
                 "texture": "skin", "texture_size": [64, 32]})
    s0 = _cube_geom_sig(base)
    # origin / size / pivot 任一变化
    for field, val in (("origin", (16.0, 0.0, 0.0)),
                       ("size", (32.0, 16.0, 16.0)),
                       ("pivot", (0.0, 8.0, 8.0))):
        c = dict(base); c[field] = list(val)
        assert _cube_geom_sig(c) != s0, f"{field} 变化应改签名"
    # UV 矩形 / rotation / 纹理变化
    c = dict(base); c["uv"] = {"north": {"uv": [0, 0, 16, 8], "rotation": 0}}
    assert _cube_geom_sig(c) != s0, "UV 矩形变化应改签名"
    c = dict(base); c["uv"] = {"north": {"uv": [0, 0, 8, 8], "rotation": 90}}
    assert _cube_geom_sig(c) != s0, "UV rotation 变化应改签名"
    c = dict(base); c["texture"] = "other"
    assert _cube_geom_sig(c) != s0, "纹理变化应改签名"
    # 无 UV 的 cube：uv 缺省等价（不炸）
    plain = _cube("c1")
    assert _cube_geom_sig(plain) != s0


# ── 增量同步（v3：deleted 字段存在 = 增量语义）──────────────────


def test_incremental_deleted_field_marks_mode():
    """deleted 缺失 = 全量（差集删除）；deleted 存在（含空） = 增量。"""
    scene = FakeScene()
    data = FakeData()
    stale = FakeObj("s", otype='EMPTY', blockblend_id="x1")
    keep = FakeObj("k", otype='EMPTY', blockblend_id="b1")
    scene.objects += [stale, keep]

    # 全量：不带 deleted → 差集删除（x1 不在 payload → 删）
    stats, _ = apply_snapshot(
        scene, _payload(bones=[_bone("bb_root"), _bone("b1")]), 16.0, data=data)
    assert stats["deleted"] == 1
    assert [o.blockblend_id for o in scene.objects] == ["b1"]

    # 增量：deleted 存在但为空数组 → 不碰 payload 外的对象
    scene2 = FakeScene()
    stale2 = FakeObj("s", otype='EMPTY', blockblend_id="x1")
    keep2 = FakeObj("k", otype='EMPTY', blockblend_id="b1")
    scene2.objects += [stale2, keep2]
    stats2, _ = apply_snapshot(
        scene2, _payload(bones=[_bone("bb_root"), _bone("b1")], deleted=[]),
        16.0, data=data)
    assert stats2["deleted"] == 0
    assert {o.blockblend_id for o in scene2.objects} == {"b1", "x1"}, \
        "增量空删除列表不删 payload 外对象"


def test_incremental_deletes_named_ids_only():
    """增量：只删 deleted 列出的 id，payload 内对象 upsert 正常。"""
    scene = FakeScene()
    data = FakeData()
    gone = FakeObj("g", otype='EMPTY', blockblend_id="gone1")
    keep = FakeObj("k", otype='EMPTY', blockblend_id="keep1")
    scene.objects += [gone, keep]

    # 增量：只 upsert b1（新建）+ 删 gone1；keep1 不动
    stats, _ = apply_snapshot(
        scene,
        _payload(bones=[_bone("bb_root"), _bone("b1")], deleted=["gone1"]),
        16.0, data=data)
    assert stats["deleted"] == 1
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert set(by_id) == {"b1", "keep1"}, by_id
    assert "gone1" not in by_id


def test_incremental_deletes_child_first():
    """增量删除同样子先于父（复用深度排序）。"""
    scene = FakeScene()
    data = FakeData()
    parent = FakeObj("p", otype='EMPTY', blockblend_id="x1")
    child = FakeObj("c", otype='EMPTY', blockblend_id="x2")
    child.parent = parent
    scene.objects += [parent, child]
    stats, _ = apply_snapshot(
        scene, _payload(bones=[_bone("bb_root")], deleted=["x1", "x2"]),
        16.0, data=data)
    assert stats["deleted"] == 2
    assert data.objects.removed == [child, parent], "子先于父"


def test_incremental_deletes_actions():
    """增量动画删除：deleted 里的 animation id → 删除对应 action（仅插件管理的）。"""
    scene = FakeScene()
    data = FakeData()
    owned = data.actions.new("Act")
    owned.blockblend_id = "anim1"
    user = data.actions.new("UserAct")
    user.blockblend_id = ""
    stats, _ = apply_snapshot(
        scene, _payload(bones=[_bone("bb_root")], deleted=["anim1"]),
        16.0, data=data)
    assert stats["deleted"] == 1
    assert owned not in data.actions
    assert user in data.actions, "用户自建 action 不碰"


def test_incremental_deletes_action_still_assigned_to_object():
    """增量删动画：action 仍挂在 Empty 上时也必须真删（先解绑再 remove）。

    回归（2026-08-13）：`_delete_named_actions` 直接 `actions.remove()`，
    真实 bpy 对 users>0 的 action 抛 RuntimeError，而 `_remove_action`
    把它静默吞掉 → 动画在 BL 端根本没删；下一次 BL→BB 正向推送又把它
    序列化回 BB，**删除被回环复活**，stats["deleted"] 还虚增计数。
    全量路径早就先 `_unassign_action`，这里必须对齐。
    """
    scene = FakeScene()
    data = FakeData()
    empty = FakeObj("bone", otype='EMPTY', blockblend_id="bone1")
    scene.objects.append(empty)
    owned = data.actions.new("Act")
    owned.blockblend_id = "anim1"
    # 真实场景：该 action 正挂在 Empty 上（users=1）
    empty.animation_data_create().action = owned
    assert owned.users == 1

    stats, _ = apply_snapshot(
        scene, _payload(bones=[_bone("bb_root")], deleted=["anim1"]),
        16.0, data=data)
    assert owned not in data.actions, "被引用的 action 也必须真的删掉"
    assert empty.animation_data.action is None, "删除前先解绑"
    assert stats["deleted"] == 1


def test_incremental_animations_still_applied():
    """增量动画照常应用（upsert），不受 deleted 影响。"""
    scene = FakeScene()
    data = FakeData()
    g = FakeObj("bone", otype='EMPTY', blockblend_id="bone1")
    scene.objects.append(g)
    anim = {
        "id": "anim1", "name": "Walk", "length": 2.0, "loop": "loop",
        "fps": 24,
        "bones": {"bone1": {"rotation": [
            {"time": 0.0, "value": [0, 0, 0], "interpolation": "linear"}],
            "position": [], "scale": []}},
    }
    stats, _ = apply_snapshot(
        scene, _payload(bones=[_bone("bb_root"), _bone("bone1")],
                        animations=[anim], deleted=[]),
        16.0, data=data)
    assert stats["animations"] == 1
    assert any(getattr(a, "blockblend_id", "") == "anim1"
               for a in data.actions)


def test_incremental_animation_uses_unchanged_bone_from_scene():
    """增量动画引用「未变化 bone」（不在本轮 payload bones）→ 回退场景查找。

    回归（2026-08-07）：增量 payload 的 bones 只含变化对象，动画却是全量
    序列化的（含全部 bone 通道）。最典型的形态是**纯动画编辑**——几何无
    变化时 payload.bones 为空数组，旧实现 bone_objs 全空 → 动画每个通道都
    报「bone 不存在，跳过」→ 用户 keyframe 编辑完全丢失（实测复现：值
    1.0 不更新为 5.0）。
    """
    scene = FakeScene()
    data = FakeData()
    anim = lambda v: {  # noqa: E731
        "id": "anim1", "name": "Walk", "length": 2.0, "loop": "once",
        "fps": 24,
        "bones": {
            "a1": {"rotation": [],
                    "position": [{"time": 0.5, "value": [v, 0, 0],
                                   "interpolation": "linear"}],
                    "scale": []},
        }}
    # 首次全量：建 A + 动画（A 通道值 1.0 → fcurve -1/16）
    apply_snapshot(scene, _payload(
        bones=[_bone("bb_root"), _bone("a1", name="A")],
        cubes=[], animations=[anim(1.0)]), 16.0, data=data)
    a1 = next(o for o in scene.objects if o.blockblend_id == "a1")
    act = a1.animation_data.action
    loc_fc = next(f for f in act.fcurves if f.data_path == "location")
    assert loc_fc.keyframe_points[0].co[1] == -1.0 / 16.0

    # 增量：几何无变化（bones 空），动画 A 的 keyframe 改为 5.0
    stats, warnings = apply_snapshot(scene, _payload(
        bones=[_bone("bb_root")], cubes=[], animations=[anim(5.0)],
        deleted=[]), 16.0, data=data)
    assert stats["animations"] == 1
    assert not any("不存在" in w for w in warnings), f"不应报 bone 缺失: {warnings}"
    loc_fc = next(f for f in act.fcurves if f.data_path == "location")
    assert loc_fc.keyframe_points[0].co[1] == -5.0 / 16.0, \
        "未变化 bone 的动画通道必须更新（回退场景查找）"


def test_incremental_cube_move_keeps_bone_parent():
    """增量移动挂 bone 下的 cube：父 bone（未变化）作为层级锚点进 payload →
    BL 端 parenting 找到父，cube 不摘挂到根。

    回归（2026-08-07）：增量 payload 只含变化对象，旧实现连父 bone 都不带，
    BL 端 bone_objs 无父 → _parent_bone(parent=None) 把 cube 挂到根
    （层级丢失 + location 错当世界坐标）。BB 端 serializeIncremental 现已
    把变化对象的父链展开进 bones 过滤集。
    """
    scene = FakeScene()
    data = FakeData()
    # 全量：bone B + cube C（挂 B 下）
    apply_snapshot(scene, _payload(
        bones=[_bone("bb_root"), _bone("b1", name="B")],
        cubes=[_cube("c1", bone="b1")]), 16.0, data=data)
    b = next(o for o in scene.objects if o.blockblend_id == "b1")
    c = next(o for o in scene.objects if o.blockblend_id == "c1")
    assert c.parent is b, "全量后 cube 挂在 bone 下"

    # 增量：只发变化的 cube（带父 bone b1 作锚点），B 的 pivot 不变
    inc = _payload(
        bones=[_bone("bb_root"), _bone("b1", name="B")],
        cubes=[_cube("c1", bone="b1", origin=(16.0, 0.0, 0.0))],
        deleted=[])
    apply_snapshot(scene, inc, 16.0, data=data)
    assert c.parent is b, "增量移动 cube 不得摘挂到根（父链锚点）"
    # 位置：location = pivot_c − pivot_b（父局部），父 B 在原点
    # pivot=(8,8,8) → to_bl_vec([8,8,8],16) = (−0.5, 0.5, 0.5)
    assert all(abs(x - e) < 1e-9 for x, e in zip(c.location, (-0.5, 0.5, 0.5))), \
        "cube 位置按父局部更新"


def test_incremental_cube_keeps_unchanged_bone_parent():
    """增量 cube 的父 bone 不在本轮 payload → 回退场景查找，不摘挂到根。

    回归（2026-08-07，39fd966 补全丢失）：BB 增量 payload 只带变化对象，
    cube 移动而其父 bone 未变化时 bones 为空数组 → 旧实现 parenting 阶段
    parent = bone_objs.get(bone_id) = None → 子对象被 _parent_bone(obj, None)
    摘挂到根、location 变绝对 pivot → BL 场景错位 → 回声序列化出
    bone='bb_root'、origin 偏移（用户实测：同步后 BB 被反向同步且错位）。
    """
    scene = FakeScene()
    data = FakeData()
    # 首次全量：bone1(父, 原点) + c1(挂 bone1)
    apply_snapshot(scene, _payload(
        bones=[_bone("bb_root"), _bone("bone1", pivot=(0.0, 0.0, 0.0))],
        cubes=[_cube("c1", bone="bone1", origin=(0.0, 0.0, 0.0),
                     size=(16.0, 16.0, 16.0), pivot=(8.0, 8.0, 8.0))]),
        16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert by_id["c1"].parent is by_id["bone1"]

    # 增量：cube 移动（origin/pivot 变），bones 空（父 bone 未变化不发送）
    stats, warnings = apply_snapshot(scene, _payload(
        bones=[_bone("bb_root")],
        cubes=[_cube("c1", bone="bone1", origin=(8.0, 0.0, 0.0),
                     size=(16.0, 16.0, 16.0), pivot=(16.0, 8.0, 8.0))],
        deleted=[]), 16.0, data=data)
    by_id = {o.blockblend_id: o for o in scene.objects}
    assert by_id["c1"].parent is by_id["bone1"], \
        "父 bone 不在 payload 时必须从场景找回，不得摘挂到根"
    assert not warnings, f"不应有警告: {warnings}"
    # 父链保持：世界位置 = 绝对 pivot（标准 parent 下仍跟随 bone1；
    # pivot (16,8,8)@scale16 → Blender [-1, 0.5, 0.5]）
    assert abs(by_id["c1"].matrix_world.to_translation()[2] - 0.5) < 1e-9
