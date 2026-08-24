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
