"""跨测试文件共享的 addon 模块隔离助手。

背景（这个坑咬过两次，2026-08-13）：`blender_addon` 的子模块顶层 `import bpy`，
模块对象会把**首次 import 时**的 bpy 桩永久绑成 `模块.bpy`。测试文件各自注入
不同的 fake，于是「谁先 import 谁定生死」——单跑全绿、整套跑挂。

只 `sys.modules.pop("blender_addon.ui")` 不够：`from blender_addon import ui`
会**先取包对象上的 `ui` 属性**（前一个测试 import 时 Python 自动设的），拿到的
还是绑着旧桩的模块。必须连包属性一起删，并走 `importlib.import_module`
（它只认 sys.modules，不看包属性）。
"""
import importlib
import sys
from contextlib import contextmanager
from unittest import mock


def _purge(name: str) -> None:
    """从 sys.modules 与父包属性上同时抹掉一个模块。"""
    sys.modules.pop(name, None)
    if "." in name:
        pkg_name, _, attr = name.rpartition(".")
        pkg = sys.modules.get(pkg_name)
        if pkg is not None and hasattr(pkg, attr):
            try:
                delattr(pkg, attr)
            except AttributeError:
                pass


@contextmanager
def isolated_addon_import(fake_bpy, *names):
    """在替换 bpy 的上下文里全新 import 指定 addon 子模块。

    yield 出 {模块短名: 模块对象}。退出时把这些模块以及期间新引入的其它
    `blender_addon.*` 全部清掉，避免把本次的桩泄漏给后续测试文件。
    """
    before = {k for k in sys.modules if k.startswith("blender_addon")}
    for n in names:
        _purge(n)
    with mock.patch.dict(sys.modules, {"bpy": fake_bpy}):
        try:
            mods = {n.rpartition(".")[2]: importlib.import_module(n) for n in names}
            yield mods
        finally:
            for n in [k for k in sys.modules
                      if k.startswith("blender_addon") and k not in before]:
                _purge(n)
            for n in names:
                _purge(n)
