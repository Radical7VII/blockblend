"""真实 Blender headless:BB payload → apply_snapshot → serialize_scene 往返验证。

用法: blender --background --python tests/headless_rt.py
"""
import sys, os
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "blender_addon"))
sys.path.insert(0, REPO)
import bpy
# 强制使用 repo 副本(Blender 可能已从 AppData 自动加载旧模块)
for m in list(sys.modules):
    if m == "blender_addon" or m.startswith("blender_addon."):
        del sys.modules[m]
import blender_addon
try:
    blender_addon.register()
except Exception as e:
    print("REGISTER_ERR:", e)
from blender_addon.importer import apply_snapshot
from blender_addon.serializer import serialize_scene
from blender_addon import coord
print("MODULE_SRC:", blender_addon.__file__)
print("HAS_ATTR:", hasattr(bpy.types.Object, "blockblend_id"))

# 清空场景
bpy.ops.wm.read_factory_settings(use_empty=True)

def bone(bid, parent='bb_root', pivot=(0,0,0), rotation=(0,0,0)):
    return {"id": bid, "name": bid, "parent": parent,
            "pivot": list(pivot), "rotation": list(rotation)}

def cube(cid, bone='bb_root', origin=(0,0,0), size=(16,16,16),
         pivot=(8,8,8), rotation=(0,0,0)):
    return {"id": cid, "name": cid, "bone": bone, "origin": list(origin),
            "size": list(size), "pivot": list(pivot),
            "rotation": list(rotation), "inflate": 0.0}

payload = {
    "protocol": "blockblend", "version": 3, "source": "blockbench",
    "scene_id": "rt", "scale": 1.0,
    "bones": [
        bone("bb_root"),
        bone("root", pivot=(0,-4,0)),
        bone("body", parent="root", pivot=(0,16,0)),
        bone("leftArm", parent="body", pivot=(-3.65,25.95,0), rotation=(0,0,-18)),
        bone("leftForearm", parent="leftArm", pivot=(-3.88,21.0,0.02)),
    ],
    "cubes": [
        cube("XiaoBi", bone="leftForearm",
             origin=(-4.875,13.97,-1.475), size=(2.5,7.0,3.0),
             pivot=(2.125,7.9,0)),
        cube("DaBi", bone="leftArm",
             origin=(-4.9,19.99,-1.5), size=(2.55,6.0,3.0),
             pivot=(2.15,7.9,0)),
        # 镜像 cube(size 负轴)
        cube("MirrorBox", bone="body",
             origin=(0,0,0), size=(-16,16,16), pivot=(0,0,0)),
        # 0 尺寸轴 cube(瞳孔贴片)
        cube("FlatPatch", bone="body",
             origin=(0,0,0), size=(2,0,2), pivot=(1,1,1)),
        # 隐藏 cube(BB visibility=false)
        cube("HiddenBox", bone="body",
             origin=(4,4,4), size=(8,8,8), pivot=(8,8,8), rotation=(0,0,0)),
    ],
    "animations": [],
}
payload["cubes"][-1]["visibility"] = False

scene = bpy.context.scene
scene.name = "rt"
scene.render.fps = 24
stats, warnings = apply_snapshot(scene, payload, 16.0)
print("=== apply stats:", stats)
print("=== warnings:", warnings)

objs = {o.blockblend_id: o for o in scene.objects if o.blockblend_id}
print("=== objects in scene:", sorted(objs))

# 每个对象的世界位置/尺寸/可见性
for cid, o in sorted(objs.items()):
    bb = o.bound_box
    dims = [bb[6][i] - bb[0][i] for i in range(3)] if bb else None
    loc = o.location
    parent = o.parent.blockblend_id if o.parent else None
    print(f"obj {cid:12s} type={o.type:5s} parent={str(parent):10s} "
          f"loc=({loc[0]:7.3f},{loc[1]:7.3f},{loc[2]:7.3f}) "
          f"dims={dims} hide={o.hide_viewport}")

# 世界矩阵位置(渲染位置)
print("\n=== world positions (rendered location, should be near model origin):")
for cid, o in sorted(objs.items()):
    t = o.matrix_world.to_translation()
    print(f"obj {cid:12s} world=({t[0]:8.3f},{t[1]:8.3f},{t[2]:8.3f})")

# 往返序列化
fwd = serialize_scene({"objects": scene.objects, "name": "rt"}, scale=16.0)
fwd_bones = {b["id"]: b for b in fwd["bones"]}
fwd_cubes = {c["id"]: c for c in fwd["cubes"]}
print("\n=== round-trip bone pivot:")
for b in payload["bones"]:
    if b["id"] == "bb_root":
        continue
    fp = fwd_bones[b["id"]]["pivot"]
    err = max(abs(fp[i]-b["pivot"][i]) for i in range(3))
    print(f"bone {b['id']:12s} orig={b['pivot']} fwd={fp} maxerr={err:.4f}")
print("\n=== round-trip cube origin/size/pivot:")
for c in payload["cubes"]:
    fc = fwd_cubes[c["id"]]
    eo = max(abs(fc["origin"][i]-c["origin"][i]) for i in range(3))
    es = max(abs(fc["size"][i]-c["size"][i]) for i in range(3))
    ep = max(abs(fc["pivot"][i]-c["pivot"][i]) for i in range(3))
    print(f"cube {c['id']:12s} origin err={eo:.4f} size err={es:.4f} pivot err={ep:.4f} "
          f"fwd size={fc['size']}")

# 视觉:mesh 顶点世界位置是否落在合理范围(不飞走/不消失)
print("\n=== mesh world corner extent:")
for c in payload["cubes"]:
    o = objs.get(c["id"])
    if o is None or o.type != 'MESH':
        continue
    ws = [o.matrix_world @ v.co for v in o.data.vertices]
    mn = [min(w[i] for w in ws) for i in range(3)]
    mx = [max(w[i] for w in ws) for i in range(3)]
    print(f"cube {c['id']:12s} world min={[round(x,3) for x in mn]} max={[round(x,3) for x in mx]}")

# ── 断言:round-trip 必须无损(回归:隐藏 cube matrix_world=0 导致 pivot 错位) ──
FAIL = []
for b in payload["bones"]:
    if b["id"] == "bb_root":
        continue
    fp = fwd_bones[b["id"]]["pivot"]
    err = max(abs(fp[i]-b["pivot"][i]) for i in range(3))
    if err > 1e-3:
        FAIL.append(f"bone {b['id']} pivot err {err}")
for c in payload["cubes"]:
    fc = fwd_cubes[c["id"]]
    for field in ("origin", "size", "pivot"):
        err = max(abs(fc[field][i]-c[field][i]) for i in range(3))
        if err > 1e-3:
            FAIL.append(f"cube {c['id']} {field} err {err}")
    o = objs.get(c["id"])
    if o is not None and o.type == 'MESH':
        # 隐藏 cube 的 matrix_world 必须正确(回归:Blender 隐藏对象不在 depsgraph,
        # 先 hide 再 update 的 matrix_world 恒为 0 → pivot/origin 推 0 → BB 错位)
        if o.hide_viewport:
            w = o.matrix_world.to_translation()
            pv = coord.pivot_from_translation(w, 16.0)
            err = max(abs(pv[i]-c["pivot"][i]) for i in range(3))
            if err > 1e-3:
                FAIL.append(f"hidden cube {c['id']} world->pivot err {err}")

if FAIL:
    print("\n=== FAIL:", FAIL)
    raise SystemExit(1)
print("\n=== ALL ROUND-TRIP ASSERTIONS PASSED ===")
bpy.ops.wm.quit_blender()
