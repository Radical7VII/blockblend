"""Meshy Bedrock poly_mesh and Blender per-corner UV regression tests."""
from types import SimpleNamespace

from blender_addon.polymesh import (bedrock_to_element, blender_to_element,
                                   elements_to_bedrock)
from blender_addon.jsonimport import _plan_import
from blender_addon.loader import (_bbmodel_to_geometry, payload_to_geometry,
                                 payload_to_bedrock_geometry)
from blender_addon.serializer import to_incremental


def test_meshy_triangle_padding_and_normalized_uvs():
    poly = {
        "normalized_uvs": True,
        "positions": [[-2, 0, 0], [-4, 0, 0], [-2, 2, 0]],
        "uvs": [[0, 1], [0.5, 1], [0, 0.5]],
        "polys": [[[0, 0, 0], [1, 0, 1], [2, 0, 2], [0, 0, 0]]],
    }
    result = bedrock_to_element(poly, 64, 32)
    assert result["vertices"]["v0"] == [2, 0, 0]
    assert result["faces"]["f0"]["vertices"] == ["v0", "v1", "v2"]
    assert result["faces"]["f0"]["uv"] == {
        "v0": [0, 0], "v1": [32, 0], "v2": [0, 16]}


def test_meshy_unnormalized_uvs_and_two_faces_at_seam():
    poly = {
        "normalized_uvs": False, "positions": [[0, 0, 0], [1, 0, 0],
                                                    [1, 1, 0], [0, 1, 0]],
        "uvs": [[3, 4], [7, 4], [7, 8], [3, 8], [12, 4]],
        "polys": [[[0, 0, 0], [1, 0, 1], [2, 0, 2], [0, 0, 0]],
                  [[0, 0, 4], [2, 0, 2], [3, 0, 3], [0, 0, 4]]],
    }
    result = bedrock_to_element(poly, 64, 32)
    assert result["faces"]["f0"]["uv"]["v0"] == [3, 28]
    assert result["faces"]["f1"]["uv"]["v0"] == [12, 28]


def test_plan_imports_bedrock_polymesh_without_cube_fallback():
    geo = {"description": {"texture_width": 64, "texture_height": 32},
           "bones": [{"name": "arm", "pivot": [0, 0, 0],
                      "poly_mesh": {"positions": [[-1, 0, 0]],
                                    "uvs": [], "polys": []}}]}
    plan = _plan_import(geo)
    assert len(plan["cubes"]) == 1
    assert plan["cubes"][0][1]["_blockblend_mesh"]["vertices"] == {
        "v0": [1, 0, 0]}


def test_blender_loop_uv_is_authoritative_and_keeps_seam():
    vertices = [SimpleNamespace(co=(0, 0, 0)),
                SimpleNamespace(co=(1, 0, 0)),
                SimpleNamespace(co=(1, 1, 0)),
                SimpleNamespace(co=(0, 1, 0))]
    polys = [SimpleNamespace(vertices=(0, 1, 2), loop_indices=(0, 1, 2)),
             SimpleNamespace(vertices=(0, 2, 3), loop_indices=(3, 4, 5))]
    uv = [(0.1, 0.5), (0.2, 0.5), (0.3, 0.5),
          (0.8, 0.75), (0.3, 0.5), (0.4, 0.5)]
    layer = SimpleNamespace(data=[SimpleNamespace(uv=v) for v in uv])
    obj = SimpleNamespace(name="edited", scale=(1, 1, 1),
                          data=SimpleNamespace(vertices=vertices, polygons=polys,
                                               uv_layers=SimpleNamespace(active=layer)))
    stored = {"id": "mesh1", "vertex_keys": ["a", "b", "c", "d"],
              "face_keys": ["front", "back"], "texture_size": [64, 32]}
    result = blender_to_element(obj, stored, [0, 0, 0], [0, 0, 0], "bone1")
    assert result["faces"]["front"]["uv"]["a"] == [6.4, 16]
    assert result["faces"]["back"]["uv"]["a"] == [51.2, 8]
    assert result["vertices"]["b"] == [-16, 0, 0]


def test_bbmodel_mesh_preserves_uv_and_key_identity():
    model = {"name": "mesh-model", "elements": [{
        "uuid": "mesh-uuid", "type": "mesh", "name": "Poly",
        "origin": [1, 2, 3], "vertices": {"v0": [1, 0, 0],
                                          "v1": [0, 1, 0], "v2": [0, 0, 1]},
        "faces": {"face": {"vertices": ["v0", "v1", "v2"],
                            "uv": {"v0": [4, 8], "v1": [8, 8],
                                   "v2": [4, 12]}}}}],
        "outliner": [{"name": "Root", "children": ["mesh-uuid"]}]}
    plan = _plan_import(_bbmodel_to_geometry(model))
    item = plan["cubes"][0][1]
    assert item["id"] == "mesh-uuid"
    assert item["_blockblend_mesh"]["faces"]["face"]["uv"]["v0"] == [4, 8]


def test_network_mesh_keeps_project_texture_size():
    payload = {"bones": [{"id": "bb_root", "name": "root", "parent": None,
                          "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
               "cubes": [], "meshes": [{"id": "m", "bone": "bb_root",
                                         "pivot": [0, 0, 0], "texture_size": [128, 64],
                                         "vertices": {}, "faces": {}}]}
    geo = payload_to_geometry(payload)["minecraft:geometry"][0]
    assert geo["description"]["texture_width"] == 128
    assert geo["description"]["texture_height"] == 64


def test_bedrock_export_normalizes_per_corner_uv_and_pads_triangle():
    element = {"pivot": [3, 9, 5], "rotation": [0, 0, 0],
               "vertices": {"a": [0, 0, 0], "b": [2, 0, 0],
                            "c": [0, 2, 0]},
               "faces": {"f0": {"vertices": ["a", "b", "c"],
                                "uv": {"a": [0, 0], "b": [32, 0],
                                       "c": [0, 16]}}}}
    poly = elements_to_bedrock([element], 64, 32)
    assert poly["positions"] == [[-3, 9, 5], [-5, 9, 5], [-3, 11, 5]]
    assert poly["uvs"] == [[0, 1], [0.5, 1], [0, 0.5]]
    assert poly["polys"][0][3] == poly["polys"][0][0]
    restored = bedrock_to_element(poly, 64, 32)
    assert restored["faces"]["f0"]["uv"]["v2"] == [0, 16]


def test_geometry_export_places_poly_mesh_on_bone():
    payload = {"bones": [{"id": "bb_root", "name": "bb_root", "parent": None,
                          "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
                         {"id": "b", "name": "Head", "parent": "bb_root",
                          "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
               "cubes": [], "meshes": [{"id": "m", "bone": "b",
                                         "pivot": [0, 0, 0],
                                         "texture_size": [64, 32],
                                         "vertices": {"v0": [0, 0, 0]},
                                         "faces": {}}]}
    geo = payload_to_bedrock_geometry(payload)
    assert geo["format_version"] == "1.12.0"
    bone = geo["minecraft:geometry"][0]["bones"][0]
    assert bone["name"] == "Head"
    assert bone["poly_mesh"]["positions"] == [[0, 0, 0]]
    assert bone["cubes"] == []


def test_poly_mesh_uv_change_and_delete_are_incremental():
    payload = {"version": 4, "bones": [{"id": "bb_root", "parent": None,
                                         "pivot": [0, 0, 0]}],
               "cubes": [], "animations": [],
               "meshes": [{"id": "m", "bone": "bb_root", "pivot": [0, 0, 0],
                           "vertices": {"a": [0, 0, 0]},
                           "faces": {"f": {"vertices": ["a"],
                                           "uv": {"a": [0, 0]}}}}]}
    _, baseline = to_incremental(payload)
    changed = {**payload, "meshes": [{**payload["meshes"][0],
                                     "faces": {"f": {"vertices": ["a"],
                                                     "uv": {"a": [8, 0]}}}}]}
    inc, _ = to_incremental(changed, baseline)
    assert [m["id"] for m in inc["meshes"]] == ["m"]
    deleted, _ = to_incremental({**payload, "meshes": []}, baseline)
    assert deleted["deleted"] == ["m"]
    assert deleted["version"] == 4


def test_blender_to_element_negative_scale_preserves_outward_winding_and_cleans_metadata():
    vertices = [SimpleNamespace(co=(0, 0, 0)),
                SimpleNamespace(co=(-0.25, 0, 0)),
                SimpleNamespace(co=(0, 0, 0.25))]
    polys = [SimpleNamespace(vertices=(0, 1, 2), loop_indices=(0, 1, 2), material_index=0)]
    uv = [(0.0, 1.0), (0.5, 1.0), (0.0, 0.5)]
    layer = SimpleNamespace(data=[SimpleNamespace(uv=v) for v in uv])
    obj = SimpleNamespace(
        name="mirrored", scale=(-1, 1, 1),
        data=SimpleNamespace(vertices=vertices, polygons=polys,
                             materials=[], uv_layers=SimpleNamespace(active=layer)))
    stored = {
        "id": "m_neg", "vertex_keys": ["a", "b", "c"],
        "face_keys": ["f0"], "face_textures": [""],
        "seams": {"a_b": "join", "a_ghost": "divide"},
        "texture_size": [16, 16],
    }
    el = blender_to_element(obj, stored, [0, 0, 0], [0, 0, 0], "b1")
    # Negative scale reversed winding to keep outward +Z normal in BB
    assert el["faces"]["f0"]["vertices"] == ["c", "b", "a"]
    # Empty string face texture normalized to None (never invalid "")
    assert el["faces"]["f0"]["texture"] is None
    # Dangling seam referencing deleted vertex pruned
    assert el["seams"] == {"a_b": "join"}
