"""真实 Blender headless：BL→BB 动画整库序列化回归(2026-09-06)。

用户实测：在动画面板点「新建」→ 切到空新动画 → BL→BB 把 BB 里已导入的
动画全删（因为旧逻辑只序列化 current active，切走即视为删除）；新建再多
空动画 BB 也不出现（空无关键帧不进 payload）。

修法：serialize_mc 输出整条动作库——候选 = 当前(managed 空也带出) + 其它
含已同步 bone 关键帧的 managed action，逐条临时挂载采样。本回归断言：
切到新建空动画后 payload 同时含两条旧内容动画 + 新空动画。
运行：Blender --background --factory-startup --python tests/headless_anim_multi_rt.py
"""
import sys
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "blender_addon"))
sys.path.insert(0, REPO)
import bpy  # noqa: E402

for m in list(sys.modules):
    if m == "blender_addon" or m.startswith("blender_addon."):
        del sys.modules[m]
bpy.ops.wm.read_factory_settings(use_empty=True)

from blender_addon.loader import payload_to_geometry  # noqa: E402
from blender_addon.jsonimport import GeometryImport  # noqa: E402
from blender_addon import animlib  # noqa: E402
from blender_addon.serialize_mc import serialize_mc_scene  # noqa: E402

scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = 48


def anim(aid, name, rz):
    return {"id": aid, "name": name, "loop": "hold", "length": 1.0,
            "bones": {"b1": {"rotation": [
                {"time": 0.0, "value": [0, rz, 0], "interpolation": "linear"}],
                "position": [], "scale": []}}}


payload = {"protocol": "blockblend", "version": 3, "source": "blockbench",
           "scene_id": "m",
           "bones": [{"id": "b1", "name": "Arm", "parent": None,
                      "pivot": [0.0, 8.0, 0.0], "rotation": [0.0, 0.0, 0.0]}],
           "cubes": [],
           "animations": [anim("a1", "Walk", 10.0), anim("a2", "Run", 20.0)]}
geo = payload_to_geometry(payload)
runner = GeometryImport(scene, geo, with_armature=True,
                        animations=payload["animations"])
while not runner.done:
    runner.step(1 << 30)
arm = next(o for o in scene.objects if o.type == 'ARMATURE')

# 面板「新建」空动画并设为当前 → 序列化整库
n = animlib.create_managed_action(bpy.data, "NewEmpty")
animlib.activate_action(scene, arm, n)
pl, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
ids = [a["id"] for a in pl.get("animations") or []]
names = [a["name"] for a in pl.get("animations") or []]
assert "a1" in ids and "a2" in ids, \
    f"切到空动画后旧动画被丢（应整库带出）: {names}"
assert "NewEmpty" in names, "新建(空)动画没带出（应出现于 BB）"
nw = next(a for a in pl["animations"] if a["name"] == "NewEmpty")
assert nw["bones"] == {}, "新建空动画 bones 应为空"
assert any(a["name"] == "Run" and a["bones"].get("b1") for a in pl["animations"]), \
    "Run 内容应保留"
print("=== MULTI-ANIM LIBRARY SERIALIZE ASSERTIONS PASSED ===")
