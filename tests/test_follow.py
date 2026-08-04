"""follow（BB 模型权威跟随）离线测试：模型域指纹纯函数。

运行时部分（timer/子线程）依赖 bpy，只做真实 Blender 冒烟；指纹是纯逻辑，
离线可测：BB 快照未变 → 指纹不变 → 跳过 apply（几何不动，不触发 depsgraph 噪音）。
"""
from blender_addon.follow import model_fingerprint


def test_fingerprint_stable_for_same_payload():
    p = {"bones": [{"id": "b1", "name": "B", "pivot": [0, 0, 0]}],
         "cubes": [{"id": "c1", "size": [1, 2, 3]}]}
    assert model_fingerprint(p) == model_fingerprint(p)


def test_fingerprint_changes_with_model_change():
    p1 = {"bones": [{"id": "b1", "pivot": [0, 0, 0]}], "cubes": []}
    p2 = {"bones": [{"id": "b1", "pivot": [1, 0, 0]}], "cubes": []}
    assert model_fingerprint(p1) != model_fingerprint(p2)


def test_fingerprint_ignores_animations():
    """指纹只看模型域：动画变化（Blender 端推送）不应触发模型跟随 apply。"""
    p1 = {"bones": [{"id": "b1"}], "cubes": [], "animations": [{"id": "A"}]}
    p2 = {"bones": [{"id": "b1"}], "cubes": [], "animations": [{"id": "B"}]}
    assert model_fingerprint(p1) == model_fingerprint(p2)


def test_fingerprint_key_order_insensitive():
    p1 = {"bones": [{"id": "b1", "name": "X"}], "cubes": []}
    p2 = {"bones": [{"name": "X", "id": "b1"}], "cubes": []}
    assert model_fingerprint(p1) == model_fingerprint(p2)
