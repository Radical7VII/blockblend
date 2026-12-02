"""loader（模型文件 → Bedrock geometry dict）离线测试。

loader 做格式归一化（.bbmodel → minecraft:geometry 结构，.json 透传），
构建由 jsonimport.import_geometry（mcblend 原版，不翻 X）负责，见
test_jsonimport.py。
"""
import json
from typing import Any, Dict, Tuple

from blender_addon.loader import (_bbmodel_to_geometry, load_geometry_dict,
                                  payload_to_geometry)


def _payload():
    return {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "x",
        "bones": [
            {"id": "bb_root", "name": "bb_root", "parent": None,
             "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
            {"id": "b1", "name": "Arm", "parent": "bb_root",
             "pivot": [0, 8, 0], "rotation": [0, 15, 0]},
        ],
        "cubes": [
            {"id": "c1", "name": "Hand", "bone": "b1",
             "origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
             "rotation": [10, 20, 30], "inflate": 0.0, "mirror": True,
             "uv": {"north": {"uv": [0, 0, 8, 8], "rotation": 0}},
             "texture": "skin", "texture_size": [64, 32], "visibility": True},
        ],
        "animations": [],
    }


def test_payload_to_geometry_bones_and_cubes():
    """SyncPayload → geometry：bone 层级（id→name）、rotation 转 bedrock、cube 挂 bone。"""
    geo = payload_to_geometry(_payload())["minecraft:geometry"][0]
    by_name = {b["name"]: b for b in geo["bones"]}
    assert by_name["Arm"]["parent"] is None  # bb_root 不输出，顶层 bone parent=None
    # rotation 内部 (0,15,0) → bedrock (0,-15,0)（jsonimport 期望）
    assert by_name["Arm"]["rotation"] == [0, -15, 0]
    assert by_name["Arm"]["pivot"] == [0, 8, 0], "bone pivot X=0 不变"
    hand = by_name["Arm"]["cubes"][0]
    assert hand["name"] == "Hand"
    # origin/pivot 转 bedrock（X 翻号）
    assert hand["origin"] == [-12, 0, 4], "origin = -(from_x+size_x)"
    assert hand["size"] == [4, 4, 4]
    assert hand["pivot"] == [-10, 2, 6], "pivot 翻 X"
    assert hand["rotation"] == [-10, -20, 30], "cube rotation 转 bedrock（X/Y 反号）"
    assert hand["mirror"] is True, "cube mirror（BB mirror_uv）透传给 jsonimport"
    # UV 矩形 → {uv, uv_size}
    assert hand["uv"]["north"] == {"uv": [0, 0], "uv_size": [8, 8]}
    # 纹理名保留（round-trip 推送时不丢）
    assert hand["texture"] == "skin"
    # 纹理尺寸 → description
    assert geo["description"]["texture_width"] == 64
    assert geo["description"]["texture_height"] == 32


def test_payload_to_geometry_root_cubes():
    """顶层 cube（bone=bb_root）兜底挂合成根 bone（mcblend cube 总在某 bone 下）。"""
    p = _payload()
    p["cubes"][0]["bone"] = "bb_root"
    geo = payload_to_geometry(p)["minecraft:geometry"][0]
    roots = [b for b in geo["bones"] if b["name"] == "root"]
    assert roots, "顶层 cube 需要合成根 bone"
    assert roots[0]["cubes"][0]["name"] == "Hand"


def test_payload_to_geometry_negative_size_preserved():
    """负 size（镜像 cube）直接透传（jsonimport _mc_set_size 保留负号）。"""
    p = _payload()
    p["cubes"][0]["size"] = [-4, 4, 4]
    geo = payload_to_geometry(p)["minecraft:geometry"][0]
    hand = geo["bones"][0]["cubes"][0]
    assert hand["size"] == [-4, 4, 4], "负尺寸保留（镜像 cube）"


def test_payload_to_geometry_centered_grid_false_offsets():
    """角点原点工程（centered_grid=false，Java）→ origin/pivot X/Z −8 居中。

    F2.6（2026-08-23）：与 Blockbench 预览（scene.position 居中）一致，且与
    Bedrock 工程（−8..8）统一坐标语义；几何标记 _blockblend_centered_grid
    让 serialize_mc 反推对称 +8（见 test_serialize_mc_centered_grid_roundtrip）。
    """
    p = _payload()
    p["centered_grid"] = False
    geo = payload_to_geometry(p)["minecraft:geometry"][0]
    # 原始 payload：cube origin [8,0,4] size [4,4,4] pivot [10,2,6]；
    # bone Arm pivot [0,8,0]。−8 后：origin [0,0,−4]、pivot [2,2,−2]、
    # bone pivot [−8,8,−8]；再走 _flip_*（X 翻号）
    by_name = {b["name"]: b for b in geo["bones"]}
    assert by_name["Arm"]["pivot"] == [8, 8, -8], \
        f"bone pivot X/Z −8 后翻 X: {by_name['Arm']['pivot']}"
    hand = by_name["Arm"]["cubes"][0]
    assert hand["origin"] == [-4, 0, -4], f"origin X/Z −8 后 flip: {hand['origin']}"
    assert hand["pivot"] == [-2, 2, -2], f"pivot X/Z −8 后 flip: {hand['pivot']}"
    assert hand["size"] == [4, 4, 4], "size 不受平移影响"
    assert geo["_blockblend_centered_grid"] is False, "标记源工程坐标系"


def test_payload_to_geometry_centered_grid_default_no_offset():
    """centered_grid 缺失（旧端）/ true（Bedrock）→ 不偏移（现状）。"""
    for p in (_payload(), dict(_payload(), centered_grid=True)):
        geo = payload_to_geometry(p)["minecraft:geometry"][0]
        by_name = {b["name"]: b for b in geo["bones"]}
        assert by_name["Arm"]["pivot"] == [0, 8, 0]
        hand = by_name["Arm"]["cubes"][0]
        assert hand["origin"] == [-12, 0, 4], "无偏移：origin = -(from_x+size_x)"
        assert hand["pivot"] == [-10, 2, 6]
        assert geo["_blockblend_centered_grid"] is True


def _bbmodel():
    """小型 bbmodel：Root → Arm(旋转) → 两个 cube（一个带显式 UV、一个禁用面）。"""
    return {
        "name": "test-model",
        "elements": [
            {"uuid": "c1", "name": "Head", "type": "cube",
             "from": [0, 16, 0], "to": [8, 24, 8], "origin": [4, 20, 4],
             "rotation": [0, 0, 0],
             "faces": {
                 "north": {"uv": [0, 0, 8, 8], "enabled": True},
                 "east": {"uv": [8, 0, 16, 8], "enabled": True},
                 "south": {"uv": [16, 0, 24, 8], "enabled": True},
                 "west": {"uv": [24, 0, 32, 8], "enabled": True},
                 "up": {"uv": [32, 0, 40, 8], "enabled": True},
                 "down": {"uv": [40, 0, 48, 8], "enabled": False},
             }},
            {"uuid": "c2", "name": "Body", "type": "cube",
             "from": [-4, 8, -4], "to": [4, 16, 4], "origin": [0, 12, 0],
             "rotation": [0, 0, 0]},
        ],
        "textures": [
            {"uuid": "tex1", "name": "skin", "width": 64, "height": 32},
        ],
        "outliner": [
            {"name": "Root", "origin": [0, 0, 0], "children": [
                {"name": "Arm", "uuid": "g1", "origin": [0, 16, 0],
                 "rotation": [0, 15, 0], "children": [
                     "c1",
                     {"name": "Body", "uuid": "g2", "origin": [0, 8, 0],
                      "children": ["c2"]},
                 ]},
            ]},
        ],
    }


def test_bbmodel_group_hierarchy_and_absolute_pivot():
    from blender_addon.loader import _bbmodel_to_geometry
    geo = _bbmodel_to_geometry(_bbmodel())
    assert geo["description"]["identifier"] == "geometry.test-model"
    assert geo["description"]["texture_width"] == 64
    assert geo["description"]["texture_height"] == 32
    by_name = {b["name"]: b for b in geo["bones"]}
    assert by_name["Root"]["parent"] is None
    assert by_name["Arm"]["parent"] == "Root"
    assert by_name["Body"]["parent"] == "Arm"
    assert by_name["Arm"]["pivot"] == [0, 16, 0], "pivot = group.origin（绝对）"
    # rotation 转 bedrock 约定（X/Y 反号，Z 不变）：内部 (0,15,0) → (0,-15,0)
    assert by_name["Arm"]["rotation"] == [0, -15, 0]


def test_bbmodel_java_format_offsets():
    """bbmodel meta.model_format=java_block（角点原点）→ origin/pivot X/Z −8。

    F2.6（2026-08-23）：离线导入与网络拉取（payload.centered_grid=false）
    同一坐标约定——对同一模型两条路径输出一致。
    """
    data = _bbmodel()
    data["meta"] = {"format_version": "5.0", "model_format": "java_block"}
    geo = _bbmodel_to_geometry(data)
    assert geo["_blockblend_centered_grid"] is False
    by_name = {b["name"]: b for b in geo["bones"]}
    # Arm group origin [0,16,0] → X/Z −8 → [−8,16,−8] → flip X → [8,16,−8]
    assert by_name["Arm"]["pivot"] == [8, 16, -8], by_name["Arm"]["pivot"]
    # Head cube from [0,16,0] size [8,8,8] pivot [4,20,4] → −8 → flip
    head = by_name["Arm"]["cubes"][0]
    assert head["origin"] == [0, 16, -8], head["origin"]
    assert head["pivot"] == [4, 20, -4], head["pivot"]


def test_bbmodel_bedrock_format_no_offset():
    """bbmodel meta.model_format=bedrock（居中）→ 不偏移（现状）。"""
    data = _bbmodel()
    data["meta"] = {"format_version": "5.0", "model_format": "bedrock"}
    geo = _bbmodel_to_geometry(data)
    assert geo["_blockblend_centered_grid"] is True
    by_name = {b["name"]: b for b in geo["bones"]}
    assert by_name["Arm"]["pivot"] == [0, 16, 0], "bedrock 不偏移"
    head = by_name["Arm"]["cubes"][0]
    assert head["origin"] == [-8, 16, 0], head["origin"]
    assert head["pivot"] == [-4, 20, 4], head["pivot"]


def test_bbmodel_cube_conversion_and_uv():
    from blender_addon.loader import _bbmodel_to_geometry
    geo = _bbmodel_to_geometry(_bbmodel())
    all_cubes = [c for b in geo["bones"] for c in b["cubes"]]
    assert len(all_cubes) == 2
    head, body = all_cubes
    # origin/pivot 转 bedrock 约定（X 翻号，compileCube 模拟）
    assert head["origin"] == [-8, 16, 0], "origin = -(from_x+size_x)"
    assert head["size"] == [8, 8, 8]
    assert head["pivot"] == [-4, 20, 4], "pivot = element.origin 翻 X"
    assert head["uv"]["north"] == {"uv": [0, 0], "uv_size": [8, 8]}
    assert "down" not in head["uv"], "enabled=false 的面不进 uv"
    # 无 faces 的 cube：uv 为 None → jsonimport 用默认 box UV
    assert body["uv"] is None
    assert body["origin"] == [-4, 8, -4]
    assert body["size"] == [8, 8, 8]


def test_load_geometry_dict_json_passthrough(tmp_path):
    geo = tmp_path / "m.geo.json"
    raw = {"format_version": "1.16.0",
           "minecraft:geometry": [{
               "description": {"identifier": "geometry.x"},
               "bones": [{"name": "b", "pivot": [0, 0, 0], "cubes": [
                   {"origin": [0, 0, 0], "size": [1, 1, 1]}]}],
           }]}
    geo.write_text(json.dumps(raw), encoding="utf-8")
    data, err = load_geometry_dict(str(geo))
    assert data is not None and err == ""
    assert data["minecraft:geometry"][0]["description"]["identifier"] == "geometry.x"
    assert len(data["minecraft:geometry"][0]["bones"]) == 1


def test_load_geometry_dict_bbmodel_file(tmp_path):
    bb = tmp_path / "m.bbmodel"
    bb.write_text(json.dumps(_bbmodel()), encoding="utf-8")
    data, err = load_geometry_dict(str(bb))
    assert data is not None and err == ""
    assert data["description"]["identifier"] == "geometry.test-model"
    assert len(data["bones"]) == 3  # Root + Arm + Body


def test_load_geometry_dict_errors(tmp_path):
    missing = str(tmp_path / "nope.bbmodel")
    data, err = load_geometry_dict(missing)
    assert data is None and "不存在" in err

    bad = tmp_path / "bad.bbmodel"
    bad.write_text("{not json", encoding="utf-8")
    data, err = load_geometry_dict(str(bad))
    assert data is None and "JSON" in err

    empty = tmp_path / "empty.bbmodel"
    empty.write_text(json.dumps({"outliner": [], "elements": []}),
                     encoding="utf-8")
    data, err = load_geometry_dict(str(empty))
    assert data is not None and err == ""
    assert data["bones"] == [], "空模型 → 合法（允许空 bones）"


def _world_box(cube: Dict[str, Any]) -> Tuple[Tuple[float, float, float],
                                              Tuple[float, float, float]]:
    """jsonimport 数学：cube 无父/无旋转时的世界盒（BL 分量）。

    复刻 jsonimport._mc_set_size_positions + _mc_translate_delta + _mc_vec
    （mcblend 原版，不翻 X）。用于「拉取 vs bbmodel」在 inflate 烘焙差异下
    验证最终几何一致。
    """
    from blender_addon.jsonimport import (_mc_set_size_positions,
                                          _mc_translate_delta, _mc_vec)
    origin = [float(x) for x in cube["origin"]]
    size = [float(x) for x in cube["size"]]
    pivot = [float(x) for x in cube["pivot"]]
    inflate = float(cube.get("inflate") or 0.0)
    loc = _mc_vec(pivot)
    delta = _mc_translate_delta(origin, size, pivot)
    verts = [tuple(loc[j] + p[j] + delta[j] for j in range(3))
             for p in _mc_set_size_positions(size, inflate)]
    mn = tuple(min(v[i] for v in verts) for i in range(3))
    mx = tuple(max(v[i] for v in verts) for i in range(3))
    return (tuple(round(x, 9) for x in mn),
            tuple(round(x, 9) for x in mx))


def test_pull_matches_bbmodel_geometry():
    """「同步到 Blender」与「导入 JSON（bbmodel）」对同一模型产出等价 geometry。

    拉取路径（payload_to_geometry）必须与 .bbmodel 路径（_bbmodel_to_geometry）
    逐字段一致：bone 层级/pivot/rotation、cube pivot/rotation/mirror/uv；inflate
    在 payload 里被烘焙进 origin/size（BB 端 adjustFromAndToForInflateAndStretch），
    bbmodel 路径单独带 inflate——最终世界盒用 jsonimport 数学验证全等。
    回归：payload 路径曾把 mirror 硬编码 False、无纹理 cube 丢显式 UV → 与
    JSON 导入的镜像 cube/无纹理 cube 效果不一致。
    """
    from blender_addon.loader import _bbmodel_to_geometry

    bb = {
        "name": "m",
        "elements": [
            {"uuid": "c1", "name": "Mir", "type": "cube",
             "from": [0, 16, 0], "to": [8, 24, 8], "origin": [4, 20, 4],
             "rotation": [0, 0, 0], "mirror_uv": True,
             "faces": {"north": {"uv": [0, 0, 8, 8], "enabled": True},
                       "east": {"uv": [8, 0, 16, 8], "enabled": True}}},
            {"uuid": "c2", "name": "Infl", "type": "cube",
             "from": [-4, 8, -4], "to": [4, 16, 4], "origin": [0, 12, 0],
             "rotation": [0, 0, 0], "inflate": 0.5},
            {"uuid": "c3", "name": "NoTex", "type": "cube",
             "from": [0, 0, 0], "to": [8, 8, 8], "origin": [4, 4, 4],
             "rotation": [0, 0, 0],
             "faces": {"south": {"uv": [8, 0, 16, 8], "enabled": True}}},
        ],
        "textures": [{"uuid": "tex1", "name": "skin", "width": 64, "height": 32}],
        "outliner": [
            {"name": "Root", "origin": [0, 0, 0], "children": [
                {"name": "Arm", "uuid": "g1", "origin": [0, 16, 0],
                 "rotation": [0, 15, 0], "children": [
                     "c1", "c2", "c3"]},
            ]},
        ],
    }
    geo_bb = _bbmodel_to_geometry(bb)

    # 等价 SyncPayload：模拟 snapshot.ts serializeAll——cube origin/size 为
    # 烘焙显示盒（from−inflate .. to+inflate），inflate 恒 0，mirror 来自
    # mirror_uv，uv 六面显式（无纹理也发）。无 faces 数据的面（默认启用）
    # 发 [0,0,0,0] → loader 零尺寸跳过 → jsonimport 默认 box UV。
    payload = {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "x",
        "bones": [
            {"id": "bb_root", "name": "bb_root", "parent": None,
             "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
            {"id": "b_root", "name": "Root", "parent": "bb_root",
             "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
            {"id": "b1", "name": "Arm", "parent": "b_root",
             "pivot": [0, 16, 0], "rotation": [0, 15, 0]},
        ],
        "cubes": [
            {"id": "c1", "name": "Mir", "bone": "b1",
             "origin": [0, 16, 0], "size": [8, 8, 8], "pivot": [4, 20, 4],
             "rotation": [0, 0, 0], "inflate": 0.0, "mirror": True,
             "uv": {"north": {"uv": [0, 0, 8, 8], "rotation": 0},
                    "east": {"uv": [8, 0, 16, 8], "rotation": 0}},
             "texture": "skin", "texture_size": [64, 32], "visibility": True},
            {"id": "c2", "name": "Infl", "bone": "b1",
             "origin": [-4.5, 7.5, -4.5], "size": [9.0, 9.0, 9.0],
             "pivot": [0, 12, 0], "rotation": [0, 0, 0], "inflate": 0.0,
             "mirror": False, "uv": None, "texture": None,
             "texture_size": None, "visibility": True},
            {"id": "c3", "name": "NoTex", "bone": "b1",
             "origin": [0, 0, 0], "size": [8, 8, 8], "pivot": [4, 4, 4],
             "rotation": [0, 0, 0], "inflate": 0.0, "mirror": False,
             "uv": {"south": {"uv": [8, 0, 16, 8], "rotation": 0}},
             "texture": None, "texture_size": None, "visibility": True},
        ],
        "animations": [],
    }
    geo_pull = payload_to_geometry(payload)
    # payload_to_geometry 返回 {minecraft:geometry:[...]}，_bbmodel_to_geometry
    # 返回无包装结构 → 统一解包
    if "minecraft:geometry" in geo_pull:
        geo_pull = geo_pull["minecraft:geometry"][0]

    def by_name(geo):
        return {b["name"]: b for b in geo["bones"]}

    bb_bones, pull_bones = by_name(geo_bb), by_name(geo_pull)
    assert set(pull_bones) == set(bb_bones), "bone 集合一致"
    for name in bb_bones:
        a, b = bb_bones[name], pull_bones[name]
        assert a["parent"] == b["parent"], f"bone {name} parent"
        assert a["pivot"] == b["pivot"], f"bone {name} pivot"
        assert a["rotation"] == b["rotation"], f"bone {name} rotation"

    def cubes_of(geo):
        return {c["name"]: c for b in geo["bones"] for c in b["cubes"]}

    bb_cubes, pull_cubes = cubes_of(geo_bb), cubes_of(geo_pull)
    assert set(pull_cubes) == set(bb_cubes), "cube 集合一致"
    for name in ("Mir", "NoTex"):
        a, b = bb_cubes[name], pull_cubes[name]
        assert a["origin"] == b["origin"], f"{name} origin"
        assert a["size"] == b["size"], f"{name} size"
        assert a["pivot"] == b["pivot"], f"{name} pivot"
        assert a["rotation"] == b["rotation"], f"{name} rotation"
        assert a["mirror"] == b["mirror"], f"{name} mirror（BB mirror_uv 必须透传）"
        assert a["uv"] == b["uv"], f"{name} uv（无纹理也保留显式 UV）"
    # inflate 烘焙差异：origin/size 数值不同，最终世界盒必须全等
    assert bb_cubes["Infl"]["origin"] != pull_cubes["Infl"]["origin"]
    assert _world_box(bb_cubes["Infl"]) == _world_box(pull_cubes["Infl"]), \
        "inflate cube 世界盒全等（bbmodel 单独带 inflate vs payload 烘焙进 origin/size）"
    # 非 inflate cube 世界盒也全等（同构 sanity）
    assert _world_box(bb_cubes["Mir"]) == _world_box(pull_cubes["Mir"])


def test_payload_to_geometry_keeps_bone_and_cube_visibility_independent():
    from blender_addon.jsonimport import _plan_import
    from blender_addon.loader import payload_to_geometry

    payload = {
        "bones": [
            {"id": "head", "name": "Head", "visibility": False},
            {"id": "hat", "name": "Hat", "parent": "head"},
        ],
        "cubes": [
            {"id": "hat_box", "bone": "hat", "visibility": True},
            {"id": "head_box", "bone": "head", "visibility": False},
        ],
    }
    plan = _plan_import(payload_to_geometry(payload))
    assert {b["name"]: b["visibility"] for b in plan["bones"]} == {
        "Head": False, "Hat": True}
    assert {c["id"]: c["_blockblend_visibility"] for _, c in plan["cubes"]} == {
        "hat_box": True, "head_box": False}
