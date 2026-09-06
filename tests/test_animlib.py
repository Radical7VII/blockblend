"""animlib 动画管理核心逻辑 offline 单测（2026-09-06）。"""
import contextlib
import sys
import types

from blender_addon import animlib
class FakeAction:
    def __init__(self, name):
        self.name = name
        self.use_cyclic = False
        self._c = {}
        self._owner = None

    def __getitem__(self, k):
        return self._c[k]

    def __setitem__(self, k, v):
        self._c[k] = v

    def copy(self):
        n = FakeAction(f"{self.name} copy")
        n._c = dict(self._c)
        n.use_cyclic = self.use_cyclic
        if self._owner is not None:
            self._owner.append(n)
        return n


class FakeDataActions:
    def __init__(self):
        self.items = []

    def new(self, name):
        a = FakeAction(name)
        a._owner = self.items
        self.items.append(a)
        return a

    def remove(self, action, do_unlink=False):
        if action in self.items:
            self.items.remove(action)

    def get(self, name):
        for a in self.items:
            if a.name == name:
                return a
        return None

    def __iter__(self):
        return iter(self.items)


def _arm(action=None):
    return types.SimpleNamespace(
        animation_data=types.SimpleNamespace(action=action))


def _scene(fs=1, fe=250):
    return types.SimpleNamespace(frame_start=fs, frame_end=fe)

@contextlib.contextmanager
def _bpy_ctx(data):
    """注入假 bpy(仅 activate 注册表路径解析/建 action 用)。"""
    saved = sys.modules.get("bpy")
    sys.modules["bpy"] = types.SimpleNamespace(data=data)
    try:
        yield
    finally:
        if saved is None:
            sys.modules.pop("bpy", None)
        else:
            sys.modules["bpy"] = saved



def test_animlib_managed_filter_and_id():
    orphan = FakeAction("orphan")
    a = FakeAction("Idle"); a["blockblend_id"] = "x1"
    b = FakeAction("Walk"); b["blockblend_id"] = "x2"
    assert animlib.is_managed(a) and not animlib.is_managed(orphan)
    lst = animlib.managed_actions([b, orphan, a])
    assert lst == [a, b], "名字排序,未登记排除"
    assert animlib.new_animation_id() and isinstance(animlib.new_animation_id(), str)


def test_animlib_init_and_loop_cycle():
    da = FakeDataActions()
    a = da.new("Run")
    animlib.init_managed_action(a, "Run", "r1", loop="hold", frame_end=120)
    assert a["blockblend_id"] == "r1"
    assert a["blockblend_loop"] == "hold"
    assert a.use_cyclic is False, "hold 不环路"
    # once→loop→hold→once
    assert animlib.cycle_loop(a) == "once"
    assert animlib.cycle_loop(a) == "loop"
    assert a.use_cyclic is True, "loop → use_cyclic"
    assert animlib.cycle_loop(a) == "hold"
    assert a.use_cyclic is False
    # 非法值回落 once
    animlib.set_loop(a, "bogus")
    assert a["blockblend_loop"] == "once"


def test_animlib_current_and_activate_switches_frame_range():
    da = FakeDataActions()
    s1 = da.new("Idle"); animlib.init_managed_action(s1, "Idle", "i1")
    s2 = da.new("Walk"); animlib.init_managed_action(s2, "Walk", "w1",
                                                     loop="loop", frame_end=60)
    scene = _scene(fs=1, fe=250)
    arm = _arm()
    assert animlib.current_action(arm) is None
    assert animlib.active_id(arm) is None
    # 首次设 s1: 无原 active 可暂存;s1 无存帧 → 补存当前(1,250)
    animlib.activate_action(scene, arm, s1)
    assert arm.animation_data.action is s1
    assert animlib.current_action(arm) is s1
    assert animlib.active_id(arm) == "i1"
    fs, fe = animlib.stored_frames(s1)
    assert (fs, fe) == (1, 250)
    # 切到 s2(存 60):先把 s1 帧范围(当前 1..250)暂存;再把 scene 切到 s2 的 60
    scene.frame_end = 300
    animlib.activate_action(scene, arm, s2)
    assert arm.animation_data.action is s2
    assert scene.frame_end == 60, "恢复目标动画长度"
    # s1 已被暂存为切走前的 300
    assert animlib.stored_frames(s1) == (1, 300)
    # 切回 s1 → scene 恢复 1..300
    animlib.activate_action(scene, arm, s1)
    assert arm.animation_data.action is s1
    assert scene.frame_end == 300
    # 未登记 action 不当 current
    assert animlib.current_action(_arm(FakeAction("orphan"))) is None


def _data(da):
    return types.SimpleNamespace(actions=da)


def test_animlib_create_duplicate_remove():
    da = FakeDataActions()
    data = _data(da)
    a = animlib.create_managed_action(data, "Jump", loop="loop")
    assert animlib.is_managed(a) and a in da.items
    assert a["blockblend_loop"] == "loop"
    # 复制出新 id,保留 loop/名字后缀
    d = animlib.duplicate_managed_action(data, a, "Jump 2")
    assert d in da.items and d is not a
    assert d["blockblend_id"] != a["blockblend_id"]
    assert d["blockblend_loop"] == "loop"
    # 删除当前:先摘 armature active 再移除
    scene = _scene()
    arm = _arm(a)
    animlib.remove_managed_action(data, a, arm)
    assert arm.animation_data.action is None
    assert a not in da.items
    # 未登记的不删
    orphan = FakeAction("x")
    da.items.append(orphan)
    animlib.remove_managed_action(data, orphan)
    assert orphan in da.items


def test_animlib_order_sorts_like_bb():
    """managed_actions 按 blockblend_order(BB 展示序)排;无 order 排最后按名。"""
    da = FakeDataActions()
    data = _data(da)
    run = animlib.create_managed_action(data, "Run", order=1)
    walk = animlib.create_managed_action(data, "Walk", order=0)
    idle = animlib.create_managed_action(data, "Idle")  # 无 order
    got = [a.name for a in animlib.managed_actions(data.actions.items)]
    # Walk(0) Run(1) 在前; Idle 无 order → 末尾
    assert got[0] == "Walk" and got[1] == "Run", got
    assert got[-1] == "Idle", got
    assert animlib.order_of(walk) == 0


# ── 2026-09-06 v2: armature 注册表(blockblend_anims) ─────────────────

def _reg_arm():
    return _arm()


def test_registry_add_entries_order_and_defaults():
    """add_entry 末尾追加;缺失字段规范化(缺失 origin→blender 保护空轨)。"""
    da = FakeDataActions()
    data = _data(da)
    arm = _reg_arm()
    assert not animlib.has_registry(arm)
    e1 = animlib.add_entry(data, arm, name="Run", loop="hold")
    e2 = animlib.add_entry(data, arm, name="Walk")
    es = animlib.entries(arm)
    assert [e["name"] for e in es] == ["Run", "Walk"], "追加保持序"
    assert es[0]["id"] == e1["id"] and es[1]["id"] == e2["id"]
    assert es[0]["origin"] == "blender" and es[0]["loop"] == "hold"
    assert es[1]["loop"] == "once"
    # action 镜像同步登记(id 对应)
    a = data.actions.get("Run")
    assert animlib.is_managed(a) and a["blockblend_id"] == e1["id"]
    # upsert 按 id 更新位置不变
    animlib.upsert_entry(data, arm, {
        "id": e1["id"], "name": "Run2", "loop": "loop", "origin": "bb",
        "action": "Run", "frame_start": 1, "frame_end": 60})
    es = animlib.entries(arm)
    assert [e["name"] for e in es] == ["Run2", "Walk"]
    assert es[0]["frame_end"] == 60 and es[0]["origin"] == "bb"
    # entry_action 按名解析;改名后按 id 兜底解析
    assert animlib.entry_action(data, es[0]).name == "Run"
    a.name = "Run2"
    assert animlib.entry_action(data, es[0]).name == "Run2"


def test_registry_migrate_legacy_actions():
    """ensure_entries:旧动作库(bpy.data 扫描)迁成注册表,顺序按 order。"""
    da = FakeDataActions()
    data = _data(da)
    arm = _reg_arm()
    b = da.new("B"); animlib.init_managed_action(b, "B", "bid", order=1)
    a = da.new("A"); animlib.init_managed_action(a, "A", "aid", order=0,
                                                 loop="loop", frame_end=40)
    es = animlib.ensure_entries(arm, da.items)
    assert [e["name"] for e in es] == ["A", "B"], "按 order 迁移"
    assert es[0]["frame_end"] == 40 and es[0]["loop"] == "loop"
    assert animlib.has_registry(arm)
    # 再次调用幂等
    assert animlib.entries(arm) == es


def test_registry_remove_entry_and_rename_loop():
    """remove_entry:注册表 + action 同删(active 先摘);改名/loop 双写。"""
    da = FakeDataActions()
    data = _data(da)
    scene = _scene()
    arm = _reg_arm()
    e = animlib.add_entry(data, arm, name="Jump", anim_id="j1",
                          loop="loop", frame_end=30)
    arm.animation_data.action = data.actions.get("Jump")  # 手动挂 active
    # 改名
    assert animlib.set_entry_name(data, arm, "j1", "JumpNew")
    assert data.actions.get("JumpNew") is not None
    assert animlib.entry_for_id(arm, "j1")["name"] == "JumpNew"
    # loop 轮换(loop→hold) + action 镜像
    lp = animlib.cycle_entry_loop(arm, "j1", data)
    assert lp == "hold"
    act = animlib.entry_action(data, animlib.entry_for_id(arm, "j1"))
    assert act["blockblend_loop"] == "hold" and act.use_cyclic is False
    # 删除:active 摘除 + entry/action 移除
    assert animlib.current_action(arm) is act
    assert animlib.remove_entry(data, arm, "j1")
    assert animlib.entry_for_id(arm, "j1") is None
    assert animlib.current_action(arm) is None
    assert not any(animlib.is_managed(x)
                    and x["blockblend_id"] == "j1"
                    for x in da.items)


def test_registry_activate_scene_owner_writeback():
    """activate:切走只在 scene 展示着 prev 时回写(owner),否则保导入帧长。"""
    da = FakeDataActions()
    data = _data(da)
    arm = _reg_arm()
    scene = _scene(fs=1, fe=250)
    e_imp = animlib.add_entry(data, arm, name="Imp", anim_id="imp1",
                              origin="bb", frame_end=25)
    e_new = animlib.add_entry(data, arm, name="New", anim_id="n1")
    # 手动把 Imp 挂上(模拟导入收尾 active=Imp,scene 还是工厂 250)
    arm.animation_data.action = data.actions.get("Imp")
    with _bpy_ctx(data):
        # 切到 New:Imp 从未被 activate 加载(owner 未指它)→ 帧长不被 scene 盖
        assert animlib.activate(scene, arm, e_new["id"])
        assert animlib.entry_for_id(arm, "imp1")["frame_end"] == 25
        # 激活 Imp(scene 套 1..25)再改 scene=100 切走 → 记录 100
        assert animlib.activate(scene, arm, e_imp["id"])
        assert scene.frame_end == 25
        scene.frame_end = 100
        assert animlib.activate(scene, arm, e_new["id"])
        assert animlib.entry_for_id(arm, "imp1")["frame_end"] == 100
