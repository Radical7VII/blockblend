"""动画管理——BL 端「像 Blockbench 一样管理多条动画」(2026-09-06, v2)。

模型对齐 mcblend(armature.mcblend.animations 列表)与 Blockbench 语义:
**库里有哪些动画、顺序、loop、来源的注册表在 mcblend armature 上**,是
有序 JSON 列表 `arm["blockblend_anims"]`(随 .blend 持久)。每条 entry:
    {"id": 稳定 id(= BB Animation id), "name": 展示名(= BB 动画名),
     "loop": "once"|"loop"|"hold", "origin": "blender"|"bb",
     "action": 内容 action 的名字(可缺省),
     "frame_start"/"frame_end": 该动画自己的帧范围}
列表序 = BB 展示/同步序。注册表**只增/显式删**,不靠 bpy.data 扫描 →
顺序天然就是 BB 序、新建即追加、空轨道永远在库(没有"孤儿"概念)。

每条动画的内容载体 = 一个带 `blockblend_id` 的 Blender Action(整段烤好的
关键帧;BB 同步需要按骨取值,不能用 mcblend 的 NLA 合成工作流)。action 上
的 blockblend_* 属性保留为镜像(active 快速路径/旧文件迁移用),canonical
读注册表 entry。

- active(当前编辑动画) = armature animation_data.action(pose 插帧只落它,
  BL→BB 也优先它)。
- 切换 = 摘 active → 把 scene 帧范围写回旧 entry → 挂新 action → 把新 entry
  帧范围套 scene(与 mcblend save/load_animation_properties 一致)。
- 删除只走面板显式删(entry + action),永不自动清理。

依赖可注入(不 import bpy 顶层;注册表是 arm 上普通自定义属性字符串,item
语法读写,真 bpy 与测试假对象一致),offline 单测喂假对象即可。
"""
from __future__ import annotations

import json
import math
import uuid
from typing import Any, Iterable, List, Optional, Tuple

# S3（2026-09-06）：动画级 Bedrock/Molang 字段——随 BB→BL 拉取存注册表
# entry，BL→BB 导出时原样回推（不数值化、不求值）。改名/复制随 entry 带。
ANIM_FIELDS = ("anim_time_update", "blend_weight", "start_delay", "loop_delay")
LOOP_VALUES = ("once", "loop", "hold")
_REG_KEY = "blockblend_anims"


# scene 帧范围当前反映的是哪条动画(activate 套用过其 stored frames)?
# 切走时只有 scene 确实在展示该动画(activate 加载过、用户在改它)才把
# scene 范围回写;导入后从未被加载的动画(如 GeometryImport 收尾时 active
# 停在最后一条、scene 还是工厂范围)不被回写盖掉导入帧长(2026-09-06 实测:
# Run 帧长 25 被 scene 1..250 覆盖)。
_scene_owner: dict = {}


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


# ---------------------------------------------------------------- legacy 辅助

def is_managed(action: Any) -> bool:
    """该 action 是否为 BlockBlend 管理的动画(带 blockblend_id)。"""
    if action is None:
        return False
    return bool(_g(action, "blockblend_id"))


def order_of(action: Any) -> int:
    """action 的旧展示序号(blockblend_order,迁移用);缺省 -1。"""
    try:
        v = int(_g(action, "blockblend_order", -1))
        return v
    except (TypeError, ValueError):
        return -1


def managed_actions(actions_iter: Iterable[Any]) -> List[Any]:
    """legacy:动作库 = 所有带 blockblend_id 的 action(旧文件迁移前用)。

    新代码一律走注册表(entries + action_entries);此函数仅供旧文件第一次
    ensure_entries 迁移,以及无注册表场景的序列化兜底。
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
    """把 action 登记为 BlockBlend 动画(action 镜像属性)。

    注册表时代 canonical 在 arm 的 entry 上,这里写 action 镜像(旧文件迁移
    时会读它重建 entry;active 快速路径读 id)。新代码请用 add/upsert。
    """
    action.use_fake_user = True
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
    """写 action 的 loop 镜像;mirror Blender use_cyclic(仅 loop 才环路)。"""
    loop = loop if loop in LOOP_VALUES else "once"
    _s(action, "blockblend_loop", loop)
    try:
        action.use_cyclic = (loop == "loop")
        _s(action, "blockblend_last_cyclic", bool(action.use_cyclic))
    except Exception:
        pass
    return loop


def cycle_loop(action: Any) -> str:
    """once→loop→hold→once 轮换(legacy,作用于 action 镜像);返回新值。"""
    cur = _g(action, "blockblend_loop", "once") or "once"
    if cur not in LOOP_VALUES:
        cur = "once"
    nxt = LOOP_VALUES[(LOOP_VALUES.index(cur) + 1) % len(LOOP_VALUES)]
    return set_loop(action, nxt)


def stored_frames(action: Any):
    """action 镜像存的帧范围 (start,end);未存返回 (None,None)。"""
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


def time_origin(scene, arm=None):
    """Return game time zero for the displayed rig. Legacy animation starts at 1."""
    owner = _g(scene, 'blockblend_range_owner')
    if isinstance(owner, str) and owner and (arm is None or owner == active_id(arm)):
        return getattr(scene, 'frame_start', 1)
    if arm is not None:
        first, _ = stored_frames(current_action(arm))
        if first is not None:
            return first
    return 1


def sync_active_range(scene, arm):
    """Remember a timeline edit before switching, duplicating or exporting."""
    uid = active_id(arm)
    if not uid or _g(scene, 'blockblend_range_owner') != uid:
        return
    start, end = int(scene.frame_start), int(scene.frame_end)
    prior = _g(scene, 'blockblend_display_range')
    if prior is not None and tuple(prior) == (start, end):
        return
    action = current_action(arm)
    if prior is not None and getattr(action, 'use_frame_range', False):
        action.frame_start = min(action.frame_end, start)
        action.frame_end = end
        action.frame_start = start
    _s(scene, 'blockblend_display_range', [start, end])
    if stored_frames(action) != (start, end) and (prior is not None or not getattr(action, 'use_frame_range', False)):
        _s(action, 'blockblend_frame_start', start)
        _s(action, 'blockblend_frame_end', end)
        store(arm, [dict(e, frame_start=start, frame_end=end) if e["id"] == uid else e
                    for e in entries(arm)])


def remember_timeline(scene, arm):
    """Capture only the rig whose action is actually displayed."""
    action = current_action(arm)
    if action is None or _g(scene, 'blockblend_range_owner') != _g(action, 'blockblend_id'):
        return
    sync_active_range(scene, arm)
    _s(action, 'blockblend_cursor', float(scene.frame_current) +
       float(getattr(scene, 'frame_subframe', 0.0)))


def show_timeline(scene, arm):
    uid = active_id(arm)
    if uid and has_registry(arm) and _g(scene, 'blockblend_range_owner') != uid:
        activate(scene, arm, uid)


# ----------------------------------------------------------------- 注册表

def has_registry(arm: Any) -> bool:
    try:
        raw = arm.get(_REG_KEY)
    except Exception:
        raw = getattr(arm, _REG_KEY, None)
    return bool(raw)


def entries(arm: Any) -> List[dict]:
    """注册表全部 entry(有序,规范化)。无注册表 → []。"""
    raw = None
    try:
        raw = arm.get(_REG_KEY)
    except Exception:
        raw = getattr(arm, _REG_KEY, None)
    out: List[dict] = []
    if not raw:
        return out
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return out
    if not isinstance(data, list):
        return out
    for e in data:
        if not isinstance(e, dict):
            continue
        e = normalize_entry(e)
        if e.get("id"):
            out.append(e)
    return out


def normalize_entry(e: dict) -> dict:
    """补齐 entry 字段缺省(缺失 origin 默认 blender——旧文件保护空轨)。

    S3（2026-09-06）：动画级 Molang 字段（ANIM_FIELDS）非空才保留——随
    BB→BL 导入写 entry、BL→BB 导出原样回推；改名/复制 entry 时一并带。
    """
    def _num(v):
        try:
            return int(float(v)) if v is not None else None
        except (TypeError, ValueError):
            return None
    loop = str(e.get("loop") or "once")
    if loop not in LOOP_VALUES:
        loop = "once"
    origin = str(e.get("origin") or "blender")
    if origin not in ("blender", "bb"):
        origin = "blender"
    out = {
        "id": str(e.get("id") or ""),
        "name": str(e.get("name") or "animation"),
        "loop": loop,
        "origin": origin,
        "action": str(e["action"]) if e.get("action") else None,
        "frame_start": _num(e.get("frame_start")),
        "frame_end": _num(e.get("frame_end")),
    }
    if e.get("action_seen") and out["action"]:
        out["action_seen"] = True
    for k in ANIM_FIELDS:
        v = e.get(k)
        if v:
            out[k] = str(v)
    return out


def store(arm: Any, lst: List[dict]) -> None:
    """整表写回 arm(规范化 + 去重 id,保持序)。"""
    seen = set()
    clean = []
    for e in lst:
        if not isinstance(e, dict):
            continue
        e = normalize_entry(e)
        if not e["id"] or e["id"] in seen:
            continue
        seen.add(e["id"])
        clean.append(e)
    _s(arm, _REG_KEY, json.dumps(clean, ensure_ascii=False))
    if hasattr(arm, "blockblend_motion_rows"):
        from . import motion_ui
        motion_ui.sync_motion_rows(arm, sync_index=False)


# ── keyframe sidecar（S2/S3，2026-09-06）────────────────────────────
# 每 action 自定义属性 blockblend_kf（JSON）：BB 关键帧里 BL 无法表达/无法
# 求值的部分原样载体，导出时合并回 payload，防整库推回把 BB 侧内容清掉。
#   "post": {bone: {chan: {time: {"pre":[…3], "post":[…3]}}}}  2dp 出入值对
#   "expr": {bone: {chan: {time: {"x":…,"y":…,"z":…,"interpolation": …}}}}  表达式帧
# time 键 = 秒（float → str(round(t, 4))，与 payload keyframe time 同口径）。

_KF_KEY = "blockblend_kf"


def kf_time_key(t: Any) -> str:
    """sidecar 时间键：秒 → round 4 字符串（与 payload time 发射口径一致）。"""
    try:
        return str(round(float(t), 4))
    except (TypeError, ValueError):
        return str(t)


def kf_sidecar(action: Any) -> dict:
    """读 action sidecar；无/坏数据返回 {}（不抛）。"""
    if action is None:
        return {}
    raw = _g(action, _KF_KEY, None)
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return {}
    try:
        return dict(raw)
    except Exception:
        return {}


def kf_sidecar_store(action: Any, data: Optional[dict]) -> None:
    """写 action sidecar；data 空 → 删除属性（不留 stale）。"""
    if action is None:
        return
    if data:
        _s(action, _KF_KEY, json.dumps(data, ensure_ascii=False))
    else:
        try:
            del action[_KF_KEY]
        except Exception:
            try:
                delattr(action, _KF_KEY)
            except Exception:
                pass


def kf_sidecar_clear(action: Any) -> None:
    kf_sidecar_store(action, None)


def ensure_entries(arm: Any, actions_iter: Optional[Iterable[Any]] = None,
                   actions_owner: Any = None) -> List[dict]:
    """保证 arm 有注册表;缺省时迁移旧动作库(actions_iter 里带 id 的 action,
    按 blockblend_order/名字排)→ 存盘。返回注册表。
    """
    if has_registry(arm):
        return entries(arm)
    migrated = []
    for a in (actions_iter or ()):
        if not is_managed(a):
            continue
        aid = str(_g(a, "blockblend_id") or "")
        if not aid:
            continue
        fs, fe = stored_frames(a)
        migrated.append({
            "id": aid,
            "name": str(_g(a, "name", "animation")),
            "loop": str(_g(a, "blockblend_loop", "once") or "once"),
            "origin": str(_g(a, "blockblend_origin", "blender") or "blender"),
            "action": str(getattr(a, "name", "")) or None,
            "action_seen": True,
            "frame_start": fs,
            "frame_end": fe,
        })
    if migrated:
        order_by_id = {}
        for a in (actions_iter or ()):
            aid = str(_g(a, "blockblend_id") or "")
            if aid:
                order_by_id[aid] = order_of(a)
        migrated.sort(key=lambda e: (order_by_id.get(e["id"], 1 << 30),
                                     e["name"]))
    store(arm, migrated)
    return entries(arm)


def entry_for_id(arm: Any, anim_id: str) -> Optional[dict]:
    if not anim_id:
        return None
    for e in entries(arm):
        if e["id"] == anim_id:
            return e
    return None


def entry_action(bpy_data: Any, entry: dict) -> Optional[Any]:
    """entry → 内容 action:先按名,再按 id 扫兜底(外部改名/删名恢复)。"""
    if not isinstance(entry, dict) or not entry.get("id"):
        return None
    aid = entry["id"]
    name = entry.get("action")
    if name:
        try:
            a = bpy_data.actions.get(name)
        except Exception:
            a = None
        if a is not None and str(_g(a, "blockblend_id") or "") == aid:
            return a
        if a is not None and not _g(a, "blockblend_id"):
            # 无主同名 action:登记它(id 一致即可复用内容)
            init_managed_action(a, name, aid)
            return a
    try:
        for a in bpy_data.actions:
            if str(_g(a, "blockblend_id") or "") == aid:
                return a
    except Exception:
        pass
    return None


def action_entries(bpy_data: Any, arm: Any) -> List[Tuple[dict, Any]]:
    """注册表逐条解析 → [(entry, action)];action 缺失的 entry 仍返回
    (action=None, 由调用方决定重建空 action 或跳过,不静默丢轨道)。
    """
    out = []
    for e in entries(arm):
        a = entry_action(bpy_data, e)
        out.append((e, a))
    return out
def add_entry(bpy_data: Any, arm: Any, action: Optional[Any] = None,
              name: Optional[str] = None,
              anim_id: Optional[str] = None,
              origin: str = "blender", loop: str = "once",
              frame_start: Optional[int] = None,
              frame_end: Optional[int] = None,
              extra: Optional[dict] = None) -> dict:
    """注册表追加一条(末尾=BB 追加序);action 缺省则新建空 action。
    返回新 entry。extra：动画级 Molang 字段（ANIM_FIELDS），随 entry 存。"""
    lst = entries(arm)
    if action is None:
        try:
            action = bpy_data.actions.new(name or "Animation")
        except Exception:
            action = None
    aid = anim_id or new_animation_id()
    nm = name or (str(getattr(action, "name", "Animation"))
                  if action is not None else "Animation")
    if action is not None:
        try:
            if getattr(action, "name", nm) != nm:
                action.name = nm
        except Exception:
            nm = str(getattr(action, "name", nm))
        init_managed_action(action, nm, aid, loop=loop,
                            frame_start=frame_start, frame_end=frame_end,
                            origin=origin)
    entry_dict = {
        "id": aid, "name": nm, "loop": loop, "origin": origin,
        "action": str(getattr(action, "name", "")) if action is not None else None,
        "frame_start": frame_start, "frame_end": frame_end,
        "action_seen": action is not None,
    }
    if extra:
        entry_dict.update({k: v for k, v in extra.items()
                           if k in ANIM_FIELDS and v})
    entry = normalize_entry(entry_dict)
    lst.append(entry)
    store(arm, lst)
    return entry


def upsert_entry(bpy_data: Any, arm: Any, entry: dict,
                 action: Optional[Any] = None) -> dict:
    """按 id 更新或追加一条(导入/BB 拉取用,保持原序位置)。

    S3（2026-09-06）：动画级 Molang 字段（ANIM_FIELDS）——新载荷没带时
    保留既有（BL 改名/loop 等操作不知道这些字段）；导入侧的「显式清空」
    由调用方（jsonimport）负责。
    """
    e = normalize_entry(entry)
    if action is None and e.get("action"):
        action = entry_action(bpy_data, e)
    if action is not None:
        e.update(action=action.name, action_seen=True)
        init_managed_action(
            action, e["name"], e["id"], loop=e["loop"],
            frame_start=e.get("frame_start"), frame_end=e.get("frame_end"),
            origin=e["origin"])
    lst = entries(arm)
    for i, old in enumerate(lst):
        if old["id"] == e["id"]:
            for k in ANIM_FIELDS:
                if k not in e and old.get(k):
                    e[k] = old[k]
            lst[i] = e
            break
    else:
        lst.append(e)
    store(arm, lst)
    return e


def remove_entry(bpy_data: Any, arm: Any, anim_id: str,
                 delete_action: bool = True) -> bool:
    """显式删一条:注册表移除 + (默认)删 action;是当前 active 先摘除。"""
    if not anim_id:
        return False
    e = entry_for_id(arm, anim_id)
    if e is None:
        # 注册表外但 action 带该 id(不一致状态)也清理 action
        if delete_action:
            _remove_action_by_id(bpy_data, anim_id)
        return False
    lst = [x for x in entries(arm) if x["id"] != anim_id]
    store(arm, lst)
    if delete_action:
        a = entry_action(bpy_data, e)
        if a is not None:
            _drop_action(bpy_data, a, arm)
    return True


def set_entry_name(bpy_data: Any, arm: Any, anim_id: str,
                   new_name: str) -> bool:
    """改名:action.name + entry(名即 BB 动画名)。"""
    e = entry_for_id(arm, anim_id)
    if e is None:
        return False
    a = entry_action(bpy_data, e)
    if a is not None:
        try:
            a.name = new_name
        except Exception:
            pass
    e["name"] = str(new_name)
    e["action"] = str(getattr(a, "name", new_name)) if a is not None else e.get("action")
    lst = [x if x["id"] != anim_id else normalize_entry(e)
           for x in entries(arm)]
    store(arm, lst)
    return True


def set_entry_field(arm: Any, anim_id: str, field: str, value: Any) -> bool:
    """Store an animation-level Molang expression. An empty value clears it."""
    if field not in ANIM_FIELDS or not isinstance(value, str):
        return False
    lst = entries(arm)
    for entry in lst:
        if entry["id"] == anim_id:
            entry[field] = value
            store(arm, lst)
            return True
    return False


def set_entry_loop(arm: Any, anim_id: str, loop: str,
                   bpy_data: Any = None) -> Optional[str]:
    """轮换/设定 entry loop(写 entry + action 镜像);返回新 loop 或 None。

    bpy_data 显式传入才写 action 镜像(离线单测可注入假 bpy.data;
    不传则扫描真 bpy——无 bpy 时镜像跳过,entry 仍是 canonical)。
    """
    e = entry_for_id(arm, anim_id)
    if e is None:
        return None
    loop = loop if loop in LOOP_VALUES else "once"
    e["loop"] = loop
    lst = [x if x["id"] != anim_id else normalize_entry(e)
           for x in entries(arm)]
    store(arm, lst)
    # action 镜像(存在才写;不存在无妨——add 时已初始化)
    if bpy_data is None:
        actions = _iter_actions_wherever()
    else:
        try:
            actions = list(bpy_data.actions)
        except TypeError:
            actions = []
    for a in actions:
        if str(_g(a, "blockblend_id") or "") == anim_id:
            set_loop(a, loop)
            break
    return loop


def cycle_entry_loop(arm: Any, anim_id: str, bpy_data: Any = None) -> Optional[str]:
    e = entry_for_id(arm, anim_id)
    if e is None:
        return None
    cur = e.get("loop") or "once"
    nxt = LOOP_VALUES[(LOOP_VALUES.index(cur) + 1) % len(LOOP_VALUES)]
    return set_entry_loop(arm, anim_id, nxt, bpy_data=bpy_data)


def current(arm: Any) -> Tuple[Optional[dict], Optional[Any]]:
    """(当前 entry, 当前 action);active 不在注册表/无注册表 → (None, action|
    None 兼容 legacy)。"""
    a = current_action(arm)
    if a is None:
        return (None, None)
    aid = _g(a, "blockblend_id")
    if aid:
        e = entry_for_id(arm, str(aid))
        return (e, a)
    return (None, a)


def release_pose_channels(arm, previous, current):
    """Reset only managed transform components released by an Action switch.

    Blender otherwise holds the last evaluated pose on channels absent from
    the next clip. Blockbench starts every clip from the rest pose.
    """
    if previous is None or previous == current or not hasattr(arm, "pose"):
        return
    from . import anim_bake, serialize_mc
    managed = _g(arm, 'blockblend_bb_bones') or {}

    def components(action):
        if action is None:
            return set()
        return {(anim_bake.bone_name(fc), match.group(2), fc.array_index)
                for fc in serialize_mc._anim_fcurves(action, arm)
                if anim_bake.active(fc) and (match := serialize_mc._pose_dp_re.match(fc.data_path))}

    for name, prop, axis in components(previous) - components(current):
        if name not in managed:
            continue
        pb = arm.pose.bones.get(name)
        if pb:
            default = prop == "scale" or (prop == "rotation_quaternion" and axis == 0) or (
                prop == "rotation_axis_angle" and axis == 2)
            getattr(pb, prop)[axis] = float(default)


def activate(scene: Any, arm: Any, target: Any, *, apply_scene_state: bool = True) -> bool:
    """设当前编辑动画。target = entry dict | anim_id str | action。

    - 有注册表:按 anim_id/entry;action 缺失自动重建空 action(blender 轨
      不丢;bb 轨跳过)。
    - 无注册表(legacy):target 为 action 时走旧 activate_action 语义。
    切走前把 scene 帧范围写回旧 entry/action,切回时套上新的(帧长随动画)。
    导入时由调用方设置时间轴和预览，可仅绑定 Action。
    """
    if not has_registry(arm):
        # legacy: 仅支持 action
        if isinstance(target, dict):
            return False
        if isinstance(target, str):
            return False
        return _activate_action_legacy(scene, arm, target)
    if apply_scene_state:
        sync_active_range(scene, arm)
    entry = None
    if isinstance(target, dict):
        entry = normalize_entry(target)
    elif isinstance(target, str):
        entry = entry_for_id(arm, target)
    if entry is None:
        return False
    anim_id = entry["id"]
    # 摘当前前:scene 帧范围只在确实展示着 prev(activate 曾把它套到 scene,
    # 或 prev 尚无记录帧长=新建)时才回写;导入后从未被 activate 加载的轨
    # (scene 是别的时间轴状态)不回写,防盖掉导入帧长。
    prev_e, prev_a = current(arm)
    switching = apply_scene_state and (prev_e is None or prev_e["id"] != anim_id or
                                       _g(scene, 'blockblend_range_owner') != anim_id)
    if switching and prev_a is not None:
        remember_timeline(scene, arm)
    if (apply_scene_state and prev_e is not None and prev_e["id"] != anim_id
            and not getattr(prev_a, "use_frame_range", False)):
        owner = _g(scene, 'blockblend_range_owner') or _scene_owner.get(id(arm))
        prev_owned = owner == prev_e["id"]
        prev_unknown = (prev_e.get("frame_end") is None)
        if prev_owned or prev_unknown:
            try:
                fs = int(getattr(scene, "frame_start", 1))
                fe = int(getattr(scene, "frame_end", 250))
            except Exception:
                fs, fe = 1, 250
            prev_e["frame_start"], prev_e["frame_end"] = fs, fe
            lst = [x if x["id"] != prev_e["id"] else prev_e
                   for x in entries(arm)]
            store(arm, lst)
            if prev_a is not None:
                _s(prev_a, "blockblend_frame_start", fs)
                _s(prev_a, "blockblend_frame_end", fe)
    # 本调用将由我们把 target 的 stored frames 套到 scene(或为其记录当前)
    if apply_scene_state:
        _scene_owner[id(arm)] = anim_id
    # 解析/重建内容 action
    try:
        import bpy as _b
        bpy_data = _b.data
    except Exception:
        bpy_data = None
    action = entry_action(bpy_data, entry) if bpy_data is not None else None
    if action is None and bpy_data is not None \
            and entry.get("origin", "blender") != "bb":
        action = bpy_data.actions.new(entry["name"] or "Animation")
        init_managed_action(action, entry["name"], anim_id,
                            loop=entry.get("loop") or "once",
                            frame_start=entry.get("frame_start"),
                            frame_end=entry.get("frame_end"),
                            origin=entry.get("origin") or "blender")
        entry.update(action=action.name, action_seen=True)
        lst = [x if x["id"] != anim_id else entry for x in entries(arm)]
        store(arm, lst)
    if action is None:
        return False
    try:
        ad = getattr(arm, "animation_data", None)
        if ad is None:
            ad = arm.animation_data_create()
        if apply_scene_state and hasattr(scene, "blockblend_molang_preview"):
            from . import molang_preview
            molang_preview.prepare_action_switch(scene, arm)
        ad.action = action
    except Exception:
        return False
    if not apply_scene_state:
        return True
    release_pose_channels(arm, prev_a, action)
    fs, fe = entry.get("frame_start"), entry.get("frame_end")
    if fs is None and fe is None:
        try:
            entry["frame_start"] = int(getattr(scene, "frame_start", 1))
            entry["frame_end"] = int(getattr(scene, "frame_end", 250))
        except Exception:
            pass
        lst = [x if x["id"] != anim_id else entry for x in entries(arm)]
        store(arm, lst)
    else:
        if fs is not None and fe is not None and getattr(scene, "frame_end", fe) < fs:
            scene.frame_end = fe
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
    if hasattr(scene, '__setitem__'):
        scene['blockblend_range_owner'] = anim_id
        scene['blockblend_display_range'] = [scene.frame_start, scene.frame_end]
    if hasattr(scene, "blockblend_molang_preview"):
        from . import molang_preview
        cursor = scene.frame_current + scene.frame_subframe
        if switching:
            cursor = _g(action, 'blockblend_cursor', scene.frame_start)
            cursor = max(scene.frame_start, min(scene.frame_end, cursor))
        with molang_preview.pause():
            scene.frame_set(math.floor(cursor), subframe=cursor - math.floor(cursor))
        molang_preview.sync_for_arm(scene, arm)
    if hasattr(arm, "blockblend_motion_rows"):
        from . import motion_ui
        motion_ui.sync_motion_rows(arm, sync_index=True)
    if (hasattr(action, "pose_markers") and hasattr(scene, "frame_start")
            and _g(action, "blockblend_metadata")
            and _g(action, "blockblend_event_markers") is None):
        from . import action_ui
        action_ui.sync_event_markers(scene, arm, action)
    return True


def _activate_action_legacy(scene: Any, arm: Any, action: Any) -> bool:
    """旧语义(无注册表场景/单测 legacy 路径)。"""
    if action is None or not is_managed(action):
        return False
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
        return False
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
    return True


# ------------------------------------------------------- legacy 建/删/复制

def create_managed_action(bpy_data: Any, name: str,
                          loop: str = "once",
                          anim_id: Optional[str] = None,
                          order: Optional[int] = None) -> Any:
    """legacy:新建登记 action(不涉及注册表)。新代码用 add_entry(arm 侧)。"""
    a = bpy_data.actions.new(name)
    return init_managed_action(a, name,
                               anim_id or new_animation_id(), loop=loop,
                               origin="blender", order=order)


def duplicate_managed_action(bpy_data: Any, src: Any,
                             new_name: Optional[str] = None,
                             order: Optional[int] = None) -> Any:
    """复制动作库 action(含关键帧)为新动画(新 id)。"""
    a = src.copy()
    a.name = new_name or f"{_g(src, 'name', 'animation')} copy"
    return init_managed_action(a, a.name, new_animation_id(),
                               loop=_g(src, "blockblend_loop", "once") or "once",
                               origin="blender", order=order)


def remove_managed_action(bpy_data: Any, action: Any, arm: Any = None) -> None:
    """legacy:删除动作库 action;若是 armature active 先摘除。"""
    if not is_managed(action):
        return
    if arm is not None and current_action(arm) == action:
        try:
            arm.animation_data.action = None
        except Exception:
            pass
    _drop_action(bpy_data, action, arm)


def _drop_action(bpy_data: Any, action: Any, arm: Any = None) -> None:
    if action is None:
        return
    if arm is not None and current_action(arm) == action:
        try:
            arm.animation_data.action = None
        except Exception:
            pass
    action.use_fake_user = False
    try:
        bpy_data.actions.remove(action, do_unlink=True)
    except Exception:
        try:
            bpy_data.actions.remove(action)
        except Exception:
            pass


def _remove_action_by_id(bpy_data: Any, anim_id: str) -> None:
    actions = getattr(bpy_data, "actions", None)
    if actions is None:
        return
    try:
        items = list(actions)
    except TypeError:
        items = []
    for a in items:
        if str(_g(a, "blockblend_id") or "") == anim_id:
            _drop_action(bpy_data, a)
            return


def _iter_actions_wherever():
    """尽量拿到 bpy.data.actions 迭代(调用方在真 Blender 线程里)。"""
    try:
        import bpy as _b
        return list(_b.data.actions)
    except Exception:
        return []


def activate_action(scene: Any, arm: Any, action: Any) -> None:
    """兼容旧名:legacy action 切换(无注册表时等价旧行为)。"""
    _activate_action_legacy(scene, arm, action)


def capture_current_scene_range(scene: Any) -> None:
    """Persist an explicitly edited scene range on the active model's current animation."""
    armatures = [
        o for o in getattr(scene, 'objects', ())
        if getattr(o, 'type', None) == 'ARMATURE'
    ]
    if not armatures:
        return
    managed = [o for o in armatures if _g(o, 'blockblend_bb_bones')]
    selected = getattr(scene, 'blockblend_active_armature', None)
    if selected in managed:
        target = selected
    elif managed:
        try:
            import bpy as _b
            active = getattr(getattr(_b, 'context', None), 'active_object', None)
        except Exception:
            active = None
        target = active if active in managed else managed[0]
    else:
        target = armatures[0]
    entry, action = current(target)
    if action is None:
        action = current_action(target)
    if action is None:
        return
    if getattr(action, "use_frame_range", False):
        return
    fs, fe = int(scene.frame_start), int(scene.frame_end)
    _s(action, 'blockblend_frame_start', fs)
    _s(action, 'blockblend_frame_end', fe)
    if entry is not None:
        entry.update(frame_start=fs, frame_end=fe)
        store(target, [entry if e['id'] == entry['id'] else e for e in entries(target)])


def _native_frames(action):
    if getattr(action, "use_frame_range", False):
        return int(round(action.frame_start)), int(round(action.frame_end))
    return stored_frames(action)


def reconcile_native_actions(bpy_data: Any, arm: Any, scene: Any) -> None:
    """Follow native Action edits and preserve the identity of copied tracks."""
    if not has_registry(arm):
        return
    sync_active_range(scene, arm)
    try:
        actions = list(bpy_data.actions)
    except (AttributeError, TypeError):
        actions = None
    by_name = {a.name: a for a in actions or ()}
    by_id = {}
    for action in actions or ():
        aid = _g(action, "blockblend_id")
        if aid:
            by_id.setdefault(str(aid), []).append(action)

    original = entries(arm)
    updated = []
    owners = {}
    for entry in original:
        aid = entry["id"]
        name = entry.get("action")
        candidate = by_name.get(name)
        matches = by_id.get(aid, ())
        if candidate is not None and _g(candidate, "blockblend_id") == aid:
            action = candidate
        elif len(matches) == 1:
            action = matches[0]
        else:
            action = None
        if action is None:
            if (actions is not None and name and not matches
                    and (entry["origin"] != "bb" or entry.get("action_seen"))):
                continue
            updated.append(entry)
            continue

        owners[aid] = action
        entry = dict(entry, name=action.name, action=action.name, action_seen=True)
        if not getattr(action, "use_fake_user", False):
            action.use_fake_user = True
        cyclic = bool(getattr(action, "use_cyclic", False))
        last = _g(action, "blockblend_last_cyclic", entry["loop"] == "loop")
        if cyclic != bool(last):
            if cyclic:
                entry["loop"] = "loop"
            elif entry["loop"] == "loop":
                entry["loop"] = "once"
        if _g(action, "blockblend_loop") != entry["loop"]:
            _s(action, "blockblend_loop", entry["loop"])
        if _g(action, "blockblend_last_cyclic") != cyclic:
            _s(action, "blockblend_last_cyclic", cyclic)
        if getattr(action, "use_frame_range", False):
            fs, fe = _native_frames(action)
            entry.update(frame_start=fs, frame_end=fe)
            if stored_frames(action) != (fs, fe):
                _s(action, "blockblend_frame_start", fs)
                _s(action, "blockblend_frame_end", fe)
        updated.append(entry)
    if updated != original:
        store(arm, updated)

    ad = getattr(arm, "animation_data", None)
    active = getattr(ad, "action", None)
    if active is None or any(a == active for a in owners.values()):
        return
    inherited_id = str(_g(active, "blockblend_id") or "")
    source = next((e for e in updated if e["id"] == inherited_id), None)
    aid = new_animation_id() if inherited_id in by_id and (
        inherited_id in owners or len(by_id[inherited_id]) > 1
    ) else inherited_id or new_animation_id()
    fs, fe = _native_frames(active)
    loop = _g(active, "blockblend_loop", "once")
    cyclic = bool(getattr(active, "use_cyclic", False))
    if cyclic:
        loop = "loop"
    elif loop == "loop":
        loop = "once"
    add_entry(bpy_data, arm, action=active, name=active.name, anim_id=aid,
              origin="blender", loop=loop,
              frame_start=fs if fs is not None else int(scene.frame_start),
              frame_end=fe if fe is not None else int(scene.frame_end),
              extra=source)
