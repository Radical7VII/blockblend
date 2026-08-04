"""BB 模型权威模式：轮询 BB 工程快照（模型域），变化时 apply 回 Blender 舞台。

设计（spec 2026-08-04 分域权威）：
- 模型域 BB 权威：Blender 舞台的 Empty/Mesh 是 BB 的投影，本模块负责自动跟随。
- 子线程 GET /snapshot?domains=model（loopback，不卡主线程）；主线程 timer
  消费，模型域指纹（md5 of bones+cubes）变化才 apply_snapshot —— apply 走
  增量对账（importer），且不应用动画域（动画归 Blender，BB 快照动画是
  Blender 推过去的旧数据）。
- 与正向同步（watcher）独立；开启时 watcher 的方向锁保证 Blender 几何不推回 BB。

模块顶层不 import bpy（离线 pytest 约束），bpy 依赖在运行时函数内懒加载。
"""
import hashlib
import json
import threading

from .client import SyncClient

POLL_INTERVAL = 1.0  # 秒


# ── 纯逻辑（离线可测，不 import bpy）─────────────────────────────
def model_fingerprint(payload: dict) -> str:
    """模型域指纹：bones+cubes 规范化 JSON 的 md5。

    BB 快照未变 → 指纹不变 → 跳过 apply（几何未动不触发 depsgraph 噪音）。
    UV/贴图名也在 cubes 内，模型域全部变化源均覆盖。
    """
    model = {"bones": payload.get("bones") or [], "cubes": payload.get("cubes") or []}
    text = json.dumps(model, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(text.encode("utf-8")).hexdigest()


# ── 运行时状态（主线程读写；子线程只写 _pending/_pulling）──────────
_timer = None
_pending = None       # (payload|None, error|None)，子线程写入，主线程消费
_pulling = False
_last_fp = None


def _port() -> int:
    try:
        from . import watcher
        return watcher._port()
    except Exception:
        return 32456


def _scale() -> float:
    try:
        from . import watcher
        return watcher._scale()
    except Exception:
        return 16.0


def _start_pull() -> None:
    global _pending, _pulling
    if _pulling:
        return
    _pulling = True

    def worker() -> None:
        global _pending, _pulling
        try:
            payload, error = SyncClient.shared(_port()).get_snapshot(domains="model")
            _pending = (payload, error)
        finally:
            _pulling = False

    threading.Thread(target=worker, daemon=True).start()


def _tick():
    """主线程 timer 回调。返回 None 取消；返回数字 = 下次间隔（秒）。"""
    global _pending, _last_fp
    import bpy
    scene = bpy.context.scene
    if scene is None or not getattr(scene, "blockblend_bb_model_authority", False):
        _pending = None
        _last_fp = None
        return None
    if _pending is not None:
        payload, error = _pending
        _pending = None
        if error and payload is None:
            scene.blockblend_follow_status = "未连接"
            scene.blockblend_follow_last_error = f"跟随失败: {error}"
        elif payload is not None:
            fp = model_fingerprint(payload)
            if fp != _last_fp:
                _last_fp = fp
                from datetime import datetime
                from .importer import apply_snapshot
                try:
                    stats, warnings = apply_snapshot(
                        scene, payload, _scale(), domains=("model",))
                    scene.blockblend_follow_status = "跟随中"
                    scene.blockblend_follow_last_sync = datetime.now().strftime("%H:%M:%S")
                    scene.blockblend_follow_last_error = (
                        "; ".join(warnings) if warnings else "")
                except Exception as e:
                    scene.blockblend_follow_last_error = f"跟随失败: {e}"
    if not _pulling:
        _start_pull()
    return POLL_INTERVAL


def start() -> None:
    """开启模型跟随：注册主线程轮询 timer（首次 0.1s 后立即拉一次对齐）。"""
    global _timer
    if _timer is not None:
        return
    import bpy
    _timer = bpy.app.timers.register(_tick, first_interval=0.1)


def stop() -> None:
    """关闭模型跟随：取消 timer，清空 pending 与指纹。"""
    global _timer, _pending, _last_fp
    if _timer is not None:
        import bpy
        try:
            bpy.app.timers.unregister(_timer)
        except Exception:
            pass
        _timer = None
    _pending = None
    _last_fp = None
