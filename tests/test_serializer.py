import math
import pytest
from unittest import mock
from blender_addon.serializer import serialize_scene, _anim_cache
import blender_addon.serializer as _ser


@pytest.fixture(autouse=True)
def _clear_anim_cache():
    """每个测试前清空动画缓存(指纹表 + 懒算快照)与 UV/对象输出缓存,
    避免测试间串扰。UV 缓存按 id(mesh)——Python 测试里短期对象 id 会复用,
    不清会导致跨测试命中 stale UV（真实 Blender 场景对象长期存活,无此风险）。"""
    _anim_cache.clear()
    _ser._anim_last_binding = None
    _ser._anim_last_result = None
    _ser.clear_uv_cache()
    _ser.clear_part_cache()
    yield
    _anim_cache.clear()
    _ser._anim_last_binding = None
    _ser._anim_last_result = None
    _ser.clear_uv_cache()
    _ser.clear_part_cache()



def _matmul(a, b):
    """4x4 矩阵乘法。"""
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        for j in range(4):
            out[i][j] = sum(a[i][k] * b[k][j] for k in range(4))
    return out


def _identity():
    return [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]


def _rot_x(a):
    c, s = math.cos(a), math.sin(a)
    m = _identity()
    m[1][1], m[1][2], m[2][1], m[2][2] = c, -s, s, c
    return m


def _rot_y(a):
    c, s = math.cos(a), math.sin(a)
    m = _identity()
    m[0][0], m[0][2], m[2][0], m[2][2] = c, s, -s, c
    return m


def _rot_z(a):
    c, s = math.cos(a), math.sin(a)
    m = _identity()
    m[0][0], m[0][1], m[1][0], m[1][1] = c, -s, s, c
    return m


def _transl(t):
    m = _identity()
    for i in range(3):
        m[i][3] = float(t[i])
    return m


def _from_t_euler(translation, eul_xyz, scale_xyz=(1.0, 1.0, 1.0)):
    """由 translation、XYZ 分量欧拉、scale 合成 4x4（旋转按 X→Y→Z 顺序）。

    serializer 调用的是 to_euler('XZY')，但 mathutils 的 Matrix.to_euler(order)
    与构造顺序无关——它从旋转矩阵反解出指定 order 的分量。这里我们只需要：
    给定一个旋转，能 round-trip 出来。为简化，FakeMatrix 限定为「绕单轴旋转」
    或零旋转场景，此时任意 order 的分解都无歧义且与存入角度一致。
    """
    rx, ry, rz = (float(eul_xyz[0]), float(eul_xyz[1]), float(eul_xyz[2]))
    m = _matmul(_rot_z(rz), _matmul(_rot_y(ry), _rot_x(rx)))
    # 右乘缩放：列 j 乘 s[j]
    s = scale_xyz
    for j in range(3):
        for i in range(3):
            m[i][j] *= s[j]
    for i in range(3):
        m[i][3] = float(translation[i])
    return m


def _det3(m):
    """3x3 行列式（取左上 3x3）。"""
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def _adjugate3(m):
    """3x3 伴随矩阵（转置余子式）。"""
    cof = [[0.0] * 3 for _ in range(3)]
    for i in range(3):
        for j in range(3):
            sub = [[m[r][c] for c in range(3) if c != j] for r in range(3) if r != i]
            d = sub[0][0] * sub[1][1] - sub[0][1] * sub[1][0]
            cof[i][j] = d * (1 if (i + j) % 2 == 0 else -1)
    # 转置
    return [[cof[j][i] for j in range(3)] for i in range(3)]


def _invert4(m):
    """4x4 仿射逆（假设左上 3x3 可逆）。"""
    det = _det3(m)
    inv_det = 1.0 / det
    adj = _adjugate3(m)
    r = [[adj[i][j] * inv_det for j in range(3)] for i in range(3)]
    out = _identity()
    for i in range(3):
        for j in range(3):
            out[i][j] = r[i][j]
    # 逆的平移 = -R⁻¹ · t
    t = [m[i][3] for i in range(3)]
    for i in range(3):
        out[i][3] = -sum(r[i][k] * t[k] for k in range(3))
    return out


class FakeMatrix:
    """模拟 mathutils.Matrix（4x4），支持 translation/旋转合成、@ 与 inverted()。

    限定：旋转部分需可由 to_euler('XZY') 无歧义反解（零旋转或绕单轴旋转），
    这覆盖本插件测试全部场景。mathutils.Matrix 索引为 [row][col]。
    """
    def __init__(self, translation, eul_xyz=(0.0, 0.0, 0.0), scale_xyz=(1.0, 1.0, 1.0)):
        self._m = _from_t_euler(translation, eul_xyz, scale_xyz)
    @classmethod
    def _from_rows(cls, rows):
        obj = cls.__new__(cls)
        obj._m = [list(r) for r in rows]
        return obj
    def __matmul__(self, other):
        if isinstance(other, FakeMatrix):
            return FakeMatrix._from_rows(_matmul(self._m, other._m))
        # 列向量 (x,y,z)：仅用旋转部分（左上 3x3），与 mathutils 一致
        # （rot-only 矩阵平移为 0，有无 w 分量结果相同）。
        m = self._m
        return (
            m[0][0] * other[0] + m[0][1] * other[1] + m[0][2] * other[2],
            m[1][0] * other[0] + m[1][1] * other[1] + m[1][2] * other[2],
            m[2][0] * other[0] + m[2][1] * other[1] + m[2][2] * other[2],
        )
    def inverted(self):
        return FakeMatrix._from_rows(_invert4(self._m))
    def decompose(self):
        """模拟 mathutils.Matrix.decompose() → (loc, rot, scale)。

        缩放 = 左上 3x3 各列范数（与 to_scale 同口径）；rot = 每列除以其
        范数的纯旋转矩阵（0 缩放列保持 0——退化输入，mathutils 同崩）。
        serializer._apply_rot_inv 用它取**旋转部分的逆**（不除缩放）。
        """
        loc = self.to_translation()
        s = self.to_scale()
        m = self._m
        rot = [[0.0] * 4 for _ in range(4)]
        for j in range(3):
            for i in range(3):
                rot[i][j] = m[i][j] / s[j] if s[j] else m[i][j]
        return (loc, FakeMatrix._from_rows(rot), s)
    def __getitem__(self, row):
        # mathutils Matrix 支持 m[row][col] 索引
        return self._m[row]
    def to_translation(self):
        return (self._m[0][3], self._m[1][3], self._m[2][3])
    def to_scale(self):
        # 左上 3x3 各列长度 = 各轴缩放系数
        m = self._m
        sx = math.sqrt(m[0][0] ** 2 + m[1][0] ** 2 + m[2][0] ** 2)
        sy = math.sqrt(m[0][1] ** 2 + m[1][1] ** 2 + m[2][1] ** 2)
        sz = math.sqrt(m[0][2] ** 2 + m[1][2] ** 2 + m[2][2] ** 2)
        return (sx, sy, sz)
    def to_euler(self, order):
        """mathutils 兼容 XZY 分解（实测校准 2026-08-05）。

        Blender 'XZY' 矩阵 = RY·RZ·RX，反解（mat3_normalized_to_eul2）：
          M10 = sz。|M10| < 1 时两个候选：
            eul1 = (atan2(-M12, M11), atan2(-M20, M00), asin(M10))
            eul2 = (atan2( M12,-M11), atan2( M20,-M00), π-asin(M10))
          选重建误差小者（绕 Z 100° 时 eul2 胜出 → rz=100° 而非 80°）；
        万向锁（|M10| == 1）：rz = ±90°、rx = 0、ry = atan2(-M20, M00)。
        测试场景避开有歧义的中间态；与真实 Blender 输出逐例核对过。
        """
        assert order == 'XZY'
        m = self._m
        r00, r01, r02 = m[0][0], m[0][1], m[0][2]
        r10, r11, r12 = m[1][0], m[1][1], m[1][2]
        r20, r21, r22 = m[2][0], m[2][1], m[2][2]
        s = r10
        if -1.0 < s < 1.0:
            def _recon_err(e):
                rx, ry, rz = e
                m2 = _matmul(_rot_z(rz), _matmul(_rot_y(ry), _rot_x(rx)))
                return sum((m2[i][j] - m[i][j]) ** 2 for i in range(3) for j in range(3))
            eul1 = (math.atan2(-r12, r11), math.atan2(-r20, r00), math.asin(max(-1.0, min(1.0, s))))
            eul2 = (math.atan2(r12, -r11), math.atan2(r20, -r00), math.pi - math.asin(max(-1.0, min(1.0, s))))
            return eul1 if _recon_err(eul1) <= _recon_err(eul2) else eul2
        rz = math.pi / 2.0 * (1.0 if s >= 1.0 else -1.0)
        return (0.0, math.atan2(-r20, r00), rz)


class FakeObj:
    def __init__(self, name, uuid, otype, matrix, dims=(1.0, 1.0, 1.0), parent=None,
                 bound_box=None):
        self.name = name
        self.blockblend_id = uuid   # _obj_id 优先读此属性
        self.type = otype
        self.matrix_world = matrix
        self.dimensions = dims
        self.parent = parent
        # 对象空间 8 角（mesh 顶点 = 角点 − pivot）；None = 无（回退 pivot−size/2）
        self.bound_box = bound_box
        # 自定义属性（真实 bpy 对象支持 obj["key"] 读写；序列化用它读
        # blockblend_texture_size / blockblend_inflate 这类无原生载体的字段）
        self._props = {}

    def __getitem__(self, key):
        return self._props[key]

    def __setitem__(self, key, value):
        self._props[key] = value

    def get(self, key, default=None):
        return self._props.get(key, default)

    def as_pointer(self):
        """模拟 bpy 对象指针（会话内稳定标识的回退路径）。"""
        return 42


class FakeKeyframePoint:
    def __init__(self, frame, value, interpolation='LINEAR'):
        self.co = (frame, value)
        self.interpolation = interpolation


class FakeFCurve:
    def __init__(self, data_path, keyframes, array_index=0):
        self.data_path = data_path
        self.keyframe_points = keyframes
        self.array_index = array_index


class FakeAction:
    def __init__(self, name, fcurves, frame_range=(1, 40), use_cyclic=False):
        self.name = name
        self.fcurves = fcurves
        self.frame_range = frame_range
        self.use_cyclic = use_cyclic


class FakeAnimationData:
    def __init__(self, action):
        self.action = action


class FakeScene:
    """模拟 bpy 场景:objects + frame_set 驱动 fake 对象 matrix_world。

    简化:frame_set 时按 fcurve 线性插值更新每个有 action 对象的矩阵。
    仅支持单轴旋转测试(与 FakeMatrix.to_euler 限制一致)。
    """

    def __init__(self, objects, name='x', fps=24, frame_start=1, frame_end=40):
        self.objects = objects
        self.name = name
        self.render = type('R', (), {'fps': fps})()
        self.frame_start = frame_start
        self.frame_end = frame_end
        self.frame_current = 1

    def frame_set(self, frame, subframe=0.0):
        self.frame_current = float(frame) + float(subframe)
        for obj in self.objects:
            self._update_obj_matrix(obj)

    def _fcurve_value(self, fcurve, frame):
        pts = sorted(fcurve.keyframe_points, key=lambda p: p.co[0])
        if not pts:
            return None
        if frame <= pts[0].co[0]:
            return pts[0].co[1]
        if frame >= pts[-1].co[0]:
            return pts[-1].co[1]
        for a, b in zip(pts, pts[1:]):
            if a.co[0] <= frame <= b.co[0]:
                span = b.co[0] - a.co[0]
                t = 0.0 if span == 0 else (frame - a.co[0]) / span
                return a.co[1] + t * (b.co[1] - a.co[1])
        return pts[-1].co[1]

    def _update_obj_matrix(self, obj):
        ad = getattr(obj, 'animation_data', None)
        if ad is None or ad.action is None:
            return
        frame = self.frame_current
        loc = [0.0, 0.0, 0.0]
        rot = [0.0, 0.0, 0.0]
        scl = [1.0, 1.0, 1.0]
        for fc in ad.action.fcurves:
            v = self._fcurve_value(fc, frame)
            if v is None:
                continue
            if fc.data_path == 'location':
                loc[fc.array_index] = v
            elif fc.data_path == 'rotation_euler':
                rot[fc.array_index] = v
            elif fc.data_path == 'scale':
                scl[fc.array_index] = v
        obj.matrix_world = FakeMatrix(
            tuple(loc), eul_xyz=tuple(rot), scale_xyz=tuple(scl))


def test_empty_scene_has_only_root_bone():
    scene = {"objects": [], "name": "untitled"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["protocol"] == "blockblend"
    assert payload["version"] == 3
    assert payload["scene_id"] == "untitled"
    assert payload["bones"] == [{
        "id": "bb_root", "name": "bb_root", "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]
    }]
    assert payload["cubes"] == []


def test_single_cube_at_origin():
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    scene = {"objects": [cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["cubes"]) == 1
    c = payload["cubes"][0]
    assert c["id"] == "u1"
    assert c["name"] == "Cube"
    assert c["bone"] == "bb_root"
    # 原点在 (0,0,0)，size [1,1,1] → origin [-0.5,-0.5,-0.5]
    assert c["size"] == [1.0, 1.0, 1.0]
    assert c["origin"] == [-0.5, -0.5, -0.5]
    assert c["pivot"] == [0.0, 0.0, 0.0]


def test_serialize_cube_origin_from_bbox():
    # 非中心 pivot（skill 乒乓例）：BB 角点 [0,8,-4]、pivot [4,16,0]、size 8。
    # BL 对象 location = to_bl_vec(pivot) = (-4,0,16)；mesh 顶点 = 角点−pivot，
    # 映射回 BL 空间后 bound_box = [-4,-4,-8] .. [4,4,0]。
    bbox = [
        [4.0, -4.0, -8.0], [-4.0, -4.0, -8.0], [4.0, 4.0, -8.0], [-4.0, 4.0, -8.0],
        [4.0, -4.0, 0.0], [-4.0, -4.0, 0.0], [4.0, 4.0, 0.0], [-4.0, 4.0, 0.0],
    ]
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((-4.0, 0.0, 16.0)),
                   dims=(8.0, 8.0, 8.0), bound_box=bbox)
    scene = {"objects": [cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    c = payload["cubes"][0]
    assert c["pivot"] == [4.0, 16.0, 0.0]
    # 旧公式 pivot−size/2 = [0,12,-4]（Y 偏 4，乒乓根因）；反推还原真实角点
    assert c["origin"] == [0.0, 8.0, -4.0]
    assert c["size"] == [8.0, 8.0, 8.0]


def _unit_bbox():
    """默认 2m 立方体的 bound_box：局部空间 ±1，**不含物体缩放**（Blender 语义）。"""
    return [
        [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, 1.0, -1.0], [1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0],
    ]


def test_object_scale_grows_cube_without_shifting_it():
    """用 S 缩放物体：BB 盒子尺寸跟着变，且仍以 pivot 居中（不跑位）。

    回归（2026-08-13）：size 走 obj.dimensions（含物体缩放），origin 走
    obj.bound_box（局部原始网格，**不含**缩放）。只缩 size 不缩角点 →
    缩放 2 倍时盒子 size 从 2 变 4 但最小角仍停在 −1，BB 里盒子范围
    −1..3 而非 −2..2，整体偏移半个身位。这是「缩放尺寸对应 BB 大小」
    这条最常用路径上的错位。
    """
    for obj_scale in (0.5, 1.0, 2.0, 3.0):
        cube = FakeObj(
            "Cube", "u1", 'MESH',
            FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(obj_scale,) * 3),
            dims=(2.0 * obj_scale,) * 3,   # Blender: dimensions 含缩放
            bound_box=_unit_bbox())        # Blender: bound_box 不含缩放
        c = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)["cubes"][0]
        half = obj_scale
        assert c["size"] == [2.0 * obj_scale] * 3
        assert c["origin"] == [-half] * 3, f"缩放 {obj_scale} 下角点未跟随"
        # 不变量：盒子中心 == pivot
        center = [c["origin"][i] + c["size"][i] / 2.0 for i in range(3)]
        assert all(abs(center[i] - c["pivot"][i]) < 1e-9 for i in range(3))


def test_non_uniform_object_scale_maps_per_axis():
    """非等比缩放（S X 2 之类）：各轴独立换算，轴映射后仍对齐 BB 轴。"""
    cube = FakeObj(
        "Cube", "u1", 'MESH',
        FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(2.0, 3.0, 4.0)),
        dims=(4.0, 6.0, 8.0),          # bound_box 2m × 缩放
        bound_box=_unit_bbox())
    c = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)["cubes"][0]
    # BL 尺寸 (4,6,8) → BB size [dx, dz, dy] = [4, 8, 6]
    assert c["size"] == [4.0, 8.0, 6.0]
    assert c["origin"] == [-2.0, -4.0, -3.0]
    center = [c["origin"][i] + c["size"][i] / 2.0 for i in range(3)]
    assert all(abs(center[i] - c["pivot"][i]) < 1e-9 for i in range(3))


def test_serialize_cube_origin_fallback_without_bbox():
    # 无 bound_box（离线 fake/异常对象）→ 回退 pivot−size/2（旧行为，不崩）
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((4.0, 0.0, 0.0)), dims=(2.0, 2.0, 2.0))
    scene = {"objects": [cube], "name": "x"}
    c = serialize_scene(scene, scale=1.0)["cubes"][0]
    assert c["pivot"] == [-4.0, 0.0, 0.0]  # to_bb_vec(4,0,0)
    assert c["origin"] == [-5.0, -1.0, -1.0]  # pivot − size/2


def test_child_cube_pivot_scales_with_parent_empty():
    """父 Empty 缩放 2 倍：子 cube 的 pivot/origin 随父缩放移动（绕父原点）。

    回归（2026-08-16，用户实测「BL 缩放 empty，BB 里 cube 各自沿自己中心
    缩放」）：Blender 标准 parent 下子世界位置 = 父世界 + S_parent·R·p_local，
    缩放 empty 时子**位置**也随缩放移动。BB/Bedrock 的 bone 没有 scale 字段，
    父缩放必须烘进子几何——pivot 保留父缩放（= 世界位置，这里 (2,0,0)），
    size 走 dimensions 已含父缩放。旧实现 `_apply_rot_inv` 用完整逆矩阵的
    左上 3x3（S⁻¹·R⁻¹），把父缩放消掉 → pivot 停在未缩放局部位置 (−1,0,0)，
    只剩尺寸缩放 → cube 沿自己中心缩放。
    """
    s = 2.0
    parent = FakeObj("Body", "uE", 'EMPTY',
                     FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(s, s, s)))
    # 子局部 (1,0,0)、2m 立方，父缩放 2 → 世界平移 (2,0,0)、dims 4
    cube_world = (FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(s, s, s))
                  @ FakeMatrix((1.0, 0.0, 0.0)))
    cube = FakeObj("Head", "uC", 'MESH', cube_world, dims=(4.0, 4.0, 4.0),
                   parent=parent, bound_box=_unit_bbox())
    cp = serialize_scene({"objects": [parent, cube], "name": "x"},
                         scale=1.0)["cubes"][0]
    # 世界 (2,0,0) → 映射 [-x,z,y] → [-2,0,0]（不是未缩放的局部 (−1,0,0)）
    assert abs(cp["pivot"][0] - (-2.0)) < 1e-6, \
        f"pivot[0] 应 -2.0（父缩放后的世界位置），实际 {cp['pivot'][0]}"
    assert abs(cp["pivot"][1]) < 1e-6
    assert abs(cp["pivot"][2]) < 1e-6
    assert cp["size"] == [4.0, 4.0, 4.0]           # dimensions 含父缩放
    assert cp["origin"] == [-4.0, -2.0, -2.0]      # pivot − size/2（中心 pivot）
    # 不变量：盒子中心 == pivot（缩放绕父原点，不绕自己中心）
    center = [cp["origin"][i] + cp["size"][i] / 2.0 for i in range(3)]
    assert all(abs(center[i] - cp["pivot"][i]) < 1e-9 for i in range(3))


def test_child_empty_bone_pivot_scales_with_parent():
    """嵌套 Empty：子 bone 的 pivot 同样随父 Empty 缩放移动。

    与 cube 同一条 `_model_position` 递归路径——只修 cube 不修 bone 会
    出现「cube 位置对、bone 对不上」的层级错位。
    """
    s = 2.0
    parent = FakeObj("Root", "uE1", 'EMPTY',
                     FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(s, s, s)))
    child_world = (FakeMatrix((0.0, 0.0, 0.0), scale_xyz=(s, s, s))
                   @ FakeMatrix((1.0, 0.0, 0.0)))
    child = FakeObj("Arm", "uE2", 'EMPTY', child_world, parent=parent)
    bones = {b["name"]: b
             for b in serialize_scene({"objects": [parent, child],
                                       "name": "x"}, scale=1.0)["bones"]}
    arm = bones["Arm"]
    assert arm["parent"] == "uE1"
    assert abs(arm["pivot"][0] - (-2.0)) < 1e-6, \
        f"bone pivot[0] 应 -2.0，实际 {arm['pivot'][0]}"
    assert abs(arm["pivot"][1]) < 1e-6
    assert abs(arm["pivot"][2]) < 1e-6


def test_geom_cache_key_includes_max_cubes(monkeypatch):
    # 调试限制变化必须使几何指纹失效，否则缓存复用旧全量 payload
    import blender_addon.debuglog as dl
    from blender_addon.serializer import _geom_fingerprint
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    scene = {"objects": [cube], "name": "x"}
    monkeypatch.setattr(dl, "max_cubes", lambda: None)
    fp_full = _geom_fingerprint(scene["objects"], "x", 1.0)
    monkeypatch.setattr(dl, "max_cubes", lambda: 1)
    fp_limited = _geom_fingerprint(scene["objects"], "x", 1.0)
    assert fp_full != fp_limited


def test_serialize_respects_max_cubes(monkeypatch):
    # 调试限制：只序列化前 N 个 cube（bones 保留）
    import blender_addon.debuglog as dl
    cube1 = FakeObj("A", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    cube2 = FakeObj("B", "u2", 'MESH', FakeMatrix((2.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    scene = {"objects": [cube1, cube2], "name": "x"}
    monkeypatch.setattr(dl, "max_cubes", lambda: 1)
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["cubes"]) == 1
    assert payload["cubes"][0]["id"] == "u1"


def test_geom_cache_invalidates_on_bbox_corner_change():
    # 角点相对 pivot 的偏移变化（BB 推来非中心 pivot 后 apply）不改变 matrix/dims，
    # 但改变 origin 输出 → 几何指纹必须失效，否则缓存复用旧 payload（漏同步）。
    from blender_addon.serializer import _geom_fingerprint
    bbox_a = [
        [4.0, -4.0, -8.0], [-4.0, -4.0, -8.0], [4.0, 4.0, -8.0], [-4.0, 4.0, -8.0],
        [4.0, -4.0, 0.0], [-4.0, -4.0, 0.0], [4.0, 4.0, 0.0], [-4.0, 4.0, 0.0],
    ]
    bbox_b = [
        [3.0, -4.0, -8.0], [-5.0, -4.0, -8.0], [3.0, 4.0, -8.0], [-5.0, 4.0, -8.0],
        [3.0, -4.0, 0.0], [-5.0, -4.0, 0.0], [3.0, 4.0, 0.0], [-5.0, 4.0, 0.0],
    ]
    def cube(bb):
        return FakeObj("Cube", "u1", 'MESH', FakeMatrix((-4.0, 0.0, 16.0)),
                       dims=(8.0, 8.0, 8.0), bound_box=bb)
    scene = {"objects": [cube(bbox_a)], "name": "x"}
    fp_a = _geom_fingerprint(scene["objects"], "x", 1.0)
    scene2 = {"objects": [cube(bbox_b)], "name": "x"}
    fp_b = _geom_fingerprint(scene2["objects"], "x", 1.0)
    assert fp_a != fp_b


def test_cube_parented_to_empty_uses_empty_bone():
    empty = FakeObj("Body", "uE", 'EMPTY', FakeMatrix((0.0, 8.0, 0.0)))
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 8.0, 0.0)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    bones = {b["id"]: b for b in payload["bones"]}
    assert "uE" in bones and bones["uE"]["parent"] == "bb_root"
    cube_payload = payload["cubes"][0]
    assert cube_payload["bone"] == "uE"


def test_non_mesh_non_empty_skipped():
    cam = FakeObj("Cam", "uX", 'CAMERA', FakeMatrix((0.0, 0.0, 0.0)))
    scene = {"objects": [cam], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["cubes"] == []
    assert len(payload["bones"]) == 1  # only bb_root


def test_nested_empty_parent_chain():
    parent = FakeObj("Root", "uP", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    child = FakeObj("Child", "uC", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)), parent=parent)
    scene = {"objects": [parent, child], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    bones = {b["id"]: b for b in payload["bones"]}
    assert bones["uP"]["parent"] == "bb_root"
    assert bones["uC"]["parent"] == "uP"


def test_parent_cycle_does_not_crash():
    a = FakeObj("A", "uA", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    b = FakeObj("B", "uB", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)), parent=a)
    a.parent = b  # 制造循环
    scene = {"objects": [a, b], "name": "x"}
    # 不应抛异常
    serialize_scene(scene, scale=1.0)


def test_child_cube_rotation_is_local_not_world():
    """父 Empty 绕 Blender Z（上方）转 45°，子 cube 自身无局部旋转。

    旧实现送世界旋转 → 子 payload rotation 也是 45°，Blockbench 端父 bone 45°
    + cube 45° 叠成 90°（用户报告的「转 45 变 90」）。正确行为：子送相对父的
    局部旋转 = 0°，Blockbench 里子只继承父的 45°。

    父在原点转 45°，子继承父旋转（世界矩阵 = 父旋转矩阵），故子世界也是 45°，
    但相对父的局部旋转为 0。
    """
    angle = math.radians(45.0)
    parent_rot = FakeMatrix((0.0, 0.0, 0.0), eul_xyz=(0.0, 0.0, angle))
    empty = FakeObj("Body", "uE", 'EMPTY', parent_rot)
    # 子 cube 世界矩阵 = 父旋转（继承），自身无额外局部旋转
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 0.0, 0.0), eul_xyz=(0.0, 0.0, angle)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)

    bones = {b["id"]: b for b in payload["bones"]}
    cube_payload = payload["cubes"][0]

    # 父 bone 携带 +45°（绕 BB Y；翻 X 映射：Blender Z → BB ry = +deg(Z)）
    assert abs(bones["uE"]["rotation"][1] - 45.0) < 1e-6
    # 子 cube 旋转必须为 0（局部），而非 45°（世界）—— 这是回归保护
    for i in range(3):
        assert abs(cube_payload["rotation"][i]) < 1e-6, \
            f"子 cube rotation[{i}] 应为局部 0°，实际 {cube_payload['rotation'][i]}"


def test_child_rotation_world_axis_under_rotated_parent():
    """父绕 Z 45° + 子世界旋转 = 绕世界 X 90°（非对易轴，回归 2026-08-05）。

    局部旋转必须**左乘**（R_parent⁻¹·R_child）：rel = Rz(-45°)·Rx(90°)，
    Blender 'XZY' 分解 → euler (90°, 0°, -45°)。旧实现右乘（R_child·R_parent⁻¹，
    世界旋转差）在非对易轴下给出共轭旋转，BB 端显示 = 父 × 共轭 = 沿父局部轴转
    （用户实测「旋转不按世界」）。BB 端 Three 'ZYX' 合成 + 轴映射 [-bx,bz,by]
    验证过显示 = 绕 BB X -90°（= BL 世界 Rx+90° 映射）。
    """
    angle = math.radians(45.0)
    parent_rot = FakeMatrix((0.0, 0.0, 0.0), eul_xyz=(0.0, 0.0, angle))
    empty = FakeObj("Body", "uE", 'EMPTY', parent_rot)
    # 子世界旋转 = 绕 X 90°（BL 轴），相对父的局部 = Rz(-45°)·Rx(90°)
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 0.0, 0.0), eul_xyz=(math.radians(90), 0.0, 0.0)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)

    bones = {b["id"]: b for b in payload["bones"]}
    cube_payload = payload["cubes"][0]
    assert abs(bones["uE"]["rotation"][1] - 45.0) < 1e-6  # 父绕 BB Y 45°
    # 子：rx=-90°（绕 BB X -90 = BL 世界 X +90 映射）、ry=-45°（BL 绕 Z -45 → BB Y）
    assert abs(cube_payload["rotation"][0] - (-90.0)) < 1e-6
    assert abs(cube_payload["rotation"][1] - (-45.0)) < 1e-6
    assert abs(cube_payload["rotation"][2]) < 1e-6


def test_child_cube_pivot_is_world_absolute():
    """父 Empty 平移到 (0, 8, 0)，子 cube 相对父位于 (0, 0, 0)（同世界位置）。

    BB/Bedrock 语义：cube pivot 是绝对坐标（相对模型根，bedrock.js 导入时
    origin: b.pivot 直接赋值、addTo 不换算）。payload pivot 应送世界位置
    (0, 8, 0) 而非局部 (0, 0, 0)。
    """
    empty = FakeObj("Body", "uE", 'EMPTY', FakeMatrix((0.0, 8.0, 0.0)))
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 8.0, 0.0)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)

    cube_payload = payload["cubes"][0]
    # 世界 (0,8,0) → 轴映射 [-x,z,y] → [0, 0, 8]
    assert abs(cube_payload["pivot"][0]) < 1e-9
    assert abs(cube_payload["pivot"][1]) < 1e-9
    assert abs(cube_payload["pivot"][2] - 8.0) < 1e-9


def test_mirrored_cube_restores_negative_size():
    """镜像 cube（importer 记 blockblend_mirror）序列化恢复 size 负号。

    Blender dimensions 恒正，负 size（BB 镜像 cube）重建后符号丢失 → 推回 BB
    盒子翻转错位（cat 24 cube，2026-08-18 render_cmp 实测 2.8-3.8px）。
    序列化按 mirror 每轴符号恢复；无属性对象默认全 +1 不翻转。
    """
    cube = FakeObj("Cat", "uC", 'MESH', FakeMatrix((0.0, 0.0, 0.0)),
                   dims=(2.0, 4.0, 6.0))
    cube["blockblend_mirror"] = (-1.0, 1.0, -1.0)
    payload = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)
    size = payload["cubes"][0]["size"]
    # dims [2,4,6] → size 轴映射 [x,z,y] = [2,6,4] → mirror (-1,1,-1) → [-2,6,-4]
    assert size[0] == -2.0, "镜像 x 轴恢复负号"
    assert size[1] == 6.0, "非镜像 y 轴保持正"
    assert size[2] == -4.0, "镜像 z 轴恢复负号"

    # 无 mirror 属性 → 全 +1，size 保持正（用户自建对象安全路径）
    cube2 = FakeObj("Plain", "uP", 'MESH', FakeMatrix((0.0, 0.0, 0.0)),
                    dims=(2.0, 4.0, 6.0))
    payload2 = serialize_scene({"objects": [cube2], "name": "x"}, scale=1.0)
    assert all(s > 0 for s in payload2["cubes"][0]["size"])



    """blockblend_id 为空串时自动生成 uuid 并写回（无需人工干预），不是回退指针。"""
    cube = FakeObj("Cube", "", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    payload = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)
    cid = payload["cubes"][0]["id"]
    assert len(cid) == 16  # uuid4().hex[:16]
    assert cube.blockblend_id == cid  # 已写回持久化
    # 幂等：再次序列化 id 不变
    payload2 = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)
    assert payload2["cubes"][0]["id"] == cid


def test_child_pivot_model_coordinates_under_parent_rotation():
    """父 Empty 绕 Blender Z（上方）转 45°，子 cube 相对父局部位置 (1, 0, 0)。

    BB/Bedrock 语义：cube.origin/group.origin 是**模型坐标**（未旋转绝对坐标，
    相对模型根），显示时经父旋转应用（显示位置 = 父世界 + R_parent·(oc − oc_parent)）。
    序列化 pivot 发模型坐标 → 父旋转**不**改变 pivot 存储值
    （oc = (1,0,0) → 映射 [-x,z,y] = [-1, 0, 0]）。
    发世界位置（旧实现）会让 BB 里对象沿 group 局部轴移动
    （BL 世界移动 Δ → BB 显示移动 R·Δ）——用户实测「BL 世界轴移动，BB 沿局部移动」。

    验证 BL 世界位置 = (cos45, sin45, 0)（父旋转后的渲染位置）→ 模型坐标逆映射回 (1,0,0)。
    """
    pa = math.radians(45.0)
    parent = FakeObj("Body", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0), eul_xyz=(0.0, 0.0, pa)))
    child_world_t = (math.cos(pa), math.sin(pa), 0.0)
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix(child_world_t, eul_xyz=(0.0, 0.0, pa)), parent=parent)
    payload = serialize_scene({"objects": [parent, cube], "name": "x"}, scale=1.0)

    cp = payload["cubes"][0]
    assert abs(cp["pivot"][0] - (-1.0)) < 1e-6, \
        f"pivot[0] 应 -1.0（模型坐标），实际 {cp['pivot'][0]}"
    assert abs(cp["pivot"][1]) < 1e-6
    assert abs(cp["pivot"][2]) < 1e-6


def _fcurve(data_path, kfs, axis=0):
    """kfs: (frame, value) 或 (frame, value, interpolation) 元组列表。"""
    pts = []
    for t in kfs:
        if len(t) == 3:
            pts.append(FakeKeyframePoint(t[0], t[1], t[2]))
        else:
            pts.append(FakeKeyframePoint(t[0], t[1]))
    return FakeFCurve(data_path, pts, axis)


def test_no_animation_means_empty_animations():
    scene = FakeScene([FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["version"] == 3
    assert payload["animations"] == []


def test_empty_action_single_keyframe_rest_delta_zero():
    """单个 keyframe 且值=rest → 通道一个 keyframe,delta 全 0。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Walk", [_fcurve('location', [(1, 0.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["animations"]) == 1
    anim = payload["animations"][0]
    # 动画 id = blockblend_id（首次生成 uuid 写回，与对象 id 同语义），name 仍为 action 名
    assert len(anim["id"]) == 16 and anim["name"] == "Walk"
    assert anim["loop"] == "once"
    assert anim["fps"] == 24
    ch = anim["bones"]["uE"]["position"]
    assert len(ch) == 1
    assert abs(ch[0]["time"] - 0.0) < 1e-3  # 帧 1 = frame_start 起点 → time 0(相对播放范围)
    assert ch[0]["value"] == [0.0, 0.0, 0.0]
    assert ch[0]["interpolation"] == "linear"


def test_position_animation_delta_and_axis_mapping():
    """位置动画:帧 1 静止 (0,0,0),帧 10 在 Blender +X 方向 2 米。

    rest 在帧 1 之前(帧 0)。帧 10 的局部位置 (2,0,0) → BB [-2, 0, 0] × scale 1。
    delta = pose − rest = [-2, 0, 0]。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 2.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e], fps=24)
    payload = serialize_scene(scene, scale=1.0)
    anim = payload["animations"][0]
    ch = anim["bones"]["uE"]["position"]
    assert len(ch) == 2
    # time 相对播放范围起点(默认 frame_start=1):帧 10 → (10−1)/24
    assert abs(ch[1]["time"] - 9.0 / 24.0) < 1e-3
    # 帧 10 位置 (2,0,0) → 轴映射 [-x,z,y] → [-2, 0, 0];rest 为 0（翻 X 语义）
    assert abs(ch[1]["value"][0] - (-2.0)) < 1e-6
    assert abs(ch[1]["value"][1]) < 1e-6
    assert abs(ch[1]["value"][2]) < 1e-6
    # 帧 1(keyframe 帧)也输出,值为 rest delta = 0
    assert abs(ch[0]["value"][0]) < 1e-9


def test_rotation_animation_bezier_maps_to_catmullrom():
    """BEZIER 插值 → catmullrom;旋转经 [-deg(X),deg(Z),deg(Y)] 映射与 rest delta。"""
    import math
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Spin", [_fcurve('rotation_euler', [(1, 0.0, 'BEZIER')], axis=0),
                 _fcurve('rotation_euler', [(1, 0.0, 'BEZIER')], axis=1),
                 _fcurve('rotation_euler', [(1, 0.0, 'BEZIER'),
                                            (20, math.radians(90.0), 'BEZIER')], axis=2)],
        frame_range=(1, 20)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    anim = payload["animations"][0]
    ch = anim["bones"]["uE"]["rotation"]
    # 采样帧 = {1, 20}(该通道 keyframe 帧);插值取各帧 BEZIER → catmullrom
    assert len(ch) == 2
    assert ch[0]["interpolation"] == "catmullrom"
    assert ch[1]["interpolation"] == "catmullrom"
    # 帧 20 旋转 90°(绕 Blender Z)→ BB [0, 90, 0](Z→Y 映射,翻 X 语义)
    assert abs(ch[1]["value"][1] - 90.0) < 1e-6


def test_constant_interpolation_maps_to_step():
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Teleport",
        [_fcurve('location', [(1, 0.0, 'LINEAR'), (8, 1.0, 'CONSTANT')], axis=0),
         _fcurve('location', [(1, 0.0)], axis=1),
         _fcurve('location', [(1, 0.0)], axis=2)],
        frame_range=(1, 8)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    # position 通道采样帧 = {1, 8};帧 8 是 CONSTANT → step,帧 1 是 LINEAR → linear
    assert len(ch) == 2
    assert ch[0]["interpolation"] == "linear"
    assert ch[1]["interpolation"] == "step"


def test_shared_action_merges_into_one_animation():
    """两个 Empty 共享同一 action → 一个 animation,bones 两个通道。"""
    a = FakeObj("A", "uA", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    b = FakeObj("B", "uB", 'EMPTY', FakeMatrix((5.0, 0.0, 0.0)))
    act = FakeAction("Shared", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                                _fcurve('location', [(1, 0.0)], axis=1),
                                _fcurve('location', [(1, 0.0)], axis=2)])
    a.animation_data = FakeAnimationData(act)
    b.animation_data = FakeAnimationData(act)
    scene = FakeScene([a, b])
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["animations"]) == 1
    bones = payload["animations"][0]["bones"]
    assert "uA" in bones and "uB" in bones


def test_mesh_action_ignored_with_count():
    """mesh 有 action → 忽略,不计入 animations,返回提示计数。"""
    m = FakeObj("M", "uM", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    m.animation_data = FakeAnimationData(FakeAction(
        "MeshAnim", [_fcurve('location', [(1, 0.0)], axis=0)]))
    scene = FakeScene([m])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["animations"] == []


def test_loop_mapping_use_cyclic():
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Loop", [_fcurve('location', [(1, 0.0)], axis=0)], use_cyclic=True))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["animations"][0]["loop"] == "loop"


def test_frame_zero_keyframe_not_dropped():
    """frame_start=0 时首帧 0 的 keyframe 不被 or 兜底吞掉。

    回归:旧实现 `getattr(scene, "frame_start", None) or 1` 把 0 当 falsy
    换成 1,帧 0 的 keyframe 被静默丢弃,动画起点错。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(0, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(0, 0.0)], axis=1),
                 _fcurve('location', [(0, 0.0)], axis=2)]))
    scene = FakeScene([e], frame_start=0)
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    # 帧 0 与帧 10 都在(未被裁剪);frame_start=0 时帧 0 → time 0
    assert len(ch) == 2
    assert abs(ch[0]["time"]) < 1e-9  # 帧 0 → time 0
    assert abs(ch[1]["time"] - 10.0 / 24.0) < 1e-3  # (10−0)/24,round(…, 4) 精度


def test_frame_zero_keyframe_survives_default_frame_start():
    """默认 frame_start=1(Blender 默认)时,帧 0 的 keyframe 不被裁剪。

    回归:旧实现用 scene.frame range 过滤 keyframe 帧号,frame_start 默认 1
    把帧 0 的 keyframe 静默丢弃——只有单个 keyframe 在帧 0 时整个动画
    被跳过,keyframe 在帧 0/10 时只剩帧 10。用户在 Blender 从 0 帧起
    打动画就同步不过去。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(0, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(0, 0.0)], axis=1),
                 _fcurve('location', [(0, 0.0)], axis=2)]))
    scene = FakeScene([e])  # frame_start 默认 1,即 Blender 默认
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    assert len(ch) == 2, "帧 0 与帧 10 都应保留"
    assert abs(ch[0]["time"]) < 1e-9  # 帧 0 < frame_start → clamp 到 0
    assert abs(ch[1]["time"] - 9.0 / 24.0) < 1e-3  # (10−1)/24


def test_nonzero_rest_position_delta():
    """非零 rest:rest 在 (3,0,0) 动画到 (5,0,0) → delta [-2,0,0](相对 rest,非绝对值)。

    旧实现只用 rest=0 的用例,非零 rest 的 delta 语义从未被断言。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    # rest = 帧 0 前的静止状态(帧 1 值为 3);动画到帧 10 值为 5
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 3.0), (10, 5.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    # 采样帧 = {1, 10};rest=帧 0(值为 3);帧 10 的 delta = 5−3 = 2 → 轴映射 [-2, 0, 0]
    assert len(ch) == 2
    assert abs(ch[1]["value"][0] - (-2.0)) < 1e-6
    assert abs(ch[1]["value"][1]) < 1e-6
    assert abs(ch[1]["value"][2]) < 1e-6


def test_nonzero_rest_rotation_delta():
    """非零 rest 旋转:rest 30° → pose 100° → delta 70°(相对 rest)。"""
    import math
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Spin", [_fcurve('rotation_euler', [(1, math.radians(30.0))], axis=2),
                 _fcurve('rotation_euler', [(1, 0.0)], axis=0),
                 _fcurve('rotation_euler', [(1, 0.0)], axis=1),
                 _fcurve('rotation_euler', [(1, math.radians(30.0)),
                                            (20, math.radians(100.0))], axis=2)],
        frame_range=(1, 20)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["rotation"]
    assert len(ch) == 2
    # 帧 20:100°−30°=70°,绕 Blender Z → BB Y 轴 +70°（翻 X 语义）
    assert abs(ch[1]["value"][1] - 70.0) < 1e-6


def test_scale_animation_delta():
    """scale 动画:rest scale 1.0 → pose 2.0 → delta 2.0(除法),从矩阵 scale 取而非 dimensions。

    回归:旧实现用 obj.dimensions(Empty 恒 (0,0,0)),scale 通道恒 [1,1,1],
    Empty 的 scale 动画静默丢失。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)), dims=(0.0, 0.0, 0.0))
    e.animation_data = FakeAnimationData(FakeAction(
        "Grow", [_fcurve('scale', [(1, 1.0), (10, 2.0)], axis=0),
                 _fcurve('scale', [(1, 1.0)], axis=1),
                 _fcurve('scale', [(1, 1.0)], axis=2)]))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["scale"]
    assert len(ch) == 2
    # 只动画了 axis0(2.0/1.0 = 2.0),axis1/2 无 keyframe 保持 1.0;swap 不翻号
    assert abs(ch[1]["value"][0] - 2.0) < 1e-6
    assert abs(ch[1]["value"][1] - 1.0) < 1e-6
    assert abs(ch[1]["value"][2] - 1.0) < 1e-6


def test_scale_delta_under_rotated_parent_uses_local_axes():
    """旋转父下 scale 动画：delta 用局部轴（左乘 anc⁻¹·obj），父旋转不置换轴序。

    回归（2026-08-07）：旧实现右乘 obj·anc⁻¹，父绕 Z 转 90° 时局部 X 轴
    缩放 2 倍被误报成 Y 轴（to_scale() 的列范数被父旋转置换）。左乘与
    _local_matrix_parts 旋转路径/mcblend get_local_matrix 同一约定。
    """
    parent = FakeObj("P", "uP", 'EMPTY',
                     FakeMatrix((0.0, 0.0, 0.0), (0.0, 0.0, math.pi / 2)))
    child = FakeObj("C", "uC", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)),
                    parent=parent)
    # 局部 X 轴 scale 1→2（frame 1→10）
    child.animation_data = FakeAnimationData(FakeAction(
        "Grow", [_fcurve('scale', [(1, 1.0), (10, 2.0)], axis=0),
                 _fcurve('scale', [(1, 1.0)], axis=1),
                 _fcurve('scale', [(1, 1.0)], axis=2)]))
    scene = FakeScene([parent, child])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uC"]["scale"]
    assert len(ch) == 2
    # 局部 X 轴缩放 2 倍 → BB (sx, sz, sy) = (2, 1, 1)；右乘旧实现会输出 (1, 2, 1)
    assert abs(ch[1]["value"][0] - 2.0) < 1e-6
    assert abs(ch[1]["value"][1] - 1.0) < 1e-6
    assert abs(ch[1]["value"][2] - 1.0) < 1e-6


def test_channel_without_keyframes_is_empty():
    """无 keyframe 的通道输出空数组 [] 而非恒等帧。

    回归:旧实现把全部帧塞进每个通道(rotation [0,0,0]×N、scale [1,1,1]×N),
    违反 spec §4.3「某一通道无 keyframe 时为空数组 []」。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    bones = payload["animations"][0]["bones"]["uE"]
    assert bones["position"] != []
    assert bones["rotation"] == []
    assert bones["scale"] == []


def test_length_follows_scene_frame_range():
    """length 跟随 Blender 播放范围(scene.frame_start..frame_end),非 keyframe 范围。

    回归:旧实现 length 用 action.frame_range/keyframe 末帧,Blender 播放范围
    的起始/结束帧不同步。现在 length = (frame_end−frame_start)/fps,
    与 Blender 时间轴播放长度一致。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)],
        frame_range=(1, 40)))
    scene = FakeScene([e])  # frame_start=1, frame_end=40
    payload = serialize_scene(scene, scale=1.0)
    length = payload["animations"][0]["length"]
    assert abs(length - 39.0 / 24.0) < 1e-4  # (40−1)/24,播放范围


def test_rest_frame_uses_scene_frame_start():
    """rest_frame 取 max(首帧−1, scene.frame_start−1),frame_start 更大时用后者。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(30, 0.0), (40, 2.0)], axis=0),
                 _fcurve('location', [(30, 0.0)], axis=1),
                 _fcurve('location', [(30, 0.0)], axis=2)],
        frame_range=(30, 40)))
    scene = FakeScene([e], frame_start=25)
    payload = serialize_scene(scene, scale=1.0)
    # rest_frame = max(30−1, 25−1) = 29(旧实现 max(30−1,0)=29 相同);
    # 关键:rest 采样在动画开始前的静止帧,不影响首 keyframe 值 0
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    assert len(ch) == 2
    assert abs(ch[0]["value"][0]) < 1e-9


def test_rest_frame_before_first_keyframe():
    """rest 帧必须 ≤ 首 keyframe 帧−1(fcurve 在首 keyframe 前取静止值)。

    回归:若 rest 帧落在动画区间内会取到插值而非静止姿态;scene.frame_start
    不参与 rest 采样(它只会把 rest 帧推进动画区间)。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    # 动画从帧 5 开始(值 5);rest 应取帧 4(首 keyframe 前,值 5)
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(5, 5.0), (30, 7.0)], axis=0),
                 _fcurve('location', [(5, 0.0)], axis=1),
                 _fcurve('location', [(5, 0.0)], axis=2)],
        frame_range=(5, 30)))
    scene = FakeScene([e], frame_start=20)
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    # keyframe 5 和 30 都保留(不再按 scene.frame range 裁剪);
    # rest=帧 4(值 5)→ 帧 5 delta 0,帧 30 delta = 7−5 = 2 → 轴映射 [-2,0,0]（翻 X 语义）
    assert len(ch) == 2
    assert abs(ch[0]["value"][0]) < 1e-9
    assert abs(ch[1]["value"][0] - (-2.0)) < 1e-6


def test_animation_cache_hit_avoids_resampling():
    """几何变更(不动动画)时命中指纹缓存,复用上次动画输出。

    回归:旧实现每次 serialize 都 frame_set 采样动画,用户在 Blender 旋转物体
    (未提交 keyframe)会被动画系统按采样帧重算矩阵而拽回原位。缓存使纯几何
    变更不再触发采样。
    """
    from blender_addon.serializer import _anim_cache
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])

    p1 = serialize_scene(scene, scale=1.0)
    assert len(_anim_cache) == 1, "首次应写入缓存"
    anim1 = p1["animations"][0]["bones"]["uE"]["position"]

    # 几何变更:移动 Empty 但不动 action/keyframe → 应命中缓存
    e.matrix_world = FakeMatrix((5.0, 0.0, 0.0))
    p2 = serialize_scene(scene, scale=1.0)
    anim2 = p2["animations"][0]["bones"]["uE"]["position"]
    assert anim2 == anim1, "几何变更不应改变动画输出(缓存命中)"
    assert len(_anim_cache) == 1, "命中不应新增缓存条目"


# ── 动画指纹懒算（2026-08-16）───────────────────────────────────────
# anim_dirty=False（watcher 判定无 Action 事件 + 无绑定结构变化）时，连昂贵
# _anim_fingerprint 都不算，直接复用上次动画输出——几何编辑不再遍历 fcurve。


def test_anim_lazy_skips_fingerprint_when_not_dirty():
    """anim_dirty=False 且绑定结构没变 → 直接复用动画输出，不重算昂贵指纹。

    优化(2026-08-16)：几何编辑(移动 cube，无 Action depsgraph 事件)不再遍历
    所有 fcurve——这是大动画场景每次编辑的固定开销。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    # 首次 anim_dirty=True 全算，建立懒算快照
    p1 = serialize_scene(scene, scale=1.0, anim_dirty=True)
    anim1 = p1["animations"][0]["bones"]["uE"]["position"]
    assert _ser._anim_last_result is not None, "首次必须建立懒算快照"

    # 几何变更(移动 Empty)+ anim_dirty=False → 懒算命中，不调 _anim_fingerprint
    e.matrix_world = FakeMatrix((9.0, 0.0, 0.0))
    with mock.patch.object(_ser, "_anim_fingerprint") as fp:
        p2 = serialize_scene(scene, scale=1.0, anim_dirty=False)
    fp.assert_not_called(), "懒算命中不应算昂贵指纹"
    assert p2["animations"][0]["bones"]["uE"]["position"] == anim1, \
        "几何变更不应改变动画输出"


def test_anim_lazy_recomputes_on_binding_change():
    """anim_dirty=False 但绑定结构变(增挂动画对象)→ 必须重算，否则漏新通道。

    无 Action 事件的动画结构变化(增删挂动画对象/换父)靠 _anim_binding_from
    兜底——只信 Action 事件会漏。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0)]))
    scene = FakeScene([e])
    serialize_scene(scene, scale=1.0, anim_dirty=True)
    # 新增一个挂同 action 的 Empty → 绑定结构变
    e2 = FakeObj("E2", "uE2", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e2.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 5.0)], axis=0)]))
    scene.objects.append(e2)
    with mock.patch.object(_ser, "_anim_fingerprint") as fp:
        p = serialize_scene(scene, scale=1.0, anim_dirty=False)
    fp.assert_called(), "绑定结构变必须重算(否则漏新 bone 动画)"
    assert "uE2" in p["animations"][0]["bones"], "新 bone 动画已输出"


def test_anim_dirty_true_recomputes_even_if_binding_same():
    """anim_dirty=True(有 Action 事件)即使绑定结构没变也重算指纹。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    serialize_scene(scene, scale=1.0, anim_dirty=False)  # 建懒算快照
    with mock.patch.object(_ser, "_anim_fingerprint") as fp:
        p = serialize_scene(scene, scale=1.0, anim_dirty=True)
    fp.assert_called(), "anim_dirty=True 必须重算指纹"
    assert len(p["animations"]) == 1


def test_animation_cache_invalidated_on_keyframe_change():
    """动画数据变化(keyframe 值)时指纹失效,重新采样。"""
    from blender_addon.serializer import _anim_cache
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    act = FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)])
    e.animation_data = FakeAnimationData(act)
    scene = FakeScene([e])

    p1 = serialize_scene(scene, scale=1.0)
    anim1 = p1["animations"][0]["bones"]["uE"]["position"]

    # 改 keyframe 值:帧 10 从 1.0 → 3.0
    act.fcurves[0].keyframe_points[1].co = (10, 3.0)
    p2 = serialize_scene(scene, scale=1.0)
    anim2 = p2["animations"][0]["bones"]["uE"]["position"]
    assert anim2 != anim1, "keyframe 变更应重新采样"
    assert abs(anim2[1]["value"][0] - (-3.0)) < 1e-6, "新采样值应为 -3（翻 X 语义）"


def test_animation_cache_invalidated_on_frame_range_change():
    """改 Blender 播放范围(frame_start/end)时指纹失效,length 重新采样。

    回归:length 跟随播放范围后,指纹若不含 frame_start/end,改播放长度
    会命中旧缓存,Blockbench 动画长度不更新。
    """
    from blender_addon.serializer import _anim_cache
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])

    p1 = serialize_scene(scene, scale=1.0)
    len1 = p1["animations"][0]["length"]
    assert abs(len1 - 39.0 / 24.0) < 1e-4  # (40−1)/24,默认播放范围

    # 改播放范围:1..100 → length 应变为 99/24
    scene.frame_end = 100
    p2 = serialize_scene(scene, scale=1.0)
    len2 = p2["animations"][0]["length"]
    assert abs(len2 - 99.0 / 24.0) < 1e-4, "改播放范围后 length 应更新"
    assert len(_anim_cache) == 2, "播放范围变化应新增缓存条目"


def test_time_mode_normalized_maps_first_frame_to_zero():
    """归一化模式:动画首帧映射到 time 0。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(10, 0.0), (20, 1.0)], axis=0),
                 _fcurve('location', [(10, 0.0)], axis=1),
                 _fcurve('location', [(10, 0.0)], axis=2)],
        frame_range=(10, 20)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0, time_mode='normalized')
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    assert len(ch) == 2
    # 首帧 10 → time 0;帧 20 → (20−10)/24
    assert abs(ch[0]["time"]) < 1e-6
    assert abs(ch[1]["time"] - 10.0 / 24.0) < 1e-3
    length = payload["animations"][0]["length"]
    assert abs(length - 39.0 / 24.0) < 1e-3  # 播放范围 (40−1)/fps,与 action 范围无关


def test_time_mode_frame_direct_keeps_frame_number():
    """帧号直映模式(默认):帧 N 相对播放范围起点 → time (N−frame_start)/24。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(10, 0.0), (20, 1.0)], axis=0),
                 _fcurve('location', [(10, 0.0)], axis=1),
                 _fcurve('location', [(10, 0.0)], axis=2)],
        frame_range=(10, 20)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0, time_mode='frame')
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    assert abs(ch[0]["time"] - 9.0 / 24.0) < 1e-3  # (10−1)/24
    assert abs(ch[1]["time"] - 19.0 / 24.0) < 1e-3  # (20−1)/24
    length = payload["animations"][0]["length"]
    assert abs(length - 39.0 / 24.0) < 1e-3  # 播放范围 (40−1)/fps


def test_time_mode_change_invalidates_cache():
    """切换时间模式 → 指纹失效,重新采样(缓存含 time_mode)。"""
    from blender_addon.serializer import _anim_cache
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(10, 0.0), (20, 1.0)], axis=0),
                 _fcurve('location', [(10, 0.0)], axis=1),
                 _fcurve('location', [(10, 0.0)], axis=2)],
        frame_range=(10, 20)))
    scene = FakeScene([e])

    p1 = serialize_scene(scene, scale=1.0, time_mode='frame')
    t1 = p1["animations"][0]["bones"]["uE"]["position"][0]["time"]
    p2 = serialize_scene(scene, scale=1.0, time_mode='normalized')
    t2 = p2["animations"][0]["bones"]["uE"]["position"][0]["time"]
    assert abs(t1 - 9.0 / 24.0) < 1e-3  # frame 模式:(10−1)/24
    assert abs(t2) < 1e-6
    assert len(_anim_cache) == 2, "两种模式各占一个缓存条目"


def test_geom_cache_reuses_when_unchanged():
    """相同输入两次序列化 → 几何输出一致（命中缓存）。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)))
    c = FakeObj("C", "uC", 'MESH', FakeMatrix((5.0, 0.0, 0.0)), dims=(2.0, 2.0, 2.0))
    scene = FakeScene([e, c], name='s1')
    p1 = serialize_scene(scene, scale=1.0)
    p2 = serialize_scene(scene, scale=1.0)
    assert p1["bones"] == p2["bones"]
    assert p1["cubes"] == p2["cubes"]


def test_geom_cache_invalidates_on_transform_change():
    """变换变化 → 缓存失效，pivot 更新。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)))
    scene = FakeScene([e], name='s1')
    p1 = serialize_scene(scene, scale=1.0)
    e.matrix_world = FakeMatrix((9.0, 2.0, 3.0))
    p2 = serialize_scene(scene, scale=1.0)
    assert p1["bones"][1]["pivot"] != p2["bones"][1]["pivot"], \
        "变换变化应失效几何缓存"


def test_geom_cache_invalidates_on_rename():
    """对象重命名 → 缓存失效，name 更新。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)))
    scene = FakeScene([e], name='s1')
    p1 = serialize_scene(scene, scale=1.0)
    e.name = "E2"
    p2 = serialize_scene(scene, scale=1.0)
    assert p1["bones"][1]["name"] != p2["bones"][1]["name"], \
        "重命名应失效几何缓存"


def test_scene_rename_keeps_stable_scene_id():
    """场景重命名 → scene_id 不变（稳定 id），几何缓存命中不触发全清。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)))
    scene = FakeScene([e], name='s1')
    p1 = serialize_scene(scene, scale=1.0)
    assert p1["scene_id"] == scene.blockblend_id, "首次序列化应自动生成稳定 id"
    scene.name = 's2'
    p2 = serialize_scene(scene, scale=1.0)
    assert p1["scene_id"] == p2["scene_id"], "重命名不改变 scene_id"
    assert p1["bones"] == p2["bones"], "重命名不应失效几何缓存"


def test_dict_scene_without_id_falls_back_to_name():
    """dict 形式场景（无 blockblend_id）→ scene_id 回退场景名。"""
    scene = {"objects": [], "name": "mymodel"}
    p1 = serialize_scene(scene, scale=1.0)
    assert p1["scene_id"] == "mymodel"
    p2 = serialize_scene(scene, scale=1.0)
    assert p2["scene_id"] == "mymodel", "dict 形式无写回，保持稳定"



# ── 动画 id 统一（M2）：blockblend_id 稳定标识 ───────────────────────


def _anim_scene(action):
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(action)
    return FakeScene([e])


def _one_keyframe_action(name):
    return FakeAction(name, [_fcurve('location', [(1, 0.0)], axis=0)])


def test_animation_id_stable_and_name_change_keeps_id():
    """动画 id = blockblend_id：改名不删旧建新（BB 端 Animation 保持）。"""
    from blender_addon.serializer import _action_id
    action = _one_keyframe_action("Walk")
    scene = _anim_scene(action)
    p1 = serialize_scene(scene, scale=1.0)
    anim_id = p1["animations"][0]["id"]
    # 首次序列化写回 blockblend_id（与 _obj_id 同模式）
    assert _action_id(action) == anim_id
    # 改名后 id 不变
    action.name = "Run"
    scene2 = _anim_scene(action)
    p2 = serialize_scene(scene2, scale=1.0)
    assert p2["animations"][0]["id"] == anim_id
    assert p2["animations"][0]["name"] == "Run"
    # 改名应失效动画缓存（name 进指纹）
    assert len(_anim_cache) == 2


def test_animation_id_reuses_existing_blockblend_id():
    """预设 blockblend_id（如反向拉取写入）→ 沿用，不重新生成。"""
    from blender_addon.serializer import _action_id
    action = _one_keyframe_action("Walk")
    action.blockblend_id = "prefixed-id-1"
    scene = _anim_scene(action)
    payload = serialize_scene(scene, scale=1.0)
    assert payload["animations"][0]["id"] == "prefixed-id-1"
    assert _action_id(action) == "prefixed-id-1"


# ── 孤儿 action 清理（M2）─────────────────────────────────────────


class _FakeData:
    """最小 data 容器：actions（list，支持 remove）+ objects。"""
    def __init__(self):
        self.actions = []
        self.objects = []


def test_prune_orphan_actions_removes_only_plugin_managed_unreferenced():
    from blender_addon.serializer import prune_orphan_actions
    data = _FakeData()
    a_user = FakeAction("UserAnim", [])                       # 无 id → 不碰
    a_orphan = FakeAction("Orphan", [])
    a_orphan.blockblend_id = "id2"                            # 有 id 无引用 → 删
    a_live = FakeAction("Live", [])
    a_live.blockblend_id = "id3"
    obj = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    obj.animation_data = FakeAnimationData(a_live)             # 有引用 → 保留
    data.actions.extend([a_user, a_orphan, a_live])
    data.objects.append(obj)

    removed = prune_orphan_actions(data)
    assert removed == 1
    assert data.actions == [a_user, a_live]


def test_prune_orphan_actions_keeps_shared_action():
    """共享 action（多个对象引用）不删。"""
    from blender_addon.serializer import prune_orphan_actions
    data = _FakeData()
    shared = FakeAction("Shared", [])
    shared.blockblend_id = "id-s"
    o1 = FakeObj("A", "uA", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    o2 = FakeObj("B", "uB", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    o1.animation_data = FakeAnimationData(shared)
    o2.animation_data = FakeAnimationData(shared)
    data.actions.append(shared)
    data.objects.extend([o1, o2])
    assert prune_orphan_actions(data) == 0
    assert data.actions == [shared]


def test_payload_fingerprint_stable_and_sensitive():
    """payload 内容指纹：稳定、顺序无关、内容敏感（watcher ack 基线用）。"""
    from blender_addon.coord import payload_fingerprint
    p1 = {"bones": [{"id": "b1", "name": "B"}], "cubes": [], "animations": [],
          "scene_id": "s"}
    p2 = {"cubes": [], "animations": [], "bones": [{"id": "b1", "name": "B"}],
          "scene_id": "s"}
    p3 = {"bones": [{"id": "b1", "name": "B2"}], "cubes": [], "animations": [],
          "scene_id": "s"}
    assert payload_fingerprint(p1) == payload_fingerprint(p2), "键序无关"
    assert payload_fingerprint(p1) != payload_fingerprint(p3), "内容敏感"
    assert len(payload_fingerprint(p1)) == 32


def _full_payload():
    return {
        "protocol": "blockblend", "version": 3, "source": "blender",
        "scene_id": "m", "scale": 16.0,
        "bones": [
            {"id": "bb_root", "name": "bb_root", "parent": None,
             "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
            {"id": "b1", "name": "B1", "parent": "bb_root",
             "pivot": [0.0, 16.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
        ],
        "cubes": [
            {"id": "c1", "name": "C1", "bone": "b1",
             "origin": [0.0, 0.0, 0.0], "size": [16.0, 16.0, 16.0],
             "pivot": [8.0, 8.0, 8.0], "rotation": [0.0, 0.0, 0.0],
             "inflate": 0.0},
        ],
        "animations": [],
    }


def test_to_incremental_first_push_is_full():
    """prev_fps 为空（首推/重载）→ 全量快照（无 deleted 字段）+ 指纹表。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    inc, fps = to_incremental(p, None)
    assert inc is p, "首推原样返回全量"
    assert "deleted" not in inc
    assert set(fps) == {"b:bb_root", "b:b1", "c:c1"}


def test_to_incremental_sends_only_changed():
    """增量：只发指纹变化的对象，deleted 空数组（增量语义标记）。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    _, prev = to_incremental(p, None)
    p2 = _full_payload()
    p2["cubes"][0]["origin"] = [16.0, 0.0, 0.0]  # 移动 cube
    inc, fps = to_incremental(p2, prev)
    assert inc["bones"] == [], "bone 未变化不发"
    assert [c["id"] for c in inc["cubes"]] == ["c1"], "只发变化的 cube"
    assert inc["deleted"] == []
    # 指纹表：未变对象一致，变化对象（c1）指纹随之更新
    assert fps["b:b1"] == prev["b:b1"]
    assert fps["c:c1"] != prev["c:c1"]


def test_to_incremental_parent_translate_skips_children():
    """父 bone 平移 + 子 cube 绝对 origin 同步平移 → 子指纹不变，增量不发 cube。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    _, prev = to_incremental(p, None)
    p2 = _full_payload()
    p2["bones"][1]["pivot"] = [0.0, 32.0, 0.0]
    p2["cubes"][0]["origin"] = [0.0, 16.0, 0.0]
    p2["cubes"][0]["pivot"] = [8.0, 24.0, 8.0]
    inc, fps = to_incremental(p2, prev)
    assert [b["id"] for b in inc["bones"]] == ["b1"]
    assert inc["cubes"] == [], "局部相对父未变，不发 cube"
    assert fps["c:c1"] == prev["c:c1"]



def test_to_incremental_deleted_on_removal():
    """删除对象 → deleted 列出 id（去前缀），变化对象正常发。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    _, prev = to_incremental(p, None)
    p2 = _full_payload()
    del p2["cubes"][0]  # 删 cube c1
    p2["bones"][1]["pivot"] = [0.0, 32.0, 0.0]  # 移动 bone b1
    inc, _ = to_incremental(p2, prev)
    assert [b["id"] for b in inc["bones"]] == ["b1"]
    assert inc["cubes"] == []
    assert inc["deleted"] == ["c1"], "被删对象进 deleted"


def test_to_incremental_unchanged_has_empty_arrays():
    """无变化 → 空数组 + deleted 空（增量 payload 仍带 deleted 字段标记增量）。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    _, prev = to_incremental(p, None)
    inc, _ = to_incremental(_full_payload(), prev)
    assert inc["bones"] == [] and inc["cubes"] == [] and inc["animations"] == []
    assert inc["deleted"] == []


def test_to_incremental_animation_change_sent():
    """动画 keyframe 变化 → 增量含动画（指纹覆盖 keyframe 细节）。"""
    from blender_addon.serializer import to_incremental
    p = _full_payload()
    p["animations"] = [{"id": "anim1", "name": "Walk", "length": 2.0,
                         "loop": "once", "fps": 24,
                         "bones": {"b1": {"rotation": [], "position": [],
                                             "scale": []}}}]
    _, prev = to_incremental(p, None)
    p2 = dict(p)
    p2["animations"] = [{"id": "anim1", "name": "Walk", "length": 2.0,
                          "loop": "once", "fps": 24,
                          "bones": {"b1": {"rotation": [],
                                              "position": [{"time": 0.5, "value": [1, 0, 0],
                                                             "interpolation": "linear"}],
                                              "scale": []}}}]
    inc, _ = to_incremental(p2, prev)
    assert len(inc["animations"]) == 1, "动画变化进增量"
    assert inc["animations"][0]["id"] == "anim1"


# ── BL→BB 增量同步（2026-08-07，对称 BB→BL sentFps）────────────────────

def _inc_payload(bones, cubes, animations, scene_id="s"):
    return {"protocol": "blockblend", "version": 3, "source": "blender",
            "scene_id": scene_id, "scale": 1.0,
            "bones": bones, "cubes": cubes, "animations": animations}


def test_to_incremental_first_push_is_full():
    """首推（prev_fps 为空）→ 全量快照，不带 deleted（接收端差集删除）。"""
    from blender_addon.serializer import to_incremental
    payload = _inc_payload(
        bones=[{"id": "bb_root", "name": "bb_root", "parent": None,
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
               {"id": "b1", "name": "B", "parent": "bb_root",
                "pivot": [1, 2, 3], "rotation": [0, 0, 0]}],
        cubes=[{"id": "c1", "name": "C", "bone": "b1", "origin": [0, 0, 0],
                "size": [1, 1, 1], "pivot": [1, 2, 3], "rotation": [0, 0, 0],
                "inflate": 0.0, "uv": None, "texture": None}],
        animations=[])
    inc, next_fps = to_incremental(payload, None)
    assert inc is payload, "prev 为空 → 原样全量（不带 deleted）"
    assert "deleted" not in inc
    assert next_fps["b:b1"] == next_fps["b:b1"]  # 指纹表生成
    assert "b:bb_root" in next_fps and "c:c1" in next_fps


def test_to_incremental_only_changed_objects():
    """增量：只带指纹变化的对象 + deleted（上次有当前无）。"""
    from blender_addon.serializer import to_incremental
    base = _inc_payload(
        bones=[{"id": "bb_root", "name": "bb_root", "parent": None,
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
               {"id": "b1", "name": "B", "parent": "bb_root",
                "pivot": [1, 2, 3], "rotation": [0, 0, 0]},
               {"id": "b2", "name": "B2", "parent": "bb_root",
                "pivot": [4, 5, 6], "rotation": [0, 0, 0]}],
        cubes=[{"id": "c1", "name": "C", "bone": "b1", "origin": [0, 0, 0],
                "size": [1, 1, 1], "pivot": [1, 2, 3], "rotation": [0, 0, 0],
                "inflate": 0.0, "uv": None, "texture": None}],
        animations=[])
    _, prev_fps = to_incremental(base, None)

    # b2 被删、b1 平移；cube 绝对坐标跟随（局部相对父不变）
    moved = _inc_payload(
        bones=[{"id": "bb_root", "name": "bb_root", "parent": None,
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
               {"id": "b1", "name": "B", "parent": "bb_root",
                "pivot": [9, 9, 9], "rotation": [0, 0, 0]}],
        cubes=[{"id": "c1", "name": "C", "bone": "b1", "origin": [8, 7, 6],
                "size": [1, 1, 1], "pivot": [9, 9, 9], "rotation": [0, 0, 0],
                "inflate": 0.0, "uv": None, "texture": None}],
        animations=[])
    inc, next_fps = to_incremental(moved, prev_fps)
    assert "deleted" in inc
    assert [b["id"] for b in inc["bones"]] == ["b1"], "只带变化的 bone"
    assert inc["cubes"] == [], "未变化 cube 不带"
    assert inc["deleted"] == ["b2"], "删除的 bone 进 deleted（去前缀）"
    # 全量场景：deleted 存在 = 增量（与 BB 端语义一致）
    assert "bb_root" not in [b["id"] for b in inc["bones"]], "bb_root 未变不进增量"


def test_to_incremental_animation_change_only():
    """动画变化：只带变化的 animation。"""
    from blender_addon.serializer import to_incremental
    anim1 = {"id": "a1", "name": "Walk", "length": 2.0, "loop": "loop",
             "fps": 24, "bones": {}}
    base = _inc_payload([], [], [anim1])
    _, prev_fps = to_incremental(base, None)

    anim1_changed = dict(anim1, length=3.0)
    changed = _inc_payload([], [], [anim1_changed])
    inc, _ = to_incremental(changed, prev_fps)
    assert [a["id"] for a in inc["animations"]] == ["a1"], "动画变化 → 带"
    assert inc["cubes"] == [] and inc["bones"] == []

    # 删除动画 → deleted
    gone = _inc_payload([], [], [])
    inc2, _ = to_incremental(gone, prev_fps)
    assert inc2["deleted"] == ["a1"]


def test_to_incremental_uv_texture_change_invalidates_cube_fp():
    """cube 的 uv/纹理变化进指纹 → 增量必带（否则 BL 端不重建 mesh）。"""
    from blender_addon.serializer import to_incremental
    cube = {"id": "c1", "name": "C", "bone": "bb_root", "origin": [0, 0, 0],
            "size": [1, 1, 1], "pivot": [1, 2, 3], "rotation": [0, 0, 0],
            "inflate": 0.0, "uv": None, "texture": None}
    base = _inc_payload([], [cube], [])
    _, prev_fps = to_incremental(base, None)
    cube_tex = dict(cube, texture="grass")
    inc, _ = to_incremental(_inc_payload([], [cube_tex], []), prev_fps)
    assert [c["id"] for c in inc["cubes"]] == ["c1"]


def test_to_incremental_cross_scene_prev_fps_pollutes_deleted():
    """跨场景 diff：旧场景指纹表会让新场景全部对象进 deleted（误删风险）。

    场景 A 推送后切换到场景 B（复制场景时 blockblend_id 保留）：B 的对象
    与 A 完全不同，但 prev_fps 还是 A 的——B 的新对象全算「新增」（正确），
    A 的旧对象全算「删除」进 deleted（错误：B 里根本没有这些 id，BB 端若
    按 blockblend_id 删会误删仍存在的共享对象）。watcher 已按 scene_id
    强制全量首推（见 test_watcher），此处验证 to_incremental 的原始行为
    暴露该风险，防止未来误用旧基线。
    """
    from blender_addon.serializer import to_incremental
    payload_a = _inc_payload(
        bones=[{"id": "bb_root", "name": "bb_root", "parent": None,
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
               {"id": "boneA", "name": "A", "parent": "bb_root",
                "pivot": [0, 16, 0], "rotation": [0, 0, 0]}],
        cubes=[{"id": "cubeA", "name": "CA", "bone": "boneA",
                "origin": [0, 0, 0], "size": [16, 16, 16],
                "pivot": [8, 8, 8], "rotation": [0, 0, 0], "inflate": 0}],
        animations=[])
    _, prev_fps = to_incremental(payload_a, None)

    payload_b = _inc_payload(
        bones=[{"id": "bb_root", "name": "bb_root", "parent": None,
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
               {"id": "boneB", "name": "B", "parent": "bb_root",
                "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
        cubes=[{"id": "cubeB", "name": "CB", "bone": "boneB",
                "origin": [0, 0, 0], "size": [8, 8, 8],
                "pivot": [4, 4, 4], "rotation": [0, 0, 0], "inflate": 0}],
        animations=[])
    inc, _ = to_incremental(payload_b, prev_fps)
    # 缺陷暴露：deleted 含场景 A 的 id（boneA/cubeA）——B 场景里没有它们
    assert "boneA" in inc["deleted"], "旧场景对象被误判为删除"
    assert "cubeA" in inc["deleted"]


# ── 正向 UV / 材质（Blender 原生 UV 编辑 → Blockbench）────────────────

from blender_addon import coord as _coord
from blender_addon.serializer import _cube_uv, _material_name, _texture_size

# BB 面名 → Blender 局部法线（BL_AXIS_TO_FACE 的逆）
_FACE_NORMAL = {
    'west': (1.0, 0.0, 0.0), 'east': (-1.0, 0.0, 0.0),
    'south': (0.0, 1.0, 0.0), 'north': (0.0, -1.0, 0.0),
    'up': (0.0, 0.0, 1.0), 'down': (0.0, 0.0, -1.0),
}


class _V:
    def __init__(self, co):
        self.co = co


class _Poly:
    def __init__(self, normal, loop_indices, vertices):
        self.normal = normal
        self.loop_indices = loop_indices
        self.vertices = vertices


class _UVCell:
    def __init__(self, uv):
        self.uv = uv


class _Layer:
    def __init__(self, data):
        self.data = data


class _Layers:
    def __init__(self, data):
        self.active = _Layer(data)


class _Mat:
    def __init__(self, name, image_size=None):
        self.name = name
        self.node_tree = None
        if image_size is not None:
            img = type("I", (), {"size": image_size})()
            node = type("N", (), {"image": img})()
            self.node_tree = type("T", (), {"nodes": [node]})()


class _FwdMesh:
    """Blender 忠实 mesh 桩：vertices(.co) / polygons(.normal,.loop_indices,
    .vertices) / uv_layers.active.data(.uv) / materials。"""
    def __init__(self, vertices, polygons, uvs, materials=None):
        self.vertices = vertices
        self.polygons = polygons
        self.uv_layers = _Layers(uvs) if uvs is not None else None
        self.materials = materials or []


def _build_bl_cube_mesh(origin, size, pivot, uv_rects, tex_size, scale=1.0,
                        materials=None):
    """按 importer 建网格的同一规则造一个 Blender cube（顶点 + 六面 + UV 层）。

    这样 `_cube_uv` 的输出就能与原始 BB 矩形直接对照——正向必须是反向的
    严格逆，任何一端改了角表/轴映射，round-trip 立刻失配。
    """
    w, h = float(tex_size[0]), float(tex_size[1])
    verts = []
    for i in range(8):
        p = [origin[j] + (size[j] if i & (1 << j) else 0.0) for j in range(3)]
        d = [p[j] - pivot[j] for j in range(3)]
        verts.append(_V(_coord.to_bl_vec(d, scale)))
    polys, uvs = [], []
    table = _coord.face_corner_uv_map()
    for idx, side in enumerate(_coord.FACE_SIDES_MESH):
        vids = _coord.CUBE_MESH_FACES[idx]
        base = len(uvs)
        polys.append(_Poly(_FACE_NORMAL[side], list(range(base, base + 4)), list(vids)))
        if side not in uv_rects:
            # 真实 Blender：mesh 恒有 6 面，未展的面 UV 全 0（不是没有该面）
            for _ in vids:
                uvs.append(_UVCell((0.0, 0.0)))
            continue
        rect = uv_rects[side]["uv"]
        rot = int(uv_rects[side].get("rotation", 0) or 0)
        for vi in vids:
            bits = (vi & 1, (vi >> 1) & 1, (vi >> 2) & 1)
            a, b = _coord.rot_uv_corner(table[side][bits], rot // 90)
            u = rect[0] if a == 0 else rect[2]
            v = rect[1] if b == 0 else rect[3]
            uvs.append(_UVCell((u / w, 1.0 - v / h)))   # importer 写 UV 的公式
    return _FwdMesh(verts, polys, uvs, materials)


def test_forward_uv_recovers_bb_rects_and_rotation():
    """Blender UV 层 → BB 每面矩形 + rotation，与原始 BB 数据逐面相等。

    这是「在 Blender 里展 UV 能同步到 Blockbench」的核心契约：正向提取必须
    是 importer 写 UV 的严格逆（含 rotation），否则 BB→BL→BB 一圈 UV 就变了。
    """
    tex_size = [64, 32]
    rects = {
        'north': {"uv": [0, 0, 8, 8]},
        'south': {"uv": [8, 0, 16, 8], "rotation": 90},
        'east': {"uv": [16, 4, 24, 20], "rotation": 180},
        'west': {"uv": [24, 0, 32, 8], "rotation": 270},
        'up': {"uv": [2, 6, 10, 30]},
        'down': {"uv": [32, 0, 40, 8]},
    }
    mesh = _build_bl_cube_mesh([0, 0, 0], [8, 8, 8], [4, 4, 4], rects, tex_size)
    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    got = _cube_uv(obj, mesh, tex_size)
    assert got is not None, "有 UV 层必须产出 uv 数据"
    assert set(got) == set(rects), "六面齐全"
    for side, want in rects.items():
        assert got[side]["uv"] == pytest.approx(want["uv"]), f"{side} 矩形"
        assert got[side].get("rotation", 0) == want.get("rotation", 0), f"{side} 旋转"


def test_forward_uv_only_enabled_faces_present():
    """只展了部分面 → payload 只含这些面（接收端据此把其余面 enabled=false）。"""
    tex_size = [64, 64]
    rects = {'north': {"uv": [0, 0, 8, 8]}, 'up': {"uv": [8, 8, 16, 16]}}
    mesh = _build_bl_cube_mesh([0, 0, 0], [8, 8, 8], [4, 4, 4], rects, tex_size)
    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    got = _cube_uv(obj, mesh, tex_size)
    assert set(got) == {'north', 'up'}


def test_forward_uv_none_without_layer_or_texture_size():
    """无 UV 层 / 无纹理尺寸 → uv 必须是 None。

    None 是给接收端的信号：完全不碰 BB 的面数据。若这里误返回 {} 或全零
    矩形，用户在 Blockbench 里展好的 UV 会被一次纯几何同步抹掉。
    """
    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    rects = {'north': {"uv": [0, 0, 8, 8]}}
    mesh_no_layer = _build_bl_cube_mesh([0, 0, 0], [8, 8, 8], [4, 4, 4], rects, [64, 64])
    mesh_no_layer.uv_layers = None
    assert _cube_uv(obj, mesh_no_layer, [64, 64]) is None
    mesh = _build_bl_cube_mesh([0, 0, 0], [8, 8, 8], [4, 4, 4], rects, [64, 64])
    assert _cube_uv(obj, mesh, None) is None, "无纹理尺寸无法把 0..1 还原成像素"


def test_forward_uv_survives_arbitrary_face_order():
    """面序/环序任意（用户自建的 Blender cube 与 importer 建的完全不同）
    仍能正确归位——面靠法线定位、角靠 BB 空间极值定位，不依赖下标。"""
    tex_size = [64, 32]
    rects = {s: {"uv": [i * 4, 0, i * 4 + 4, 8]}
             for i, s in enumerate(_coord.FACE_SIDES_MESH)}
    mesh = _build_bl_cube_mesh([0, 0, 0], [8, 8, 8], [4, 4, 4], rects, tex_size)
    mesh.polygons = list(reversed(mesh.polygons))   # 打乱面序
    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    got = _cube_uv(obj, mesh, tex_size)
    for side, want in rects.items():
        assert got[side]["uv"] == pytest.approx(want["uv"]), f"{side} 面序无关"


def test_texture_name_and_size_sources():
    """材质名 → texture；尺寸优先取材质图像，回退对象自定义属性。"""
    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    obj._props = {}
    mesh = _FwdMesh([], [], None, materials=[_Mat("skin", image_size=(128, 64))])
    assert _material_name(mesh) == "skin"
    assert _texture_size(obj, mesh) == [128, 64], "优先用材质里的图像尺寸"
    # 无图像 → 回退自定义属性（BB→BL 导入时记下的原始尺寸）
    mesh_noimg = _FwdMesh([], [], None, materials=[_Mat("skin")])
    obj2 = FakeObj("Cube", "u2", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    obj2["blockblend_texture_size"] = (64, 32)
    assert _texture_size(obj2, mesh_noimg) == [64, 32]
    # 都没有 → None
    obj3 = FakeObj("Cube", "u3", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    assert _texture_size(obj3, mesh_noimg) is None
    assert _material_name(_FwdMesh([], [], None)) is None


def test_forward_visibility_follows_blender_hide():
    """在 Blender 里隐藏对象（H 键 / 显示器图标）→ BB cube visibility=false。

    两个原生开关任一为真即隐藏：hide_get() 是大纲眼睛（按 H 走这条），
    hide_viewport 是显示器图标（随 .blend 保存）。
    """
    from blender_addon.serializer import _cube_visible

    obj = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    obj.hide_viewport = False
    obj.hide_get = lambda: False
    assert _cube_visible(obj) is True

    obj.hide_get = lambda: True          # 按 H 隐藏
    assert _cube_visible(obj) is False

    obj.hide_get = lambda: False
    obj.hide_viewport = True             # 关显示器图标
    assert _cube_visible(obj) is False

    # hide_get 不可用（无 view layer）→ 只看 hide_viewport，不炸
    obj.hide_viewport = False
    obj.hide_get = lambda: (_ for _ in ()).throw(RuntimeError("no view layer"))
    assert _cube_visible(obj) is True


def test_cube_payload_carries_visibility_inflate_and_texture():
    """cube payload 必须带 visibility / inflate / texture 三个原生属性字段。

    回归：这些字段以前要么不产出（uv/texture/texture_size 全缺），要么恒为
    固定值（inflate 硬编码 0），Blender 侧对应的原生操作全部同步不出去。
    """
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)),
                   dims=(1.0, 1.0, 1.0))
    cube.hide_viewport = True                 # 隐藏
    cube["blockblend_inflate"] = 2.5
    c = serialize_scene({"objects": [cube], "name": "x"}, scale=1.0)["cubes"][0]
    assert c["visibility"] is False, "隐藏对象必须同步为不可见"
    assert c["inflate"] == pytest.approx(2.5), "inflate 走对象自定义属性"
    assert "uv" in c and "texture" in c and "texture_size" in c


def test_visibility_and_uv_change_object_fingerprint():
    """切换可见性 / 改 inflate 必须让指纹变化，否则增量同步漏推。

    这两项都不改变矩阵和 dimensions——不进指纹的话，在 Blender 里按 H 或
    调 inflate，watcher 认为「无变化」，编辑静默丢失。
    """
    from blender_addon.serializer import _obj_sig

    def make():
        o = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)),
                    dims=(1.0, 1.0, 1.0))
        o.hide_viewport = False
        return o

    base = _obj_sig(make())
    hidden = make()
    hidden.hide_viewport = True
    assert _obj_sig(hidden) != base, "可见性变化必须改指纹"
    inflated = make()
    inflated["blockblend_inflate"] = 1.0
    assert _obj_sig(inflated) != base, "inflate 变化必须改指纹"


def test_incremental_fingerprint_covers_new_cube_fields():
    """增量指纹覆盖 uv/texture/texture_size/visibility：任一变化都要重推。"""
    from blender_addon.serializer import object_fingerprints

    def payload(**over):
        c = {"id": "c1", "name": "C", "bone": "bb_root",
             "origin": [0, 0, 0], "size": [1, 1, 1], "pivot": [0, 0, 0],
             "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
             "texture": None, "texture_size": None, "visibility": True}
        c.update(over)
        return {"bones": [], "cubes": [c], "animations": []}

    base = object_fingerprints(payload())["c:c1"]
    for field, val in (
            ("visibility", False),
            ("inflate", 3.0),
            ("texture", "skin"),
            ("texture_size", [64, 32]),
            ("uv", {"north": {"uv": [0, 0, 8, 8]}})):
        assert object_fingerprints(payload(**{field: val}))["c:c1"] != base, \
            f"{field} 变化必须改增量指纹"


class _SingularMatrix(FakeMatrix):
    """模拟真实 mathutils：scale 轴为 0 时 inverted() 抛 ValueError。

    真实 Blender 里父 Empty scale=(1,1,0)（或极小值）时 matrix_world 奇异，
    `.inverted()` 抛 `Matrix.invert(ed): matrix does not have an inverse` →
    整次序列化崩溃（「史山」模型实测，2026-08-18）。serializer._safe_inverse
    必须捕获并回退到「父只当平移」近似。
    """
    def inverted(self):
        raise ValueError("matrix does not have an inverse")


def test_serialize_survives_singular_parent_matrix():
    """父 Empty 矩阵奇异（scale 轴 0）时序列化不崩，其余对象照常输出。

    回归（2026-08-18）：_local_matrix_parts / _local_matrix_scale /
    _apply_rot_inv 三处 `matrix.inverted()` 对奇异矩阵抛 ValueError → watcher
    序列化失败、同步静默。现在 _safe_inverse 返回 None → 回退世界变换近似。
    """
    # 父 Empty：矩阵奇异（scale 0）。FakeMatrix 构造正常矩阵，再包一层抛异常。
    parent = FakeObj("P", "uP", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    parent.matrix_world = _SingularMatrix((0.0, 0.0, 0.0))
    # 子 cube 挂在奇异父下
    cube = FakeObj("C", "uC", 'MESH', FakeMatrix((1.0, 2.0, 3.0)),
                   dims=(2.0, 2.0, 2.0), parent=parent)
    cube.matrix_world = _SingularMatrix((1.0, 2.0, 3.0))
    scene = {"objects": [parent, cube], "name": "x"}

    payload = serialize_scene(scene, scale=1.0)  # 不应抛 ValueError
    cube_ids = [c["id"] for c in payload["cubes"]]
    assert "uC" in cube_ids, "奇异父下的 cube 也要输出"
    c = payload["cubes"][0]
    assert c["size"] == [2.0, 2.0, 2.0], "尺寸照常（dimensions 与父矩阵无关）"
