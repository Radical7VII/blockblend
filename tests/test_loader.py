"""loader（模型文件 → Bedrock geometry dict）离线测试。

loader 做格式归一化（.bbmodel → minecraft:geometry 结构，.json 透传），
构建由 jsonimport.import_geometry（mcblend 原版，不翻 X）负责，见
test_jsonimport.py。
"""
import json

from blender_addon.loader import load_geometry_dict, payload_to_geometry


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
             "rotation": [10, 20, 30], "inflate": 0.0,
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
