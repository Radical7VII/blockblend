"""errors.py 纯函数测试：全局错误兜底（sys/threading excepthook）。

不 import bpy：install/uninstall 与 hook 的主线程分支只在真实 Blender 冒烟验证
（hook 内延迟导入 bpy，无 bpy 时静默降级）。
"""
import sys
import threading

import pytest

from blender_addon import errors


def test_format_exc():
    try:
        raise ValueError("boom")
    except ValueError:
        exc_type, exc_value, exc_tb = sys.exc_info()
    text = errors.format_exc(exc_type, exc_value, exc_tb)
    assert "ValueError: boom" in text
    assert "Traceback" in text


def test_install_uninstall_replaces_hooks():
    errors.uninstall()  # 幂等
    assert not errors._installed
    errors.install()
    assert errors._installed
    assert sys.excepthook is errors._hook_main
    assert threading.excepthook is errors._hook_thread
    errors.install()  # 幂等：重复安装不覆盖
    assert sys.excepthook is errors._hook_main
    errors.uninstall()
    assert not errors._installed
    assert sys.excepthook is sys.__excepthook__
    assert threading.excepthook is threading.__excepthook__
    errors.uninstall()  # 幂等


def test_hook_main_without_bpy_does_not_crash():
    """无 bpy 环境（离线 pytest）下主线程 hook 只打 console，不抛。"""
    try:
        raise RuntimeError("x")
    except RuntimeError:
        exc_type, exc_value, exc_tb = sys.exc_info()
    errors._hook_main(exc_type, exc_value, exc_tb)  # 不抛即通过


def test_hook_thread_does_not_crash():
    try:
        raise KeyError("k")
    except KeyError:
        exc_type, exc_value, exc_tb = sys.exc_info()

    import types
    args = types.SimpleNamespace(
        exc_type=exc_type, exc_value=exc_value, exc_traceback=exc_tb)

    errors._hook_thread(args)  # 不抛即通过
