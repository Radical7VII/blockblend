"""loader（模型文件 → Bedrock geometry dict）离线测试。

loader 做格式归一化（.bbmodel → minecraft:geometry 结构，.json 透传），
构建由 jsonimport.import_geometry（mcblend 原版，不翻 X）负责，见
test_jsonimport.py。
"""
import json

from blender_addon.loader import load_geometry_dict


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
    assert head["origin"] == [0, 16, 0]
    assert head["size"] == [8, 8, 8]
    assert head["pivot"] == [4, 20, 4], "pivot = element.origin"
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
