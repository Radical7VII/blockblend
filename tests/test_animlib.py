"""animlib 动画管理核心逻辑 offline 单测（2026-09-06）。"""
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


def _arm(action=None):
    return types.SimpleNamespace(
        animation_data=types.SimpleNamespace(action=action))


def _scene(fs=1, fe=250):
    return types.SimpleNamespace(frame_start=fs, frame_end=fe)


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
