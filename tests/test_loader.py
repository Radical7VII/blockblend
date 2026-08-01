"""loader（模型文件导入）离线测试：.bbmodel / Bedrock geometry json → payload。"""
import json
import os

from blender_addon.loader import (parse_bbmodel, parse_geometry_json,
                                  load_model_payload)


def _bbmodel():
    """小型 bbmodel：Root → Arm(旋转) → 两个 cube（一个带纹理/UV、一个禁用面）。"""
    return {
        "name": "test-model",
        "elements": [
            {"uuid": "c1", "name": "Head", "type": "cube",
             "from": [0, 16, 0], "to": [8, 24, 8], "origin": [4, 20, 4],
             "rotation": [0, 0, 0], "texture": "tex1",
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
    p = parse_bbmodel(_bbmodel())
    assert p["source"] == "blockbench"
    assert p["scale"] == 1.0
    assert p["animations"] == []
    by_id = {b["id"]: b for b in p["bones"]}
    assert by_id["Root"]["parent"] is None, "顶层 group 挂 bb_root → parent None"
    assert by_id["g1"]["parent"] == "Root"
    assert by_id["g2"]["parent"] == "g1"
    assert by_id["g1"]["pivot"] == [0, 16, 0], "pivot = group.origin（绝对）"
    assert by_id["g1"]["rotation"] == [0, 15, 0]


def test_bbmodel_cube_geometry_and_uv():
    p = parse_bbmodel(_bbmodel())
    by_id = {c["id"]: c for c in p["cubes"]}
    c1 = by_id["c1"]
    assert c1["bone"] == "g1"
    assert c1["origin"] == [0, 16, 0]
    assert c1["size"] == [8, 8, 8]
    assert c1["pivot"] == [4, 20, 4]
    assert c1["texture"] == "skin"
    assert c1["texture_size"] == [64, 32]
    assert c1["uv"]["north"]["uv"] == [0, 0, 8, 8]
    assert "down" not in c1["uv"], "enabled=false 的面不进 uv"
    assert c1["uv"]["east"]["rotation"] == 0
    # 无纹理 cube：uv/texture 为 null
    c2 = by_id["c2"]
    assert c2["bone"] == "g2"
    assert c2["uv"] is None and c2["texture"] is None


def test_geometry_json_bones_cubes_and_uv():
    data = {
        "format_version": "1.16.0",
        "minecraft:geometry": [{
            "description": {"identifier": "geometry.test",
                            "texture_width": 64, "texture_height": 32},
            "bones": [{
                "name": "arm", "parent": "body",
                "pivot": [0, 16, 0], "rotation": [0, 15, 0],
                "cubes": [{
                    "origin": [-4, 0, -4], "size": [8, 8, 8],
                    "pivot": [0, 4, 0],
                    "uv": {"north": {"uv": [0, 0], "uv_size": [8, 8]}},
                }, {
                    # inflate 烘焙 + 默认 pivot（origin + size/2）
                    "origin": [0, 0, 0], "size": [4, 4, 4], "inflate": 1,
                }],
            }, {
                "name": "body", "pivot": [0, 8, 0], "cubes": [],
            }],
        }],
    }
    p = parse_geometry_json(data)
    assert p["scene_id"] == "geometry.test"
    by_id = {b["id"]: b for b in p["bones"]}
    assert by_id["arm"]["parent"] == "body"
    assert by_id["body"]["parent"] is None
    cubes = {c["name"]: c for c in p["cubes"]}
    c1 = cubes["cube1"]
    assert c1["bone"] == "arm"
    assert c1["pivot"] == [0, 4, 0]
    # uv {uv:[x,y], uv_size:[w,h]} → 4 元组
    assert c1["uv"]["north"]["uv"] == [0, 0, 8, 8]
    assert c1["texture_size"] == [64, 32]
    # inflate 烘焙：origin -= 1、size += 2
    c2 = cubes["cube2"]
    assert c2["origin"] == [-1, -1, -1]
    assert c2["size"] == [6, 6, 6]
    # 默认 pivot = origin + size/2 = (-1+3, -1+3, -1+3)
    assert c2["pivot"] == [2, 2, 2]


def test_load_model_payload_file_dispatch(tmp_path):
    bb = tmp_path / "m.bbmodel"
    bb.write_text(json.dumps(_bbmodel()), encoding="utf-8")
    payload, err = load_model_payload(str(bb))
    assert payload is not None and err == ""
    assert payload["scene_id"] == "test-model"
    assert len(payload["bones"]) == 4  # bb_root + Root + Arm + Body

    geo = tmp_path / "m.json"
    geo.write_text(json.dumps({"minecraft:geometry": [{
        "description": {"identifier": "geo.x"},
        "bones": [{"name": "b", "pivot": [0, 0, 0], "cubes": [
            {"origin": [0, 0, 0], "size": [1, 1, 1]}]}],
    }]}), encoding="utf-8")
    payload2, err2 = load_model_payload(str(geo))
    assert payload2 is not None and err2 == ""
    assert payload2["scene_id"] == "geo.x"
    assert len(payload2["cubes"]) == 1


def test_load_model_payload_errors(tmp_path):
    missing = str(tmp_path / "nope.bbmodel")
    payload, err = load_model_payload(missing)
    assert payload is None and "不存在" in err

    bad = tmp_path / "bad.bbmodel"
    bad.write_text("{not json", encoding="utf-8")
    payload, err = load_model_payload(str(bad))
    assert payload is None and "JSON" in err

    empty = tmp_path / "empty.bbmodel"
    empty.write_text(json.dumps({"outliner": [], "elements": []}), encoding="utf-8")
    payload, err = load_model_payload(str(empty))
    assert payload is None and "没有可导入" in err
