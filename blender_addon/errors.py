"""全局错误兜底：Blender 惯例的 sys.excepthook / threading.excepthook。

Blender 插件错误报告惯例（2026-08-04 确认）：
- Operator 上下文（用户点按钮）：self.report({'ERROR'}, msg) → Info Editor + 状态栏。
  这是唯一能写 Info 的通道，自动同步（timer/线程）没有 operator 上下文，调不了。
- 非 Operator 上下文：print + traceback（Blender 官方 addon，如 io_scene_gltf2，
  都这么干）——Blender 会把 stdout/stderr 打进 Console 窗口；macOS 从 Finder
  启动时 stdout 被丢弃不可见，从终端 `blender` 启动可见。
- 全局兜底：sys.excepthook（主线程未捕获异常，含 timer/depsgraph 回调抛错）
  + threading.excepthook（子线程），避免任何异常静默丢失。

本模块顶层不 import bpy（离线 pytest 约束；bpy 只在 hook 内延迟导入）。
"""
import sys
import threading
import traceback

_installed = False


def format_exc(exc_type, exc_value, exc_tb) -> str:
    """纯函数：格式化为完整 traceback 文本（可单测）。"""
    return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))


def _write_scene_error(message: str) -> None:
    """把最后错误写入 scene.blockblend_last_error（N 面板状态框显示）。

    仅在主线程可安全调用；任何失败（无 bpy / 无 scene / context 异常）
    都静默降级为仅 console 输出——兜底自身绝不能抛。
    """
    try:
        import bpy
        scene = bpy.context.scene
        if scene is not None:
            scene.blockblend_last_error = message
    except Exception:
        pass


def _hook_main(exc_type, exc_value, exc_tb) -> None:
    """主线程未捕获异常：console + 面板。"""
    tb = format_exc(exc_type, exc_value, exc_tb)
    print(f"[blockblend] 未捕获异常:\n{tb}", file=sys.stderr)
    _write_scene_error(f"未捕获异常: {exc_value}")


def _hook_thread(args) -> None:
    """子线程未捕获异常：仅 console（线程内不能碰 bpy 数据）。"""
    tb = format_exc(args.exc_type, args.exc_value, args.exc_traceback)
    print(f"[blockblend] 子线程未捕获异常:\n{tb}", file=sys.stderr)


def install() -> None:
    """注册全局兜底（addon 启用时调用）。幂等。"""
    global _installed
    if _installed:
        return
    sys.excepthook = _hook_main
    threading.excepthook = _hook_thread
    _installed = True


def uninstall() -> None:
    """恢复默认（addon 卸载时调用）。幂等。"""
    global _installed
    if not _installed:
        return
    sys.excepthook = sys.__excepthook__
    threading.excepthook = threading.__excepthook__
    _installed = False
