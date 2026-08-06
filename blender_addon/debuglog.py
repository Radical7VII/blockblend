"""调试日志：位置/旋转同步诊断用（BL 端统一入口）。

开关：Preferences > Add-ons > BlockBlend > 调试日志（blockblend_debug），
默认开启。无 bpy 环境（离线 pytest）静默，不产生噪音；preferences 未就绪
时默认开（尽早暴露问题）。

日志前缀统一 `[blockblend]`，与 watcher/errors 既有输出一致，方便终端过滤。
"""
import sys
import time

# enabled() 结果缓存：序列化/apply 热路径每对象调用一次 log()，每次都读
# RNA preferences 是浪费。TTL 1s：改开关最多 1s 生效，成本可忽略。
_last_check = 0.0
_cached = False


def enabled() -> bool:
    """调试日志开关：读 addon preferences 的 blockblend_debug。

    无 bpy（离线测试）→ False 静默；preferences 未注册 → True（默认开）。
    结果 TTL 缓存 1s（热路径每对象调用，RNA 读取要避免）。
    """
    global _last_check, _cached
    now = time.monotonic()
    if now - _last_check < 1.0:
        return _cached
    _last_check = now
    try:
        import bpy
        addon = bpy.context.preferences.addons.get(__package__)
        prefs = addon.preferences if addon is not None else None
        if prefs is None:
            _cached = True
        else:
            _cached = bool(getattr(prefs, "blockblend_debug", True))
    except Exception:
        _cached = False
    return _cached


def log(msg: str) -> None:
    """按开关打印一条调试日志（stdout + flush，终端可见）。"""
    if enabled():
        print(f"[blockblend] {msg}", file=sys.stdout, flush=True)


def fmt(v) -> str:
    """数值列表紧凑格式化：每分量保留 3 位小数，如 [1.0, -0.5, 2.0]。"""
    return "[" + ", ".join(f"{float(x):.3f}" for x in v) + "]"


def max_cubes() -> int | None:
    """调试用：只同步前 N 个 cube（0/未设 = 不限，None = 不限）。

    读 addon preferences 的 blockblend_max_cubes（Preferences > Add-ons >
    BlockBlend）。无 bpy / 未注册 → None（不限）。
    """
    try:
        import bpy
        addon = bpy.context.preferences.addons.get(__package__)
        prefs = addon.preferences if addon is not None else None
        if prefs is None:
            return None
        n = int(getattr(prefs, "blockblend_max_cubes", 0) or 0)
        return n if n > 0 else None
    except Exception:
        return None
