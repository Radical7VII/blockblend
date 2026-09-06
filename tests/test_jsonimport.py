"""jsonimport（mcblend 原版离线导入）纯函数测试。

验证坐标系统与 mcblend 一致（**不翻 X**）：位置 `[x, z, y] / 16`、
旋转 `(rx, rz, -ry)`、平移 `(origin − pivot + size/2)`、尺寸 `±(size/2)/16`。
这些函数是 mcblend build_with_empties 的 `_mc_pivot/_mc_rotate/
_mc_translate/_mc_set_size` 逐行复刻（Nusiq/mcblend importer.py，MIT）。
"""
import math

from blender_addon.jsonimport import (_mc_vec, _mc_rotation,
                                      _mc_translate_delta,
                                      _mc_set_size_positions,
                                      _plan_import)


def test_mc_vec_no_x_flip():
    """mcblend 位置 `[x, z, y] / 16`：**不翻 X**（与同步路径 to_bl_vec 相反）。"""
    assert _mc_vec([8, 4, 2]) == (0.5, 0.125, 0.25)
    assert _mc_vec([-8, 0, 0]) == (-0.5, 0.0, 0.0), "X 保持原号（不镜像）"
    assert _mc_vec([0, 16, 8]) == (0.0, 0.5, 1.0)


def test_mc_rotation_no_x_flip():
    """mcblend 旋转 `(rx, rz, -ry)` 弧度（Euler XZY）：Y 反号、X 不反。"""
    r = _mc_rotation([10, 20, 30])
    assert r == (math.radians(10), math.radians(30), -math.radians(20))
    r2 = _mc_rotation([-10, 0, 0])
    assert r2 == (-math.radians(10), 0.0, 0.0), "X 保持原号（不镜像）"


def test_mc_translate_delta_no_x_flip():
    """mcblend 平移 `(origin − pivot + size/2)` swap /16，**不翻 X**。"""
    d = _mc_translate_delta([8, 0, 4], [4, 4, 4], [10, 2, 6])
    # origin swap (8,4,0) - pivot swap (10,6,2) + size/2 swap (2,2,2) 全部 /16
    assert d == ((8 - 10 + 2) / 16, (4 - 6 + 2) / 16, (0 - 2 + 2) / 16)
    assert d == (0.0, 0.0, 0.0)


def test_mc_set_size_positions():
    """mcblend 尺寸：±(size[[0,2,1]]/2)/16，**不翻 X**。"""
    pos = _mc_set_size_positions([8, 4, 16])
    # swap (8,16,4)/2/16 = (0.25, 0.5, 0.125)
    assert pos[0] == (-0.25, -0.5, -0.125)
    assert pos[7] == (0.25, 0.5, 0.125)
    assert len(pos) == 8


def test_mc_set_size_positions_inflate():
    """inflate 均匀外扩（与 mcblend 原版一致）。"""
    pos = _mc_set_size_positions([8, 8, 8], inflate=1.0)
    # (8,8,8) swap /2 + 1 → 5/16 = 0.3125
    assert abs(pos[0][0] + 0.3125) < 1e-9 and abs(pos[0][1] + 0.3125) < 1e-9


def test_cube_world_box_matches_mcblend():
    """完整 cube 世界盒（无父、无旋转）= origin..origin+size swap /16。

    模拟 mcblend：location = pivot swap/16，顶点 = size±/2 + (origin−pivot+size/2)。
    世界盒 = origin swap/16 .. (origin+size) swap/16（**不翻 X**）。
    """
    origin = [8, 0, 4]
    size = [4, 4, 4]
    pivot = [10, 2, 6]
    loc = _mc_vec(pivot)
    delta = _mc_translate_delta(origin, size, pivot)
    verts = [tuple(loc[j] + p[j] + delta[j] for j in range(3))
             for p in _mc_set_size_positions(size)]
    mn = tuple(min(v[i] for v in verts) for i in range(3))
    mx = tuple(max(v[i] for v in verts) for i in range(3))
    # 期望：origin swap /16 .. (origin+size) swap /16 = (0.5,0.25,0)..(0.75,0.5,0.25)
    assert mn == (8 / 16, 4 / 16, 0.0) and mx == (12 / 16, 8 / 16, 4 / 16), (mn, mx)


# ── 导入计划（GeometryImport 分块的纯数据输入，2026-08-21）───────────────


def _geom():
    """带父链/旋转/镜像/inflate/UV 的示例 geometry。"""
    return {"minecraft:geometry": [{
        "description": {"texture_width": 64, "texture_height": 32},
        "bones": [
            {"name": "root", "pivot": [0, 0, 0], "rotation": [0, 0, 0],
             "parent": None},
            {"name": "arm", "pivot": [0, 8, 0], "rotation": [0, 15, 0],
             "parent": "root"},
            {"name": "hand", "pivot": [8, 8, 0], "rotation": [0, 0, 0],
             "parent": "arm", "cubes": [
                 {"name": "hand1", "origin": [8, 0, 4], "size": [4, 4, 4],
                  "pivot": [10, 2, 6], "rotation": [10, 20, 30],
                  "inflate": 0.5, "mirror": True,
                  "uv": {"north": {"uv": [0, 0], "uv_size": [8, 8]}},
                  "texture": "skin"},
                 {"name": "hand2", "origin": [12, 0, 4], "size": [2, 4, 4],
                  "rotation": [0, 0, 0]},
             ]},
            {"name": "orphan", "pivot": [0, 0, 0], "rotation": [0, 0, 0],
             "parent": "missing"},
        ],
    }]}


def test_plan_import_phases_and_defaults():
    """计划阶段工作项与 mcblend 默认值语义（继承 inflate/mirror、pivot 默认 0）。"""
    plan = _plan_import(_geom(), with_armature=True)
    assert (plan["tex_w"], plan["tex_h"]) == (64, 32)
    assert plan["stats"] == {"bones": 4, "cubes": 2}
    # bones：全部 4 个（含 parent 缺失的 orphan）
    assert [b["name"] for b in plan["bones"]] == \
        ["root", "arm", "hand", "orphan"]
    # bone_parents：只有存在的父（orphan 的 "missing" 被过滤）
    assert plan["bone_parents"] == [("arm", "root"), ("hand", "arm")]
    # cube_parents：hand 的两个 cube 都挂 hand
    assert plan["cube_parents"] == [(0, "hand"), (1, "hand")]
    # 旋转：bone 只有 arm（15°），cube 只有 hand1（10,20,30）
    assert plan["bone_rotations"] == ["arm"]
    assert plan["cube_rotations"] == [0]
    # armature：edit_bones 全部 + 层级 + keep_transform 全部 cube
    assert plan["edit_bones"] == ["root", "arm", "hand", "orphan"]
    assert plan["edit_parents"] == [("arm", "root"), ("hand", "arm")]
    assert plan["keep_transform"] == [0, 1]
    # cube 解析：继承 bone 的 inflate/mirror、默认 pivot (0,0,0)
    c0 = plan["cubes"][0][1]
    assert c0["inflate"] == 0.5 and c0["mirror"] is True
    assert c0["texture"] == "skin" and c0["uv"]["north"] is not None
    c1 = plan["cubes"][1][1]
    assert c1["inflate"] == 0.0 and c1["mirror"] is False, "继承默认值"
    assert c1["pivot"] == [0.0, 0.0, 0.0], "pivot 默认 (0,0,0)（不是 origin）"
    assert c1["name"] == "hand2"


def test_plan_import_without_armature():
    """with_armature=False：无 edit_bones/keep_transform，cube 仍在 bone 下。"""
    plan = _plan_import(_geom(), with_armature=False)
    assert plan["edit_bones"] == []
    assert plan["keep_transform"] == []
    assert plan["cube_parents"] == [(0, "hand"), (1, "hand")], \
        "cube → bone Empty 的 parenting 与 armature 无关"


def test_plan_import_textures_and_no_wrap():
    """textures 入计划（分块创建）；无 minecraft:geometry 包装的结构兼容。"""
    plan = _plan_import(_geom(), textures=[{"name": "skin", "source": "x"}])
    assert plan["textures"] == [{"name": "skin", "source": "x"}]
    bare = _plan_import({"description": {"texture_width": 16},
                         "bones": [{"name": "b"}]})
    assert bare["stats"] == {"bones": 1, "cubes": 0}
    assert bare["tex_h"] == 16, "缺 texture_height 默认 16"


# ── 动画导入（BB→BL，2026-08-24：F3.1 反向，jsonimport 建 action/fcurve）──

from blender_addon.jsonimport import (_anim_rotation_to_bl, _anim_position_to_bl,
                                      _anim_scale_to_bl, _anim_frame_of,
                                      _anim_write_bone)
from blender_addon.serialize_mc import _rotation_from_euler_xzy, _pivot_from_bl


def test_anim_rotation_roundtrip():
    """rotation delta 逆映射 round-trip：写回 Blender 欧拉经 serialize_mc 正读还原。

    模拟 Blender：rotation_euler 槽位按 Euler('XZY') 序 = (ax, az, ay)（绕 X、
    绕 Z、绕 Y）；_mat_to_euler_xzy 返回同序，_rotation_from_euler_xzy 读回。
    2026-09-06 修：旧公式把 y/z 槽写反，round-trip [0,10,0] 落成 [0,0,10]。
    """
    d = (10.0, 20.0, 30.0)
    vec = _anim_rotation_to_bl(d)  # = (-rad d0, rad d2, rad d1)
    e = vec  # 槽位即 (ax, az, ay)
    back = _rotation_from_euler_xzy(e)
    assert all(abs(a - b) < 1e-6 for a, b in zip(back, d)), (back, d)


def test_anim_rotation_signs():
    """rotation 逆映射符号：x 反号，y↔z 槽互换（2026-09-06 修正后）。"""
    v = _anim_rotation_to_bl([10.0, 20.0, 30.0])
    assert v[0] == -math.radians(10.0)
    assert v[1] == math.radians(30.0), "槽1 = 绕Z = BB d2"
    assert v[2] == math.radians(20.0), "槽2 = 绕Y = BB d1"


def test_anim_position_roundtrip():
    """position delta 逆映射 round-trip：_pivot_from_bl 读回 BB 内部像素。"""
    d = (10.0, 20.0, 30.0)
    loc = _anim_position_to_bl(d)
    back = _pivot_from_bl(loc)
    assert all(abs(a - b) < 1e-6 for a, b in zip(back, d)), (back, d)


def test_anim_position_signs():
    """position 逆映射符号：x 反号（_pivot_from_bl 的 -lx·16）。"""
    loc = _anim_position_to_bl([16.0, 32.0, 8.0])
    assert loc[0] == -1.0, "X 反号"
    assert loc[1] == 0.5, "y = d2/16（BB z → BL y）"
    assert loc[2] == 2.0, "z = d1/16（BB y → BL z）"


def test_anim_scale_swap():
    """scale 逆映射 swap y/z（serialize_mc._pose_scale_delta 的逆）。"""
    s = _anim_scale_to_bl([2.0, 3.0, 4.0])
    assert s == (2.0, 4.0, 3.0)
    back = [s[0], s[2], s[1]]  # _pose_scale_delta 逻辑
    assert back == [2.0, 3.0, 4.0]


def test_anim_frame_of_seconds():
    """秒 → 帧：mcblend 0s = 帧 1。"""
    scene = _FakeScene(fps=24, frame_start=10)
    assert _anim_frame_of(scene, 0.0, 24.0) == 1.0
    assert _anim_frame_of(scene, 1.0, 24.0) == 25.0


# ── _anim_write_bone：fake armature/action ────────────────────────


class _FakeFCurves:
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


class _FakeKeyframePoint:
    def __init__(self, frame, value, interpolation='BEZIER'):
        self.co = (frame, value)
        self.interpolation = interpolation


class _FakeFCurve:
    def __init__(self, data_path, array_index=0):
        self.data_path = data_path
        self.array_index = array_index
        self.keyframe_points = []


class _FakeAction:
    def __init__(self, name, blockblend_id=None):
        self.name = name
        self.blockblend_id = blockblend_id
        self.fcurves = _FakeFCurves()
        self.use_cyclic = False
        self.users = 0


class _FakeAnimationData:
    def __init__(self):
        self._action = None
        self.action_slot = None

    @property
    def action(self):
        return self._action

    @action.setter
    def action(self, value):
        self._action = value


class _FakePoseBone:
    def __init__(self, name):
        self.name = name
        self.rotation_mode = 'QUATERNION'
        self.rotation_euler = (0.0, 0.0, 0.0)
        self.location = (0.0, 0.0, 0.0)
        self.scale = (1.0, 1.0, 1.0)


class _FakePose:
    def __init__(self, bones):
        self.bones = _FakePoseBones(bones)


class _FakePoseBones:
    def __init__(self, bones):
        self._b = {b.name: b for b in bones}

    def __getitem__(self, name):
        return self._b[name]


class _FakeArmature:
    def __init__(self, bones):
        self.pose = _FakePose(bones)
        self.animation_data = None

    def animation_data_create(self):
        if self.animation_data is None:
            self.animation_data = _FakeAnimationData()
        return self.animation_data

    def keyframe_insert(self, data_path, frame=1.0):
        import re
        m = re.match(r'pose\.bones\["([^"]+)"\]\.(\w+)', data_path)
        assert m, data_path
        pb = self.pose.bones[m.group(1)]
        comp = {"rotation_euler": pb.rotation_euler,
                "location": pb.location,
                "scale": pb.scale}[m.group(2)]
        ad = self.animation_data_create()
        if ad.action is None:
            ad.action = _FakeAction("ArmAction")
        fcs = ad.action.fcurves
        for idx in range(3):
            fc = next((f for f in fcs if f.data_path == data_path
                       and f.array_index == idx), None)
            if fc is None:
                fc = _FakeFCurve(data_path, idx)
                fcs.append(fc)
            fc.keyframe_points.append(_FakeKeyframePoint(frame, comp[idx]))


class _FakeScene:
    def __init__(self, fps=24, frame_start=1):
        self.frame_start = frame_start
        self.frame_end = 40
        self.blockblend_time_mode = 'frame'
        self.render = _FakeRender(fps)


class _FakeRender:
    def __init__(self, fps):
        self.fps = fps


def test_anim_write_bone_creates_fcurves():
    """写入：三通道 fcurve data_path/值/插值正确，rotation 切 XZY 模式。"""
    scene = _FakeScene(fps=24, frame_start=1)
    arm = _FakeArmature([_FakePoseBone("b1")])
    action = _FakeAction("walk", "A1")
    channels = {
        "rotation": [{"time": 0.0, "value": [10.0, 20.0, 30.0],
                      "interpolation": "linear"}],
        "position": [{"time": 1.0, "value": [16.0, 32.0, 8.0],
                      "interpolation": "step"}],
        "scale": [{"time": 0.5, "value": [2.0, 3.0, 4.0],
                   "interpolation": "catmullrom"}],
    }
    warnings = []
    wrote = _anim_write_bone(scene, arm, action, "b1", channels, 24.0,
                             warnings)
    assert wrote is True
    assert warnings == []
    assert arm.pose.bones["b1"].rotation_mode == 'XZY'

    def _fc(dp, idx):
        return next(f for f in action.fcurves
                    if f.data_path == dp and f.array_index == idx)

    rot = _fc('pose.bones["b1"].rotation_euler', 0)
    # Euler('XZY') 槽位 = (ax, az, ay)：槽1 = 绕Z = BB d2、槽2 = 绕Y = BB d1
    # （2026-09-06 修正；旧断言 y/z 反）
    assert rot.keyframe_points[0].co == (1.0, -math.radians(10.0))
    assert rot.keyframe_points[0].interpolation == 'LINEAR'
    assert _fc('pose.bones["b1"].rotation_euler', 1) \
        .keyframe_points[0].co == (1.0, math.radians(30.0))
    assert _fc('pose.bones["b1"].rotation_euler', 2) \
        .keyframe_points[0].co == (1.0, math.radians(20.0))
    loc = _fc('pose.bones["b1"].location', 0)
    assert loc.keyframe_points[0].co == (25.0, -1.0)  # frame_start 1 + 1.0*24
    assert loc.keyframe_points[0].interpolation == 'CONSTANT'
    scl = _fc('pose.bones["b1"].scale', 0)
    assert scl.keyframe_points[0].co == (13.0, 2.0)
    assert scl.keyframe_points[0].interpolation == 'BEZIER'


def test_anim_write_bone_missing_bone_warns():
    """bone 不存在：跳过并记 warning，不抛。"""
    scene = _FakeScene()
    arm = _FakeArmature([_FakePoseBone("b1")])
    action = _FakeAction("walk", "A1")
    warnings = []
    wrote = _anim_write_bone(scene, arm, action, "ghost",
                             {"rotation": [{"time": 0.0, "value": [0, 0, 0]}]},
                             24.0, warnings)
    assert wrote is False
    assert any("ghost" in w for w in warnings)


def test_anim_write_bone_reuse_clears_old_keyframes():
    """更新场景（复用 action）：重写该 bone 前清空旧 fcurve，keyframe 不堆积。"""
    scene = _FakeScene(fps=24, frame_start=1)
    arm = _FakeArmature([_FakePoseBone("b1")])
    action = _FakeAction("walk", "A1")
    warnings = []
    _anim_write_bone(scene, arm, action, "b1",
                     {"rotation": [{"time": 0.0, "value": [1.0, 0.0, 0.0],
                                    "interpolation": "linear"}]},
                     24.0, warnings)
    _anim_write_bone(scene, arm, action, "b1",
                     {"rotation": [{"time": 0.5, "value": [5.0, 0.0, 0.0],
                                    "interpolation": "linear"}]},
                     24.0, warnings)
    rot = next(f for f in action.fcurves
               if f.data_path == 'pose.bones["b1"].rotation_euler'
               and f.array_index == 0)
    assert len(rot.keyframe_points) == 1, "旧 keyframe 必须清空，不堆积"
    assert rot.keyframe_points[0].co == (13.0, -math.radians(5.0))


def test_anim_write_bone_empty_channels_noop():
    """三通道全空：不写 fcurve，返回 False。"""
    scene = _FakeScene()
    arm = _FakeArmature([_FakePoseBone("b1")])
    action = _FakeAction("walk", "A1")
    warnings = []
    wrote = _anim_write_bone(scene, arm, action, "b1", {}, 24.0, warnings)
    assert wrote is False
    assert len(action.fcurves) == 0


# ── _anim_cleanup：删除差集 + frame_end 扩展（集成，2026-08-24）────────


class _FakeActions:
    def __init__(self):
        self.items = []

    def __iter__(self):
        return iter(self.items)

    def __len__(self):
        return len(self.items)

    def remove(self, item):
        self.items.remove(item)


class _FakeData:
    def __init__(self):
        self.actions = _FakeActions()
        self.removed = []


from blender_addon.jsonimport import _anim_cleanup


def test_anim_cleanup_deletes_stale_only():
    """删除差集：blockblend_id 不在新 payload 的插件 action 删，用户自建不碰。"""
    scene = _FakeScene(fps=24, frame_start=1)
    data = _FakeData()
    a_keep = _FakeAction("walk", "A1")
    a_stale = _FakeAction("old", "OLD")
    a_user = _FakeAction("user_anim")  # 无 blockblend_id
    data.actions.items = [a_keep, a_stale, a_user]
    _anim_cleanup(scene, data, [{"id": "A1", "name": "walk", "length": 0.0}])
    remaining = {a.name for a in data.actions.items}
    assert remaining == {"walk", "user_anim"}, remaining
    assert "OLD" not in remaining


def test_anim_cleanup_extends_frame_end_not_shrinks():
    """frame_end 只扩不缩：最长动画长度决定扩展，已有更长的不压缩。"""
    scene = _FakeScene(fps=24, frame_start=1)
    scene.frame_end = 5
    _anim_cleanup(scene, _FakeData(),
                  [{"id": "A1", "length": 2.0}])  # 1 + ceil(2*24) = 49
    assert scene.frame_end == 49
    scene2 = _FakeScene(fps=24, frame_start=1)
    scene2.frame_end = 100
    _anim_cleanup(scene2, _FakeData(), [{"id": "A1", "length": 2.0}])
    assert scene2.frame_end == 100, "已有更长播放范围不压缩"


def test_anim_cleanup_no_animations_noop():
    """无动画：不删任何 action、不改 frame_end。"""
    scene = _FakeScene(fps=24, frame_start=1)
    scene.frame_end = 5
    data = _FakeData()
    a_user = _FakeAction("user_anim")
    data.actions.items = [a_user]
    _anim_cleanup(scene, data, [])
    assert data.actions.items == [a_user]
    assert scene.frame_end == 5
