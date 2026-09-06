"""动画管理(动作库)——BL 端「像 Blockbench 一样管理多条动画」(2026-09-06)。

模型:每条 BB 动画 = 一个带 `blockblend_id` 的 Blender Action(动作库)。
同一时刻 Blender 只有一个 action 是「当前编辑动画」= mcblend armature 上
`animation_data.action`(pose 插帧只落它,BL→BB 也序列化它)。面板做的事 =
列出动作库、点选设当前(切 active + 恢复该动画帧范围)、设 loop(once/loop/
hold)、改名、新建/复制/删除——全部以 action 为单元。

约定(属性都写在 action 上,随 .blend 持久,见 serialize_mc):
- `blockblend_id`:  稳定 id(= BB Animation id;serialize_mc._anim_id 同源)
- `blockblend_loop`: 'once'|'loop'|'hold'(serialize_mc._anim_loop 优先读)
- `blockblend_frame_start/end`: 该动画自己的帧范围(切走时暂存,切回时恢复,
  让 serialize 的 length=(frame_end-1)/fps 对该动画正确)

依赖可注入(不 import bpy 顶层;每个动作函数吃现成对象),offline 单测喂假
action/armature/scene 即可,不需要真 Blender。
"""
from __future__ import annotations

import uuid
from typing import Any, Iterable, List, Optional

LOOP_VALUES = ("once", "loop", "hold")


def _g(obj: Any, key: str, default: Any = None):
    try:
        return obj[key]
    except Exception:
        try:
            return getattr(obj, key, default)
        except Exception:
            return default


def _s(obj: Any, key: str, value: Any) -> None:
    try:
        obj[key] = value
        return
    except Exception:
        pass
    try:
        setattr(obj, key, value)
    except Exception:
        pass


def is_managed(action: Any) -> bool:
    """该 action 是否为 BlockBlend 管理的动画(带 blockblend_id)。"""
    if action is None:
        return False
    return bool(_g(action, "blockblend_id"))


def order_of(action: Any) -> int:
    """action 的 BB 展示顺序(blockblend_order);缺省很大 → 排最后按名。"""
    try:
        v = int(_g(action, "blockblend_order", -1))
        return v
    except (TypeError, ValueError):
        return -1


def managed_actions(actions_iter: Iterable[Any]) -> List[Any]:
    """动作库 = 所有带 blockblend_id 的 action。

    排序按 BB 顺序(blockblend_order,导入时按 payload 序写入；BL 新建追加
    在末尾)；无 order 的按名字兜底排最后，稳定。
    """
    return sorted((a for a in actions_iter if is_managed(a)),
                  key=lambda a: (order_of(a) if order_of(a) >= 0
                                 else 1 << 30,
                                 str(_g(a, "name", ""))))


def new_animation_id() -> str:
    return uuid.uuid4().hex


def init_managed_action(action: Any, name: str, anim_id: str,
                        loop: str = "once",
                        frame_start: Optional[int] = None,
                        frame_end: Optional[int] = None,
                        origin: Optional[str] = None,
                        order: Optional[int] = None) -> Any:
    """把 action 登记为 BlockBlend 动画(写 id/loop/帧范围/来源/顺序)。"""
    _s(action, "blockblend_id", anim_id)
    if origin is not None:
        _s(action, "blockblend_origin", origin)
    if order is not None:
        _s(action, "blockblend_order", int(order))
    set_loop(action, loop if loop in LOOP_VALUES else "once")
    if frame_start is not None:
        _s(action, "blockblend_frame_start", int(frame_start))
    if frame_end is not None:
        _s(action, "blockblend_frame_end", int(frame_end))
    return action


def set_loop(action: Any, loop: str) -> str:
    """写 action 的 loop 形式;mirror Blender use_cyclic(仅 loop 才环路)。"""
    loop = loop if loop in LOOP_VALUES else "once"
    _s(action, "blockblend_loop", loop)
    try:
        action.use_cyclic = (loop == "loop")
    except Exception:
        pass
    return loop


def cycle_loop(action: Any) -> str:
    """once→loop→hold→once 轮换;返回新值。"""
    cur = _g(action, "blockblend_loop", "once") or "once"
    if cur not in LOOP_VALUES:
        cur = "once"
    nxt = LOOP_VALUES[(LOOP_VALUES.index(cur) + 1) % len(LOOP_VALUES)]
    return set_loop(action, nxt)


def stored_frames(action: Any):
    """action 存的帧范围 (start,end);未存返回 (None,None)。"""
    fs = _g(action, "blockblend_frame_start")
    fe = _g(action, "blockblend_frame_end")
    return (int(fs) if fs is not None else None,
            int(fe) if fe is not None else None)


def current_action(arm: Any) -> Optional[Any]:
    """mcblend armature 当前 active 的 action(不在动作库则 None)。"""
    try:
        ad = getattr(arm, "animation_data", None)
        a = getattr(ad, "action", None) if ad is not None else None
    except Exception:
        return None
    return a if is_managed(a) else None


def active_id(arm: Any) -> Optional[str]:
    a = current_action(arm)
    return _g(a, "blockblend_id") if a is not None else None


def activate_action(scene: Any, arm: Any, action: Any) -> None:
    """把 action 设成 armature 当前编辑动画并恢复其帧范围。

    切走前先把原 active 动画的当前帧范围暂存到它自己(否则切回长度丢失);
    再设 action;再把它存的帧范围套到场景时间轴(没存就保持现状但补存当前,
    保证之后切走能记住)。
    """
    prev = current_action(arm)
    if prev is not None and prev is not action:
        try:
            fs = int(getattr(scene, "frame_start", 1))
            fe = int(getattr(scene, "frame_end", 250))
        except Exception:
            fs, fe = 1, 250
        _s(prev, "blockblend_frame_start", fs)
        _s(prev, "blockblend_frame_end", fe)
    try:
        ad = arm.animation_data
        if ad is None:
            raise AttributeError("no animation_data")
        ad.action = action
    except Exception:
        return
    fs, fe = stored_frames(action)
    if fs is None and fe is None:
        try:
            _s(action, "blockblend_frame_start", int(scene.frame_start))
            _s(action, "blockblend_frame_end", int(scene.frame_end))
        except Exception:
            pass
    else:
        if fs is not None:
            try:
                scene.frame_start = fs
            except Exception:
                pass
        if fe is not None:
            try:
                scene.frame_end = fe
            except Exception:
                pass


def create_managed_action(bpy_data: Any, name: str,
                          loop: str = "once",
                          anim_id: Optional[str] = None,
                          order: Optional[int] = None) -> Any:
    """新建一个登记的 action(bpy.data.actions.new + 登记)。"""
    a = bpy_data.actions.new(name)
    return init_managed_action(a, name,
                               anim_id or new_animation_id(), loop=loop,
                               origin="blender", order=order)


def duplicate_managed_action(bpy_data: Any, src: Any,
                             new_name: Optional[str] = None,
                             order: Optional[int] = None) -> Any:
    """复制一个动作库 action(含 keyframe)为新动画(新 id)。"""
    a = src.copy()
    a.name = new_name or f"{_g(src, 'name', 'animation')} copy"
    return init_managed_action(a, a.name, new_animation_id(),
                               loop=_g(src, "blockblend_loop", "once") or "once",
                               origin="blender", order=order)


def remove_managed_action(bpy_data: Any, action: Any, arm: Any = None) -> None:
    """删除动作库 action;若是 armature active 先摘除。"""
    if not is_managed(action):
        return
    if arm is not None and current_action(arm) is action:
        try:
            arm.animation_data.action = None
        except Exception:
            pass
    try:
        bpy_data.actions.remove(action, do_unlink=True)
    except Exception:
        try:
            bpy_data.actions.remove(action)
        except Exception:
            pass
