> **执行状态：已于 2026-07-31 全部实现并端到端验证通过。** 本文件是历史实现计划，保留供未来加功能时参考协议设计与任务拆分。
> **实际实现以代码 + spec 为准**，与计划的差异：
> - 坐标映射：计划 Task 2 描述为纯 swap `[x,z,y]`（借鉴 mcblend），实测会破坏右手性导致 Blockbench 预览镜像，**实际修正为 `[-x, z, y]`**（翻 X 补偿）。详见 spec §5。
> - 构建工具：计划用 Bun，**实际用 esbuild + npm**（`node build.mjs`）。
> - 测试：计划用 Bun test，**实际用 `node --test --experimental-strip-types`**。
> - 实现中发现并修复的关键 bug 见 spec §13 或 git log。
> - 格式门禁（2026-08-16 放宽）：原计划/早期实现要求 Blockbench 工程必须是 Bedrock 格式，否则跳过同步。现 BB→BL 序列化、BL→BB apply、编辑触发三处都只要求 Outliner 就绪（`Array.isArray(Outliner.root)`），非 Bedrock 工程（Generic 等）也能双向同步。

# BlockBlend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现 Blender → Blockbench 的实时几何同步：Blender 中 mesh/empty 的增删改与变换，经防抖后全量快照 POST 到 Blockbench 内的 HTTP server，由其按 id diff 后增量更新 Bedrock 模型。

**Architecture:** Blockbench 起 HTTP server（端口 32456），Blender add-on 是唯一主动推送方。全量快照 + Blockbench 端 id diff。坐标转换借鉴 mcblend 的 `.xzy` + XZY 欧拉法。Empty 作骨骼代理，mesh 取 bbox 成 cube。

**Tech Stack:** Blender add-on（纯 Python，bpy + mathutils + urllib）；Blockbench plugin（TypeScript + Bun 构建，`requireNativeModule("net")`）；协议 JSON over HTTP。

**Spec:** `docs/specs/2026-07-30-blockblend-design.md`

---

## File Structure

```
blockblend/
├── protocol/
│   └── schema.json              # 协议 JSON Schema（双端共享参考）
├── blender_addon/
│   ├── __init__.py              # bl_info + register/unregister
│   ├── props.py                 # Scene 属性
│   ├── coord.py                 # 坐标转换纯函数（无 bpy 依赖，可单测）
│   ├── serializer.py            # 场景 → 协议 dict
│   ├── client.py                # HTTP POST（子线程）
│   ├── watcher.py               # depsgraph handler + 防抖 timer
│   └── ui.py                    # N 面板
├── blockbench_plugin/
│   ├── index.ts                 # BBPlugin.register
│   ├── server.ts                # net TCP server + 极简 HTTP
│   ├── diff.ts                  # 快照 diff（纯函数）
│   ├── applier.ts               # 应用 diff 到 Blockbench
│   ├── types.ts                 # 协议 TS 类型
│   ├── package.json
│   └── tsconfig.json
└── tests/
    ├── test_coord.py            # 坐标转换单测（纯 Python）
    ├── test_serializer.py       # 序列化单测（mock bpy）
    └── test_diff.ts             # diff 单测（Bun test）
```

**依赖边界**：`coord.py` 只用标准库，不 import bpy/mathutils —— 这样 CI 无需 Blender 即可单测。mathutils 的使用隔离在 `serializer.py`。`diff.ts` 是纯函数，不 import Blockbench 全局，可独立单测。

---

## Phase 1: 协议层

### Task 1: 协议 JSON Schema

**Files:**
- Create: `protocol/schema.json`

- [ ] **Step 1: 创建 schema.json**

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "BlockBlend Sync Payload",
  "type": "object",
  "required": ["protocol", "version", "source", "scene_id", "scale", "bones", "cubes"],
  "properties": {
    "protocol": { "const": "blockblend" },
    "version": { "const": 1 },
    "source": { "const": "blender" },
    "scene_id": { "type": "string" },
    "scale": { "type": "number", "minimum": 0 },
    "bones": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "name", "parent", "pivot", "rotation"],
        "properties": {
          "id": { "type": "string" },
          "name": { "type": "string" },
          "parent": { "type": ["string", "null"] },
          "pivot": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
          "rotation": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 }
        }
      }
    },
    "cubes": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "name", "bone", "origin", "size", "pivot", "rotation", "inflate"],
        "properties": {
          "id": { "type": "string" },
          "name": { "type": "string" },
          "bone": { "type": "string" },
          "origin": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
          "size": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
          "pivot": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
          "rotation": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
          "inflate": { "type": "number" }
        }
      }
    }
  }
}
```

- [ ] **Step 2: Commit**

```bash
git add protocol/schema.json
git commit -m "feat(protocol): add BlockBlend sync payload JSON schema"
```

---

## Phase 2: Blender add-on

### Task 2: 坐标转换 coord.py（TDD）

`coord.py` 只用标准库，零第三方依赖，保证 CI 可跑。

**Files:**
- Create: `blender_addon/coord.py`
- Create: `tests/test_coord.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_coord.py
import math
from blender_addon.coord import (
    swizzle_xzy, pivot_from_translation, rotation_from_xzy_euler,
    cube_origin_from_pivot_size, cube_size_from_dims
)


def test_swizzle_xzy_reorders():
    assert swizzle_xzy((1.0, 2.0, 3.0)) == [1.0, 3.0, 2.0]


def test_pivot_from_translation():
    assert pivot_from_translation((1.0, 2.0, 3.0)) == [1.0, 3.0, 2.0]


def test_rotation_identity_is_zero():
    e = (0.0, 0.0, 0.0)  # XZY 欧拉，弧度
    assert rotation_from_xzy_euler(e) == [0.0, 0.0, 0.0]


def test_rotation_single_axis_x_90deg():
    # XZY 欧拉，绕 X 转 90 度：(pi/2, 0, 0) -> [x,z,y]=[90,0,0]
    e = (math.pi / 2, 0.0, 0.0)
    r = rotation_from_xzy_euler(e)
    assert abs(r[0] - 90.0) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2]) < 1e-6


def test_rotation_flips_y_sign():
    # 绕 Z(Blender)=Y(Bedrock) 转 90 度：XZY 欧拉 (0,0,pi/2)
    e = (0.0, 0.0, math.pi / 2)
    r = rotation_from_xzy_euler(e)
    # [x,z,y] = [0, 0, -90]  (Y 翻号)
    assert abs(r[0]) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2] - (-90.0)) < 1e-6


def test_cube_origin_from_pivot_size():
    pivot = [0.0, 8.0, 0.0]
    size = [16.0, 8.0, 16.0]
    assert cube_origin_from_pivot_size(pivot, size) == [-8.0, 4.0, -8.0]


def test_cube_size_from_dims():
    # Blender dims (x,y,z) -> bedrock (x,z,y)
    assert cube_size_from_dims((2.0, 3.0, 4.0), scale=1.0) == [2.0, 4.0, 3.0]


def test_cube_size_applies_scale():
    assert cube_size_from_dims((2.0, 2.0, 2.0), scale=2.0) == [4.0, 4.0, 4.0]
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m pytest tests/test_coord.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'blender_addon.coord'`

- [ ] **Step 3: 实现 coord.py**

```python
# blender_addon/coord.py
"""坐标转换纯函数：Blender 坐标 → Bedrock 坐标。

约定：
- 输入向量均为 Blender 世界坐标 [x, y, z]（Z up）。
- 输出均为 Bedrock 坐标 [x, y, z]（Y up）。
- 旋转输入为 XZY 欧拉弧度，输出为角度。
不依赖 bpy/mathutils，保证可离线单测。
"""
import math
from typing import Sequence, List

Vec3 = Sequence[float]


def swizzle_xzy(v: Vec3) -> List[float]:
    """[x, y, z] -> [x, z, y]。"""
    return [float(v[0]), float(v[2]), float(v[1])]


def pivot_from_translation(t: Vec3) -> List[float]:
    """对象世界位置 → Bedrock pivot。"""
    return swizzle_xzy(t)


def rotation_from_xzy_euler(xzy_euler: Vec3) -> List[float]:
    """XZY 欧拉弧度 → Bedrock 旋转角度 [rx, ry, rz]。

    mcblend 方法：取 [x, z, y] 分量，翻 Y 符号，转角度。
    """
    rx, rz, ry = float(xzy_euler[0]), float(xzy_euler[1]), float(xzy_euler[2])
    ry = -ry
    deg = math.degrees
    return [deg(rx), deg(ry), deg(rz)]


def cube_size_from_dims(dims: Vec3, scale: float) -> List[float]:
    """Blender 对象 dimensions [x,y,z] → Bedrock cube size，乘 scale。"""
    s = float(scale)
    return [float(dims[0]) * s, float(dims[2]) * s, float(dims[1]) * s]


def cube_origin_from_pivot_size(pivot: Vec3, size: Vec3) -> List[float]:
    """Bedrock cube 最小角点 = pivot - size/2。"""
    return [pivot[i] - size[i] / 2.0 for i in range(3)]
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m pytest tests/test_coord.py -v`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add blender_addon/coord.py tests/test_coord.py
git commit -m "feat(blender): add coord conversion pure functions with tests"
```

---

### Task 3: 序列化器 serializer.py（TDD）

用 fake bpy 对象，离线单测。

**Files:**
- Create: `blender_addon/serializer.py`
- Create: `tests/test_serializer.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_serializer.py
import math
from blender_addon.serializer import serialize_scene


class FakeMatrix:
    """模拟 mathutils.Matrix，仅暴露本插件用到的方法。"""
    def __init__(self, translation, eul_xzy=(0.0, 0.0, 0.0)):
        self._t = translation
        self._e = eul_xzy
    def to_translation(self):
        return self._t
    def to_euler(self, order):
        assert order == 'XZY'
        return self._e


class FakeObj:
    def __init__(self, name, uuid, otype, matrix, dims=(1.0, 1.0, 1.0), parent=None):
        self.name = name
        self.uuid = uuid
        self.type = otype
        self.matrix_world = matrix
        self.dimensions = dims
        self.parent = parent


def test_empty_scene_has_only_root_bone():
    scene = {"objects": [], "name": "untitled"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["protocol"] == "blockblend"
    assert payload["version"] == 1
    assert payload["scene_id"] == "untitled"
    assert payload["bones"] == [{
        "id": "bb_root", "name": "bb_root", "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]
    }]
    assert payload["cubes"] == []


def test_single_cube_at_origin():
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    scene = {"objects": [cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["cubes"]) == 1
    c = payload["cubes"][0]
    assert c["id"] == "u1"
    assert c["name"] == "Cube"
    assert c["bone"] == "bb_root"
    # 原点在 (0,0,0)，size [1,1,1] → origin [-0.5,-0.5,-0.5]
    assert c["size"] == [1.0, 1.0, 1.0]
    assert c["origin"] == [-0.5, -0.5, -0.5]
    assert c["pivot"] == [0.0, 0.0, 0.0]


def test_cube_parented_to_empty_uses_empty_bone():
    empty = FakeObj("Body", "uE", 'EMPTY', FakeMatrix((0.0, 8.0, 0.0)))
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 8.0, 0.0)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    bones = {b["id"]: b for b in payload["bones"]}
    assert "uE" in bones and bones["uE"]["parent"] == "bb_root"
    cube_payload = payload["cubes"][0]
    assert cube_payload["bone"] == "uE"


def test_non_mesh_non_empty_skipped():
    cam = FakeObj("Cam", "uX", 'CAMERA', FakeMatrix((0.0, 0.0, 0.0)))
    scene = {"objects": [cam], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["cubes"] == []
    assert len(payload["bones"]) == 1  # only bb_root
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m pytest tests/test_serializer.py -v`
Expected: FAIL，`ModuleNotFoundError`

- [ ] **Step 3: 实现 serializer.py**

```python
# blender_addon/serializer.py
"""场景 → BlockBlend 协议 payload。

依赖 mathutils（仅用于 Matrix 操作），但所有坐标转换委托给 coord.py。
测试通过 fake 对象注入，无需真实 bpy。
"""
from typing import Any, Dict, List
from . import coord

BB_ROOT = "bb_root"


def _is_empty(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'EMPTY'


def _is_mesh(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'MESH'


def _find_empty_ancestor(obj: Any) -> Any:
    """沿 parent 链向上找第一个 Empty；带循环检测。"""
    seen = set()
    cur = obj
    while cur is not None:
        key = id(cur)
        if key in seen:
            return None  # 循环，放弃
        seen.add(key)
        cur = getattr(cur, "parent", None)
        if cur is not None and _is_empty(cur):
            return cur
    return None


def _matrix_parts(obj: Any):
    """返回 (translation_tuple, xzy_euler_tuple, dimensions_tuple)。"""
    mw = obj.matrix_world
    t = mw.to_translation()
    # mathutils Euler 支持 [i] 索引；fake 直接是 tuple
    e = mw.to_euler('XZY')
    try:
        e_tuple = (e[0], e[1], e[2])
    except TypeError:
        e_tuple = tuple(e)
    d = tuple(obj.dimensions)
    return t, e_tuple, d


def serialize_scene(scene: Any, scale: float = 1.0) -> Dict[str, Any]:
    """序列化一个 Blender 场景为 BlockBlend payload。

    scene 预期有 .objects（可迭代）与 .name；兼容 dict 形式 {"objects":[...], "name":...}。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
        scene_name = scene.get("name", "untitled")
    else:
        objects = scene.objects
        scene_name = getattr(scene, "name", "untitled")

    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    cubes: List[Dict[str, Any]] = []

    # 第一遍：收集 Empty → bone
    empty_ids = set()
    for obj in objects:
        if not _is_empty(obj):
            continue
        empty_ids.add(obj.uuid)
        t, e, _ = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(t)
        rot = coord.rotation_from_xzy_euler(e)
        parent_empty = _find_empty_ancestor(obj)
        parent_id = parent_empty.uuid if parent_empty is not None else BB_ROOT
        bones.append({
            "id": obj.uuid, "name": obj.name,
            "parent": parent_id, "pivot": pivot, "rotation": rot,
        })

    # 第二遍：收集 mesh → cube
    for obj in objects:
        if not _is_mesh(obj):
            continue
        t, e, d = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(t)
        rot = coord.rotation_from_xzy_euler(e)
        size = coord.cube_size_from_dims(d, scale)
        origin = coord.cube_origin_from_pivot_size(pivot, size)
        bone_empty = _find_empty_ancestor(obj)
        bone_id = bone_empty.uuid if bone_empty is not None else BB_ROOT
        cubes.append({
            "id": obj.uuid, "name": obj.name, "bone": bone_id,
            "origin": origin, "size": size, "pivot": pivot,
            "rotation": rot, "inflate": 0.0,
        })

    return {
        "protocol": "blockblend",
        "version": 1,
        "source": "blender",
        "scene_id": scene_name,
        "scale": float(scale),
        "bones": bones,
        "cubes": cubes,
    }
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m pytest tests/test_serializer.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add blender_addon/serializer.py tests/test_serializer.py
git commit -m "feat(blender): add scene serializer with tests"
```

---

### Task 4: HTTP client client.py（TDD）

**Files:**
- Create: `blender_addon/client.py`
- Create: `tests/test_client.py`

- [ ] **Step 1: 写失败测试（用本地起一个 echo server）**

```python
# tests/test_client.py
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from blender_addon.client import SyncClient


def _start_server(handler_response):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(n).decode('utf-8')
            handler_response['body'] = body
            handler_response['path'] = self.path
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode())
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
        def log_message(self, *a): pass
    srv = HTTPServer(('127.0.0.1', 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_post_payload_reaches_server():
    captured = {}
    srv = _start_server(captured)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    payload = {"protocol": "blockblend", "hello": "world"}
    ok = client.post_sync(payload)
    assert ok is True
    assert json.loads(captured['body'])["hello"] == "world"
    assert captured['path'] == '/sync'
    srv.shutdown()


def test_connection_failure_returns_false():
    # 端口 1 几乎肯定没监听
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    assert client.post_sync({"x": 1}) is False


def test_health_check_true_when_up():
    srv = _start_server({})
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    assert client.health() is True
    srv.shutdown()
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `python -m pytest tests/test_client.py -v`
Expected: FAIL，`ModuleNotFoundError`

- [ ] **Step 3: 实现 client.py**

```python
# blender_addon/client.py
"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。"""
import json
import urllib.request
import urllib.error
from typing import Any, Dict


class SyncClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 32456, timeout: float = 1.0):
        self._base = f"http://{host}:{port}"
        self._timeout = timeout

    def post_sync(self, payload: Dict[str, Any]) -> bool:
        url = f"{self._base}/sync"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, OSError, TimeoutError):
            return False

    def health(self) -> bool:
        url = f"{self._base}/health"
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, TimeoutError):
            return False
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `python -m pytest tests/test_client.py -v`
Expected: 3 passed

- [ ] **Step 5: Commit**

```bash
git add blender_addon/client.py tests/test_client.py
git commit -m "feat(blender): add HTTP sync client with tests"
```

---

### Task 5: 属性定义 props.py

**Files:**
- Create: `blender_addon/props.py`

- [ ] **Step 1: 实现 props.py**

```python
# blender_addon/props.py
"""Scene 级属性。需在真实 bpy 环境注册；本文件只定义，不 import bpy 顶层（在函数内 import）。"""
import bpy


def register():
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="启用同步", default=False,
        description="开启后场景变更会实时推送到 Blockbench",
    )
    bpy.types.Scene.blockblend_paused = bpy.props.BoolProperty(
        name="暂停", default=False,
        description="勾选时暂停自动同步（不序列化、不发送）",
    )
    bpy.types.Scene.blockblend_port = bpy.props.IntProperty(
        name="端口", default=32456, min=1, max=65535,
    )
    bpy.types.Scene.blockblend_debounce_ms = bpy.props.IntProperty(
        name="防抖(ms)", default=80, min=0, max=2000,
    )
    bpy.types.Scene.blockblend_scale = bpy.props.FloatProperty(
        name="缩放(Blender→Block)", default=1.0, min=0.001,
    )
    # 运行时状态（UI 只读显示）
    bpy.types.Scene.blockblend_status = bpy.props.StringProperty(default="未连接")
    bpy.types.Scene.blockblend_last_sync = bpy.props.StringProperty(default="")


def unregister():
    for prop in (
        "blockblend_enabled", "blockblend_paused", "blockblend_port",
        "blockblend_debounce_ms", "blockblend_scale",
        "blockblend_status", "blockblend_last_sync",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
```

- [ ] **Step 2: Commit**

```bash
git add blender_addon/props.py
git commit -m "feat(blender): add scene properties"
```

---

### Task 6: watcher.py（depsgraph + 防抖）

**Files:**
- Create: `blender_addon/watcher.py`

- [ ] **Step 1: 实现 watcher.py**

```python
# blender_addon/watcher.py
"""监听 depsgraph 变更，防抖后触发序列化+发送。

序列化在主线程（bpy 数据线程不安全），发送在子线程（避免阻塞 UI）。
"""
import bpy
import threading
from datetime import datetime
from .serializer import serialize_scene
from .client import SyncClient

_timer = None           # bpy.app.timers handle
_dirty = False
_send_lock = threading.Lock()


def _has_relevant_change(depsgraph):
    """只对 MESH/EMPTY 变更感兴趣。"""
    try:
        for upd in depsgraph.updates:
            obj = upd.id
            if getattr(obj, "type", None) in ('MESH', 'EMPTY'):
                return True
    except Exception:
        return True  # 保守起见
    return False


def _on_depsgraph_update(scene, depsgraph):

    if not scene.blockblend_enabled or scene.blockblend_paused:
        return
    if not _has_relevant_change(depsgraph):
        return
    global _dirty
    _dirty = True
    # 启动/重置防抖 timer
    global _timer
    if _timer is None:
        delay = max(0.001, scene.blockblend_debounce_ms / 1000.0)
        bpy.app.timers.register(_timer_callback, first_interval=delay)


def _timer_callback():
    """在主线程被 timers 调用。"""
    global _timer, _dirty
    scene = bpy.context.scene
    if scene is None:
        _timer = None
        return None  # 返回 None 取消 timer
    if scene.blockblend_paused or not scene.blockblend_enabled:
        _dirty = False
        _timer = None
        return None
    if not _dirty:
        _timer = None
        return None
    _dirty = False
    # 序列化（主线程）
    try:
        payload = serialize_scene(scene, scale=scene.blockblend_scale)
    except Exception as e:
        scene.blockblend_status = f"序列化失败: {e}"
        _timer = None
        return None
    # 发送（子线程）
    port = scene.blockblend_port
    t = threading.Thread(target=_send, args=(payload, port), daemon=True)
    t.start()
    # 短周期再跑一次，把期间产生的新变更吃掉
    delay = max(0.001, scene.blockblend_debounce_ms / 1000.0)
    return delay


def _send(payload, port):
    client = SyncClient(port=port)
    ok = client.post_sync(payload)
    def _update_ui():
        s = bpy.context.scene
        if s is None:
            return
        if ok:
            s.blockblend_status = "已连接"
            s.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        else:
            s.blockblend_status = "未连接"
        return None
    bpy.app.timers.register(_update_ui, first_interval=0)


def sync_now():
    """手动触发一次同步（Operator 调用）。"""
    scene = bpy.context.scene
    if scene is None:
        return
    payload = serialize_scene(scene, scale=scene.blockblend_scale)
    port = scene.blockblend_port
    threading.Thread(target=_send, args=(payload, port), daemon=True).start()


_HANDLER_ATTR = "_blockblend_depsgraph_handler"


def register():
    handler = _on_depsgraph_update
    setattr(bpy.app.handlers, "depsgraph_update_post",
            [h for h in bpy.app.handlers.depsgraph_update_post if getattr(h, "__name__", "") != "_on_depsgraph_update"])
    bpy.app.handlers.depsgraph_update_post.append(handler)
    setattr(bpy.app.handlers, _HANDLER_ATTR, handler)


def unregister():
    handler = getattr(bpy.app.handlers, _HANDLER_ATTR, None)
    if handler is not None:
        try:
            bpy.app.handlers.depsgraph_update_post.remove(handler)
        except ValueError:
            pass
        delattr(bpy.app.handlers, _HANDLER_ATTR)
    global _timer
    if _timer is not None:
        try:
            bpy.app.timers.unregister(_timer)
        except ValueError:
            pass
        _timer = None
```

- [ ] **Step 2: Commit**

```bash
git add blender_addon/watcher.py
git commit -m "feat(blender): add depsgraph watcher with debounce timer"
```

---

### Task 7: UI 面板 ui.py

**Files:**
- Create: `blender_addon/ui.py`

- [ ] **Step 1: 实现 ui.py**

```python
# blender_addon/ui.py
"""N 面板「BlockBlend」。"""
import bpy


class BlockBlendPanel(bpy.types.Panel):
    bl_label = "BlockBlend"
    bl_idname = "VIEW3D_PT_blockblend"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BlockBlend"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        col = layout.column()
        col.prop(scene, "blockblend_enabled")
        col.prop(scene, "blockblend_paused")
        col.prop(scene, "blockblend_port")
        col.prop(scene, "blockblend_scale")
        col.prop(scene, "blockblend_debounce_ms")
        layout.separator()
        box = layout.box()
        box.label(text=f"状态: {scene.blockblend_status}", icon='LINKED')
        if scene.blockblend_last_sync:
            box.label(text=f"上次同步: {scene.blockblend_last_sync}")
        layout.separator()
        layout.operator("blockblend.sync_now", text="立即同步", icon='FILE_REFRESH')


class BlockBlendSyncNowOperator(bpy.types.Operator):
    bl_idname = "blockblend.sync_now"
    bl_label = "立即同步"
    bl_description = "立即向 Blockbench 推送一次完整快照"

    def execute(self, context):
        from . import watcher
        watcher.sync_now()
        return {'FINISHED'}


_classes = (BlockBlendSyncNowOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
```

- [ ] **Step 2: Commit**

```bash
git add blender_addon/ui.py
git commit -m "feat(blender): add N-panel UI and sync-now operator"
```

---

### Task 8: add-on 入口 __init__.py

**Files:**
- Create: `blender_addon/__init__.py`

- [ ] **Step 1: 实现 __init__.py**

```python
# blender_addon/__init__.py
bl_info = {
    "name": "BlockBlend",
    "author": "blockblend",
    "version": (0, 1, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > BlockBlend",
    "description": "实时同步几何到 Blockbench (Bedrock)",
    "category": "Import-Export",
}

from . import props, watcher, ui


def register():
    props.register()
    ui.register()
    watcher.register()


def unregister():
    watcher.unregister()
    ui.unregister()
    props.unregister()
```

- [ ] **Step 2: 打包成 zip**

```bash
cd blender_addon && zip -r ../blockblend_addon.zip . -x '*.pyc' '__pycache__/*' && cd ..
```

- [ ] **Step 3: Commit**

```bash
git add blender_addon/__init__.py
git commit -m "feat(blender): add addon entry point and packaging"
```

---

## Phase 3: Blockbench plugin

### Task 9: 项目脚手架 + 协议类型

**Files:**
- Create: `blockbench_plugin/package.json`
- Create: `blockbench_plugin/tsconfig.json`
- Create: `blockbench_plugin/types.ts`

- [ ] **Step 1: package.json**

```json
{
  "name": "blockblend",
  "version": "0.1.0",
  "description": "BlockBlend: receive live geometry sync from Blender",
  "type": "module",
  "main": "dist/blockblend.js",
  "scripts": {
    "build": "bun build index.ts --outfile dist/blockblend.js --minify",
    "dev": "bun build index.ts --outfile dist/blockblend.js --sourcemap --watch",
    "test": "bun test"
  },
  "devDependencies": {
    "blockbench-types": "^5.0.6",
    "typescript": "^5.9.3",
    "@types/bun": "^1.3.8"
  }
}
```

- [ ] **Step 2: tsconfig.json**

```json
{
  "compilerOptions": {
    "target": "ESNext",
    "module": "ESNext",
    "moduleResolution": "bundler",
    "strict": true,
    "types": ["blockbench-types", "bun"],
    "lib": ["ESNext", "DOM"],
    "skipLibCheck": true,
    "outDir": "dist"
  },
  "include": ["*.ts"]
}
```

- [ ] **Step 3: types.ts**

```typescript
// blockbench_plugin/types.ts
export interface BonePayload {
  id: string;
  name: string;
  parent: string | null;
  pivot: [number, number, number];
  rotation: [number, number, number];
}

export interface CubePayload {
  id: string;
  name: string;
  bone: string;
  origin: [number, number, number];
  size: [number, number, number];
  pivot: [number, number, number];
  rotation: [number, number, number];
  inflate: number;
}

export interface SyncPayload {
  protocol: 'blockblend';
  version: 1;
  source: 'blender';
  scene_id: string;
  scale: number;
  bones: BonePayload[];
  cubes: CubePayload[];
}

export interface BoneDiff {
  added: BonePayload[];
  removed: string[];
  updated: BonePayload[];
}

export interface CubeDiff {
  added: CubePayload[];
  removed: string[];
  updated: CubePayload[];
}

export interface Diff {
  bones: BoneDiff;
  cubes: CubeDiff;
  sceneChanged: boolean;
}
```

- [ ] **Step 4: 安装依赖**

Run: `cd blockbench_plugin && bun install`
Expected: 安装成功，生成 bun.lock

- [ ] **Step 5: Commit**

```bash
git add blockbench_plugin/package.json blockbench_plugin/tsconfig.json blockbench_plugin/types.ts blockbench_plugin/bun.lock
git commit -m "feat(blockbench): scaffold plugin project and protocol types"
```

---

### Task 10: diff.ts（TDD）

**Files:**
- Create: `blockbench_plugin/diff.ts`
- Create: `blockbench_plugin/diff.test.ts`

- [ ] **Step 1: 写失败测试**

```typescript
// blockbench_plugin/diff.test.ts
import { test, expect } from 'bun:test';
import { computeDiff, snapshotIndex } from './diff';
import type { SyncPayload, CubePayload, BonePayload } from './types';

const rootBone: BonePayload = {
  id: 'bb_root', name: 'bb_root', parent: null,
  pivot: [0, 0, 0], rotation: [0, 0, 0],
};

function payload(bones: BonePayload[], cubes: CubePayload[], scene_id = 's1'): SyncPayload {
  return { protocol: 'blockblend', version: 1, source: 'blender', scene_id, scale: 1, bones, cubes };
}

function cube(id: string, over: Partial<CubePayload> = {}): CubePayload {
  return { id, name: id, bone: 'bb_root', origin: [0, 0, 0], size: [1, 1, 1], pivot: [0, 0, 0], rotation: [0, 0, 0], inflate: 0, ...over };
}

test('snapshotIndex maps ids to items', () => {
  const idx = snapshotIndex(payload([rootBone], [cube('a'), cube('b')]));
  expect(idx.cubes.a).toBeDefined();
  expect(idx.cubes.b).toBeDefined();
});

test('empty prev → all added, sceneChanged true', () => {
  const next = payload([rootBone], [cube('a')]);
  const diff = computeDiff(null, next);
  expect(diff.sceneChanged).toBe(true);
  expect(diff.cubes.added).toHaveLength(1);
  expect(diff.bones.added).toHaveLength(1);
});

test('same scene: detect added/removed/updated cube', () => {
  const prev = payload([rootBone], [cube('a'), cube('b')]);
  const next = payload([rootBone], [cube('b', { origin: [1, 1, 1] }), cube('c')]);
  const diff = computeDiff(prev, next);
  expect(diff.cubes.added.map(c => c.id)).toEqual(['c']);
  expect(diff.cubes.removed).toEqual(['a']);
  expect(diff.cubes.updated.map(c => c.id)).toEqual(['b']);
});

test('scene change flips sceneChanged', () => {
  const prev = payload([rootBone], [cube('a')], 'sceneA');
  const next = payload([rootBone], [cube('a')], 'sceneB');
  const diff = computeDiff(prev, next);
  expect(diff.sceneChanged).toBe(true);
});

test('bone parent change detected as updated', () => {
  const bone2: BonePayload = { id: 'x', name: 'x', parent: 'bb_root', pivot: [0, 0, 0], rotation: [0, 0, 0] };
  const prev = payload([rootBone, bone2], []);
  const changed = { ...bone2, parent: null };
  const next = payload([rootBone, changed], []);
  const diff = computeDiff(prev, next);
  expect(diff.bones.updated.map(b => b.id)).toEqual(['x']);
});
```

- [ ] **Step 2: 跑测试，确认失败**

Run: `cd blockbench_plugin && bun test`
Expected: FAIL，模块不存在

- [ ] **Step 3: 实现 diff.ts**

```typescript
// blockbench_plugin/diff.ts
import type { SyncPayload, BonePayload, CubePayload, Diff, BoneDiff, CubeDiff } from './types';

export interface SnapshotIndex {
  scene_id: string;
  bones: Record<string, BonePayload>;
  cubes: Record<string, CubePayload>;
}

function buildIndex(p: SyncPayload): SnapshotIndex {
  const bones: Record<string, BonePayload> = {};
  const cubes: Record<string, CubePayload> = {};
  for (const b of p.bones) bones[b.id] = b;
  for (const c of p.cubes) cubes[c.id] = c;
  return { scene_id: p.scene_id, bones, cubes };
}

export const snapshotIndex = buildIndex;

function boneSig(b: BonePayload): string {
  return [b.name, b.parent ?? '', b.pivot.join(','), b.rotation.join(',')].join('|');
}
function cubeSig(c: CubePayload): string {
  return [c.name, c.bone, c.origin.join(','), c.size.join(','), c.pivot.join(','), c.rotation.join(','), c.inflate].join('|');
}

function diffSet<T extends { id: string }>(
  prevMap: Record<string, T>,
  nextMap: Record<string, T>,
  sig: (x: T) => string,
): { added: T[]; removed: string[]; updated: T[] } {
  const added: T[] = [], updated: T[] = [];
  for (const id in nextMap) {
    if (!(id in prevMap)) added.push(nextMap[id]);
    else if (sig(prevMap[id]) !== sig(nextMap[id])) updated.push(nextMap[id]);
  }
  const removed: string[] = [];
  for (const id in prevMap) if (!(id in nextMap)) removed.push(id);
  return { added, removed, updated };
}

export function computeDiff(prevPayload: SyncPayload | null, next: SyncPayload): Diff {
  if (prevPayload === null || prevPayload.scene_id !== next.scene_id) {
    return {
      sceneChanged: true,
      bones: { added: next.bones, removed: [], updated: [] },
      cubes: { added: next.cubes, removed: [], updated: [] },
    };
  }
  const prev = buildIndex(prevPayload);
  const nextIdx = buildIndex(next);
  return {
    sceneChanged: false,
    bones: diffSet(prev.bones, nextIdx.bones, boneSig),
    cubes: diffSet(prev.cubes, nextIdx.cubes, cubeSig),
  };
}
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `cd blockbench_plugin && bun test`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add blockbench_plugin/diff.ts blockbench_plugin/diff.test.ts
git commit -m "feat(blockbench): add snapshot diff logic with tests"
```

---

### Task 11: server.ts（net TCP + 极简 HTTP）

**Files:**
- Create: `blockbench_plugin/server.ts`

- [ ] **Step 1: 实现 server.ts**

```typescript
// blockbench_plugin/server.ts
/// <reference types="blockbench-types" />
import type { SyncPayload } from './types';

type NetModule = {
  createServer: (cb: (socket: any) => void) => {
    listen: (port: number, host: string, cb?: () => void) => void;
    close: (cb?: () => void) => void;
  };
};

export interface ServerCallbacks {
  onSync: (payload: SyncPayload) => { ok: boolean; error?: string; applied?: { bones: number; cubes: number } };
  onHealth: () => boolean;
}

const OK = 'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n';
const BAD = 'HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n';
const ERR = 'HTTP/1.1 500 Internal Server Error\r\nContent-Type: application/json\r\n';
const NF = 'HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n';

function respond(status: string, json: unknown): string {
  const body = JSON.stringify(json);
  return `${status}Content-Length: ${Buffer.byteLength(body)}\r\nConnection: close\r\n\r\n${body}`;
}

export class BlockBlendServer {
  private server: ReturnType<NetModule['createServer']> | null = null;
  constructor(private net: NetModule, private cb: ServerCallbacks) {}

  start(port: number, host = '127.0.0.1'): Promise<void> {
    return new Promise((resolve, reject) => {
      try {
        this.server = this.net.createServer((socket: any) => this.handle(socket));
        this.server.listen(port, host, () => resolve());
      } catch (e) { reject(e); }
    });
  }

  stop(): Promise<void> {
    return new Promise((resolve) => {
      if (this.server) this.server.close(() => resolve()); else resolve();
    });
  }

  private handle(socket: any) {
    let headerDone = false;
    let headerBuf: Buffer[] = [];
    let bodyBuf: Buffer[] = [];
    let total = 0, expected: number | null = null;
    let method = '', path = '';
    const finish = () => {
      const body = Buffer.concat(bodyBuf).toString('utf-8');
      this.route(socket, method, path, body);
      headerDone = false; headerBuf = []; bodyBuf = []; total = 0; expected = null;
    };
    socket.on('data', (data: Buffer) => {
      if (!headerDone) {
        headerBuf.push(data);
        const head = Buffer.concat(headerBuf).toString('utf-8');
        const si = head.indexOf('\r\n\r\n');
        if (si === -1) return;
        const headerStr = head.slice(0, si);
        const rest = Buffer.concat(headerBuf).subarray(si + 4);
        headerDone = true;
        const lines = headerStr.split('\r\n');
        const first = lines[0].split(' ');
        method = first[0]; path = first[1];
        const cl = lines.find(l => l.toLowerCase().startsWith('content-length:'));
        expected = cl ? parseInt(cl.split(':')[1].trim(), 10) : 0;
        if (rest.length) { bodyBuf.push(rest); total += rest.length; }
      } else {
        bodyBuf.push(data); total += data.length;
      }
      if (expected !== null && total >= expected && expected > 0) finish();
      else if (expected === 0 && (method === 'GET' || method === 'POST')) finish();
    });
    socket.on('error', () => {});
  }

  private route(socket: any, method: string, path: string, body: string) {
    let resp: string;
    if (method === 'GET' && path === '/health') {
      resp = respond(OK, { ok: this.cb.onHealth() });
    } else if (method === 'POST' && path === '/sync') {
      try {
        const p = JSON.parse(body) as SyncPayload;
        if (p.protocol !== 'blockblend' || p.version !== 1) {
          resp = respond(BAD, { ok: false, error: 'protocol mismatch' });
        } else {
          const r = this.cb.onSync(p);
          resp = respond(r.ok ? OK : ERR, r);
        }
      } catch (e: any) {
        resp = respond(ERR, { ok: false, error: String(e?.message ?? e) });
      }
    } else {
      resp = respond(NF, { ok: false, error: 'not found' });
    }
    socket.end(resp, () => socket.destroy());
  }
}
```

- [ ] **Step 2: Commit**

```bash
git add blockbench_plugin/server.ts
git commit -m "feat(blockbench): add minimal HTTP server over net module"
```

---

### Task 12: applier.ts（应用 diff 到 Blockbench）

**Files:**
- Create: `blockbench_plugin/applier.ts`

- [ ] **Step 1: 实现 applier.ts**

```typescript
// blockbench_plugin/applier.ts
/// <reference types="three" />
/// <reference types="blockbench-types" />
import type { SyncPayload, BonePayload, CubePayload, Diff } from './types';
import { computeDiff, snapshotIndex, SnapshotIndex } from './diff';

const ROOT_ID = 'bb_root';

class Applier {
  private index: SnapshotIndex | null = null;
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};

  private ensureBedrock(): boolean {
    if (typeof Format === 'undefined') return false;
    if (Format.id !== 'bedrock') {
      Blockbench.showQuickMessage('BlockBlend: 请切换到 Bedrock 格式', 2500);
      return false;
    }
    return true;
  }

  private clearAll() {
    for (const id in this.cubeNodes) { this.cubeNodes[id]?.remove(); }
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    this.boneNodes = {}; this.cubeNodes = {};
  }

  apply(payload: SyncPayload): { ok: boolean; applied: { bones: number; cubes: number } } {
    if (!this.ensureBedrock()) return { ok: false, applied: { bones: 0, cubes: 0 } };
    const diff = computeDiff(this.lastPayload, payload);
    Undo.initEdit({ outliner: true, elements: Cube.all, selection: true });
    try {
      if (diff.sceneChanged) this.clearAll();
      this.applyBones(payload, diff);
      this.applyCubes(diff);
      this.index = snapshotIndex(payload);
      this.lastPayload = payload;
      Undo.finishEdit('BlockBlend sync');
      Canvas.updateView({ elements: Cube.all, element_aspects: { geometry: true } });
      return { ok: true, applied: { bones: diff.bones.added.length + diff.bones.updated.length, cubes: diff.cubes.added.length + diff.cubes.updated.length } };
    } catch (e) {
      Undo.cancelEdit();
      return { ok: false, applied: { bones: 0, cubes: 0 } };
    }
  }

  private rootGroup(): Group | undefined { return this.boneNodes[ROOT_ID]; }

  private applyBones(payload: SyncPayload, diff: Diff) {
    const byId: Record<string, BonePayload> = {};
    for (const b of payload.bones) byId[b.id] = b;
    for (const id of diff.bones.removed) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
      delete this.boneNodes[id];
    }
    const ordered = this.topoOrder([...diff.bones.added, ...diff.bones.updated], byId);
    for (const b of ordered) {
      if (b.id === ROOT_ID) continue;
      let g = this.boneNodes[b.id];
      if (!g) {
        g = new Group({
          name: b.name,
          origin: [...b.pivot] as [number, number, number],
          rotation: [...b.rotation] as [number, number, number],
        });
        const parent = b.parent ? this.boneNodes[b.parent] : this.rootGroup();
        (g as any).addTo(parent, 0);
        g.init();
        this.boneNodes[b.id] = g;
      } else {
        g.name = b.name;
        g.origin = [...b.pivot] as [number, number, number];
        g.rotation = [...b.rotation] as [number, number, number];
      }
    }
  }

  private topoOrder(bones: BonePayload[], byId: Record<string, BonePayload>): BonePayload[] {
    const visited = new Set<string>();
    const out: BonePayload[] = [];
    const visit = (b: BonePayload) => {
      if (visited.has(b.id)) return;
      visited.add(b.id);
      if (b.parent && byId[b.parent]) visit(byId[b.parent]);
      out.push(b);
    };
    for (const b of bones) visit(b);
    return out;
  }

  private applyCubes(diff: Diff) {
    for (const id of diff.cubes.removed) { this.cubeNodes[id]?.remove(); delete this.cubeNodes[id]; }
    for (const c of diff.cubes.added) this.addCube(c);
    for (const c of diff.cubes.updated) this.updateCube(c);
  }

  private addCube(c: CubePayload) {
    const to: [number, number, number] = [
      c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2],
    ];
    const cube = new Cube({
      name: c.name,
      from: [...c.origin] as [number, number, number],
      to,
      origin: [...c.pivot] as [number, number, number],
      rotation: [...c.rotation] as [number, number, number],
    });
    const parent = this.boneNodes[c.bone] ?? this.rootGroup();
    (cube as any).addTo(parent, 0);
    cube.init();
    this.cubeNodes[c.id] = cube;
  }

  private updateCube(c: CubePayload) {
    const cube = this.cubeNodes[c.id];
    if (!cube) { this.addCube(c); return; }
    cube.name = c.name;
    cube.from = [...c.origin] as [number, number, number];
    cube.to = [c.origin[0] + c.size[0], c.origin[1] + c.size[1], c.origin[2] + c.size[2]];
    cube.origin = [...c.pivot] as [number, number, number];
    cube.rotation = [...c.rotation] as [number, number, number];
    const want = this.boneNodes[c.bone];
    if (want && cube.getParent() !== want) (cube as any).addTo(want, 0);
  }
}

export const applier = new Applier();
```

- [ ] **Step 2: Commit**

```bash
git add blockbench_plugin/applier.ts
git commit -m "feat(blockbench): add diff applier for bones and cubes"
```

---

### Task 13: plugin 入口 index.ts + 构建

**Files:**
- Create: `blockbench_plugin/index.ts`

- [ ] **Step 1: 实现 index.ts**

```typescript
// blockbench_plugin/index.ts
/// <reference types="blockbench-types" />
import { BlockBlendServer } from './server';
import { applier } from './applier';
import type { SyncPayload } from './types';

let server: BlockBlendServer | null = null;

BBPlugin.register('blockblend', {
  title: 'BlockBlend',
  author: 'blockblend',
  description: '接收 Blender 的实时几何同步',
  icon: 'fa-link',
  variant: 'desktop',
  version: '0.1.0',
  onload() {
    // @ts-ignore
    const net = requireNativeModule('net', { … });
    if (!net) {
      Blockbench.showMessageBox({ title: 'BlockBlend', icon: 'error', message: '无法加载 net 模块，仅支持桌面版。' });
      return;
    }
    const port = Number(Settings.get('blockblend_port') ?? 32456);
    server = new BlockBlendServer(net as any, {
      onSync: (p: SyncPayload) => applier.apply(p),
      onHealth: () => true,
    });
    server.start(port).then(() => {
      Blockbench.showQuickMessage(`BlockBlend 监听 :${port}`, 2000);
    }).catch((e) => {
      Blockbench.showMessageBox({ title: 'BlockBlend', icon: 'error', message: `启动失败（端口 ${port} 可能被占用）：${String(e)}` });
    });
  },
  onunload() { server?.stop(); server = null; },
});
```

- [ ] **Step 2: 构建**

Run: `cd blockbench_plugin && bun run build`
Expected: 生成 `dist/blockblend.js`，无类型错误

- [ ] **Step 3: Commit**

```bash
git add blockbench_plugin/index.ts blockbench_plugin/dist/
git commit -m "feat(blockbench): add plugin entry point and build output"
```

---

## Phase 4: 端到端联调

### Task 14: 端到端手动验证

**Files:** （无新文件；记录验证清单）

- [ ] **Step 1: 安装两端**

1. Blender：Edit > Preferences > Add-ons > Install → 选 `blockblend_addon.zip` → 勾选启用。
2. Blockbench：File > Plugins > Load Plugin from File → 选 `blockbench_plugin/dist/blockblend.js`。

- [ ] **Step 2: 准备场景**

1. Blockbench：New > Bedrock（确保 Format.id === 'bedrock'）。
2. Blender：新建场景，Add > Mesh > Cube 若干，Add > Empty > Plain Axes 一个，把某 Cube parent 到 Empty。

- [ ] **Step 3: 开启同步并观察**

1. Blender N 面板 BlockBlend：勾选「启用同步」，端口 32456。
2. 状态应显示「已连接」。
3. 拖动 Blender 中的 Cube → Blockbench 对应 cube 的 from/to 实时变化（防抖 ~80ms）。
4. 增删 Cube → Blockbench 实时增删。
5. 移动 Empty → Blockbench Group pivot 跟随。
6. 重命名 Blender 对象 → cube.name 跟随。

- [ ] **Step 4: 验证决策项**

1. **Undo 合并**：拖动后按 Ctrl+Z，应一次性回退。
2. **立即同步**：点「立即同步」按钮，断连恢复后对齐。
3. **暂停**：勾选「暂停」后拖动，Blockbench 不变化；取消后恢复。

- [ ] **Step 5: 500 cube 压测**

1. Blender 脚本批量生成 500 Cube（`bpy.ops.mesh.primitive_cube_add` 循环）。
2. 开启同步，拖动其中一个，观察延迟（目标 <300ms 体感，UI 不卡死）。
3. 记录卡顿规模，作为后续优化输入。

- [ ] **Step 6: 边界验证**

1. Blockbench 格式切到 Java/Generic → 提示并跳过，不报错。
2. Blockbench 关闭后 Blender 拖动 → 状态「未连接」，不弹窗。
3. parent 循环 → 不崩溃。

- [ ] **Step 7: Commit 验证记录**

```bash
echo "e2e verified on $(date)" > docs/e2e-check.md
git add docs/e2e-check.md
git commit -m "docs: record end-to-end verification"
```

---

## 验收标准（对应 spec 各节）

- Task 1：协议 schema 覆盖 spec §4 全部字段
- Task 2-3：坐标转换覆盖 spec §5（`.xzy`、XZY 欧拉、翻 Y、size/origin）
- Task 4-8：Blender add-on 覆盖 spec §6（depsgraph+防抖、子线程发送、面板、暂停/立即同步）
- Task 9-13：Blockbench plugin 覆盖 spec §7（net server、diff、applier、Undo 合并、格式检查）
- Task 14：端到端覆盖 spec §10 测试策略与 §12 三项决策
