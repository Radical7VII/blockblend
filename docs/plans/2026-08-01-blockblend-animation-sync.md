# 二期动画同步实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 Blender 场景中 Empty 对象的 action/fcurve 动画同步为 Blockbench 的 Animation + Keyframe(协议 version 1→2,新增 `animations` 数组)。

**Architecture:** 采样式导出(mcblend 同款):收集 action 所有 keyframe 帧 → 逐帧 `frame_set` 重采样局部矩阵 → 相对 rest pose 算 delta → 套一期 `[-x,z,y]` 坐标映射。Blockbench 端动画级 diff(指纹变化整条重建),`new Animation` + `getBoneAnimator` + `addKeyframe` 应用。插值映射 LINEAR→linear / CONSTANT→step / BEZIER→catmullrom。

**Tech Stack:** Blender add-on(Python,零第三方依赖)、Blockbench plugin(TypeScript + esbuild)、pytest / node --test、协议 JSON。

**Spec:** `docs/specs/2026-08-01-blockblend-animation-sync.md`(已提交 a5ea8b1)

**项目状态:** HEAD = `0d07b96` + spec 提交 `a5ea8b1`。测试基线:Python 27 + TS 7 全绿。

## ⚠️ 执行状态快照(2026-08-01,会话重启前固话)

> superpowers 技能已全部禁用(omp skills.ignoredSkills),本计划由主会话手动继续执行,无 subagent 框架。

**已完成:**

- Task 1(协议 v2):`82a8c3f`(types/schema/server)+ `dc1a308`(schema 数值约束 + spec 通道必填定稿)。双审查 PASS。
- Task 2(coord):`2ebf38f` + 修复 `6c50510`(注释区间修正/死代码清理/边界测试)。17 用例。双审查 PASS。
- Task 3(serializer):实现已提交 `bf2f573`,pytest 42 passed。**质量审查 = Needs fixes,3 个 Important 未修,spec 审查未收齐(会话中断)**。

**Task 3 待修清单(按质量审查报告,必须修完才能继续):**

1. **[Important] `_collect_action_frames` 的 `or` 兜底吞帧 0 keyframe**:`lo = getattr(scene, "frame_start", None) or 1` 把 `frame_start=0` 当 falsy 换成 1,帧 0 的 keyframe 被静默丢弃(已复现)。改 None 判断:`lo = getattr(scene, "frame_start", None); lo = 1 if lo is None else lo`;`hi ... or 250` 同理。补帧范围钳制测试。
2. **[Important] 非零 rest 的 delta 语义从未被断言**:现有用例 rest 都是 0。加:rest 在 (3,0,0) 动画到 (5,0,0) → delta=[-2,0,0];rotation rest 30°→pose 100° → delta 70°。
3. **[Important] FakeScene 保真度不足**:`_update_obj_matrix` 每帧整体覆写 matrix_world,scale 动画测不了(delta 恒 0),父子动画组合错误。至少让 scale 通道可测(scale→dimensions 联动)。

**Minor(择要):** docstring 声称「通道独立帧集」但实现是帧并集(修注释);`ignored_mesh` 计数被 `_` 丢弃是死值(去掉返回值或进 payload);采样热循环每帧重算 `_find_empty_ancestor`(帧循环外缓存);`serialize_animations` 补返回类型标注 `-> Tuple[List[Dict[str, Any]], int]`。

**Task 3 spec 审查补充(2026-08-01 后台完成,与质量审查合并):**

4. **[中] 无 keyframe 的通道被塞入恒等帧而非空数组**:frames 是全通道并集,实现对每个通道遍历全部 frames → 仅 location 动画时 rotation 输出 [0,0,0]×N、scale 输出 [1,1,1]×N。违反 spec §4.3「某一通道无 keyframe 时为空数组 []」且与示例 scale: [] 冲突。改按通道独立帧集输出(每通道只取该通道有 keyframe 的帧),同时消除 docstring 自相矛盾。
5. **[中] scale 数据源错误**:实现用 `obj.dimensions`(经 cube_size_from_dims),但 Empty.dimensions 恒 (0,0,0)(bound_box 全零,Blender 5.1 实测)→ scale 通道恒 [1,1,1],Empty scale 动画静默丢失。spec §5 表要求「局部 scale」= 从局部矩阵取 scale 分量(mcblend 用 get_local_matrix().to_scale())。改从 `_local_matrix_parts` 的矩阵取 scale,补 scale 动画测试。
6. **[低] length 公式**:实现 `(frames[-1]−first)/fps`(裁剪后最后采样帧),spec 为 `(frame_range[1]−frame_range[0])/fps`。末 keyframe 被 scene.frame_end 裁剪或 frame_range 与 keyframe 不符时偏小。改直接用 action.frame_range。
7. **[低] rest_frame**:实现 `max(first−1, 0)`,spec 为 `max(action 首帧−1, scene.frame_start−1)`。默认 frame_start=1 时等价,可顺手对齐。

**后续任务:** Task 4 diff.ts 动画级 diff → Task 5 applier.ts 动画应用 → Task 6 props/watcher/ui mesh 提示 → Task 7 e2e + 文档 + 真实 Blender 冒烟。每任务仍按 TDD + 双审查(可手动或派 subagent 照做)。

**验证基线:** `.venv/bin/python -m pytest tests/` = 42 passed;`cd blockbench_plugin && node --test --experimental-strip-types *.test.ts` = 7 passed;HEAD = `bf2f573`。

---

## 文件结构

| 文件 | 职责 | 变更 |
|---|---|---|
| `blender_addon/coord.py` | 坐标纯函数 | +`rotation_delta_near`(±360° 就近旋转) |
| `blender_addon/serializer.py` | 场景 → payload | +`serialize_animations`、`_action_of`、`_fcurve_channel`;`serialize_scene` version 2 + animations |
| `blender_addon/props.py` | Scene 属性 | +`blockblend_anim_warning`(mesh 动画忽略提示) |
| `blender_addon/watcher.py` | depsgraph + 防抖 | 序列化后写动画警告 |
| `blender_addon/ui.py` | N 面板 | 状态框显示动画警告 |
| `blockbench_plugin/types.ts` | 协议类型 | version 2 + `KeyframePayload`/`BoneChannel`/`AnimationPayload` |
| `blockbench_plugin/diff.ts` | 快照 diff | +`AnimationDiff`、动画指纹、`computeDiff` 集成 |
| `blockbench_plugin/applier.ts` | 应用 diff | +动画 added/updated/removed、`animNodes` 维护 |
| `blockbench_plugin/server.ts` | HTTP server | version 校验 1→2 |
| `protocol/schema.json` | 协议 schema | version 2 + animations |
| `tests/test_coord.py` | coord 单测 | +`rotation_delta_near` 用例 |
| `tests/test_serializer.py` | serializer 测试 | +fake 动画对象 + 动画序列化用例 |
| `blockbench_plugin/diff.test.ts` | diff 测试 | version 2 + 动画用例 |
| `blockbench_plugin/applier.test.ts` | applier 测试 | version 2 + 动画 mock 用例 |
| `blockbench_plugin/e2e_harness.mjs` | 联调 | 日志带 animations 数 |

---

### Task 1: 协议类型与 schema(types.ts / schema.json / server.ts)

**Files:**
- Modify: `blockbench_plugin/types.ts`
- Modify: `protocol/schema.json`
- Modify: `blockbench_plugin/server.ts:56`(version 校验)
- Test: 现有 `diff.test.ts` / `applier.test.ts` 的 payload helper 需同步 version 2(在 Task 4/5 处理)

- [ ] **Step 1: 更新 types.ts 协议类型**

在 `blockbench_plugin/types.ts` 末尾追加类型定义,并修改 `SyncPayload`:

```ts
export interface KeyframePayload {
  time: number;
  value: [number, number, number];
  interpolation: 'linear' | 'step' | 'catmullrom';
}

export interface BoneChannel {
  rotation: KeyframePayload[];
  position: KeyframePayload[];
  scale: KeyframePayload[];
}

export interface AnimationPayload {
  id: string;
  name: string;
  length: number;
  loop: 'loop' | 'once';
  fps: number;
  bones: Record<string, BoneChannel>;
}

export interface SyncPayload {
  protocol: 'blockblend';
  version: 2;
  source: 'blender';
  scene_id: string;
  scale: number;
  bones: BonePayload[];
  cubes: CubePayload[];
  animations: AnimationPayload[];
}
```

- [ ] **Step 2: 更新 schema.json**

`protocol/schema.json`:
- `version` 的 `"const": 1` → `"const": 2`
- `required` 数组加 `"animations"`
- `properties` 加 `"animations"` 定义:

```json
"animations": {
  "type": "array",
  "items": {
    "type": "object",
    "required": ["id", "name", "length", "loop", "fps", "bones"],
    "properties": {
      "id": { "type": "string" },
      "name": { "type": "string" },
      "length": { "type": "number" },
      "loop": { "enum": ["loop", "once"] },
      "fps": { "type": "number" },
      "bones": {
        "type": "object",
        "additionalProperties": {
          "type": "object",
          "properties": {
            "rotation": { "type": "array", "items": { "$ref": "#/$defs/keyframe" } },
            "position": { "type": "array", "items": { "$ref": "#/$defs/keyframe" } },
            "scale": { "type": "array", "items": { "$ref": "#/$defs/keyframe" } }
          }
        }
      }
    }
  }
},
"$defs": {
  "keyframe": {
    "type": "object",
    "required": ["time", "value", "interpolation"],
    "properties": {
      "time": { "type": "number" },
      "value": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
      "interpolation": { "enum": ["linear", "step", "catmullrom"] }
    }
  }
}
```

- [ ] **Step 3: 更新 server.ts version 校验**

`blockbench_plugin/server.ts:56`:

```ts
if (p.protocol !== 'blockblend' || p.version !== 2) {
```

- [ ] **Step 4: 构建 + 验证 TS 类型通过**

Run: `cd blockbench_plugin && node build.mjs`
Expected: esbuild 构建成功(类型错误会在此暴露,如 SyncPayload 缺 animations 字段的引用处)

- [ ] **Step 5: Commit**

```bash
git add blockbench_plugin/types.ts protocol/schema.json blockbench_plugin/server.ts
git commit -m "feat(protocol): 协议 v2 — SyncPayload 增加 animations 数组与 keyframe 类型"
```

---

### Task 2: coord.py — rotation_delta_near 纯函数

**Files:**
- Modify: `blender_addon/coord.py`
- Test: `tests/test_coord.py`

- [ ] **Step 1: 写失败测试**

在 `tests/test_coord.py` 末尾追加:

```python
def test_rotation_delta_near_wraps_360():
    """pose 350°、rest 10° → delta 应 -20°(就近),不是 340°。"""
    from blender_addon.coord import rotation_delta_near
    d = rotation_delta_near((350.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0] - (-20.0)) < 1e-6


def test_rotation_delta_near_simple():
    """pose 45°、rest 10° → delta 35°。"""
    from blender_addon.coord import rotation_delta_near
    d = rotation_delta_near((45.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0] - 35.0) < 1e-6


def test_rotation_delta_near_no_wrap_needed():
    """负向小角度无需缠绕。"""
    from blender_addon.coord import rotation_delta_near
    d = rotation_delta_near((-5.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert abs(d[0] - (-5.0)) < 1e-6


def test_rotation_delta_near_multi_axis():
    """多轴各自就近。"""
    from blender_addon.coord import rotation_delta_near
    d = rotation_delta_near((350.0, 190.0, 0.0), (0.0, 0.0, 0.0))
    assert abs(d[0] - (-10.0)) < 1e-6
    assert abs(d[1] - (-170.0)) < 1e-6
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_coord.py -v`
Expected: FAIL with `ImportError: cannot import name 'rotation_delta_near'`

- [ ] **Step 3: 实现**

在 `blender_addon/coord.py` 末尾(兼容别名之前)追加:

```python
def rotation_delta_near(pose_deg: Vec3, rest_deg: Vec3) -> List[float]:
    """动画 keyframe 旋转相对 rest pose 的差值(度),就近消除 ±360° 缠绕。

    mcblend pick_closest_rotation 的简化版:对每个轴,d = pose − rest,
    把 d 规范到 (−180, 180] 区间(加减 360 取绝对值最小表示)。
    不做 mcblend 的 180° 翻转候选(欧拉奇异性缓解,二期不做)。

    输入为已套 [-x,z,y] 映射、已转度数的 BB 空间旋转。
    """
    out: List[float] = []
    for i in range(3):
        d = float(pose_deg[i]) - float(rest_deg[i])
        # 规范到 (-180, 180]
        d = (d + 180.0) % 360.0
        if d < 0:
            d += 360.0
        d -= 180.0
        if abs(d) < 1e-9:
            d = 0.0
        out.append(d)
    return out
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/test_coord.py -v`
Expected: PASS(10 + 4 = 14 用例)

- [ ] **Step 5: Commit**

```bash
git add blender_addon/coord.py tests/test_coord.py
git commit -m "feat(coord): rotation_delta_near — 动画旋转就近消除 ±360° 缠绕"
```

---

### Task 3: serializer.py — serialize_animations + version 2

**Files:**
- Modify: `blender_addon/serializer.py`
- Test: `tests/test_serializer.py`

- [ ] **Step 1: 写失败测试 — fake 动画对象**

在 `tests/test_serializer.py` 的 `FakeObj` 之后追加 fake 动画类(放在文件靠前,供后续用例复用):

```python
class FakeKeyframePoint:
    def __init__(self, frame, value, interpolation='LINEAR'):
        self.co = (frame, value)
        self.interpolation = interpolation


class FakeFCurve:
    def __init__(self, data_path, keyframes):
        self.data_path = data_path
        self.keyframe_points = keyframes


class FakeAction:
    def __init__(self, name, fcurves, frame_range=(1, 40), use_cyclic=False):
        self.name = name
        self.fcurves = fcurves
        self.frame_range = frame_range
        self.use_cyclic = use_cyclic


class FakeAnimationData:
    def __init__(self, action):
        self.action = action


class FakeScene:
    """模拟 bpy 场景:objects + frame_set 驱动 fake 对象 matrix_world。

    简化:frame_set 时按 fcurve 线性插值更新每个有 action 对象的矩阵。
    仅支持单轴旋转测试(与 FakeMatrix.to_euler 限制一致)。
    """

    def __init__(self, objects, name='x', fps=24, frame_start=1, frame_end=40):
        self.objects = objects
        self.name = name
        self.render = type('R', (), {'fps': fps})()
        self.frame_start = frame_start
        self.frame_end = frame_end
        self.frame_current = 1

    def frame_set(self, frame, subframe=0.0):
        self.frame_current = float(frame) + float(subframe)
        for obj in self.objects:
            self._update_obj_matrix(obj)

    def _fcurve_value(self, fcurve, frame):
        pts = sorted(fcurve.keyframe_points, key=lambda p: p.co[0])
        if not pts:
            return None
        if frame <= pts[0].co[0]:
            return pts[0].co[1]
        if frame >= pts[-1].co[0]:
            return pts[-1].co[1]
        for a, b in zip(pts, pts[1:]):
            if a.co[0] <= frame <= b.co[0]:
                span = b.co[0] - a.co[0]
                t = 0.0 if span == 0 else (frame - a.co[0]) / span
                return a.co[1] + t * (b.co[1] - a.co[1])
        return pts[-1].co[1]

    def _update_obj_matrix(self, obj):
        ad = getattr(obj, 'animation_data', None)
        if ad is None or ad.action is None:
            return
        frame = self.frame_current
        loc = [0.0, 0.0, 0.0]
        rot = [0.0, 0.0, 0.0]
        scl = [1.0, 1.0, 1.0]
        for fc in ad.action.fcurves:
            v = self._fcurve_value(fc, frame)
            if v is None:
                continue
            if fc.data_path == 'location':
                loc[fc.array_index] = v
            elif fc.data_path == 'rotation_euler':
                rot[fc.array_index] = v
            elif fc.data_path == 'scale':
                scl[fc.array_index] = v
        obj.matrix_world = FakeMatrix(
            tuple(loc), eul_xyz=tuple(rot))
```

注意 `FakeFCurve` 需要 `array_index` 属性——在上面 `_update_obj_matrix` 用到 `fc.array_index`,在 `FakeFCurve.__init__` 里追加 `self.array_index = 0` 并由调用方覆盖,或改为构造参数。改为:

```python
class FakeFCurve:
    def __init__(self, data_path, keyframes, array_index=0):
        self.data_path = data_path
        self.keyframe_points = keyframes
        self.array_index = array_index
```

- [ ] **Step 2: 写失败测试 — 动画序列化用例**

在 `tests/test_serializer.py` 末尾追加:

```python
def _fcurve(data_path, kfs, axis=0):
    """kfs: (frame, value) 或 (frame, value, interpolation) 元组列表。"""
    pts = []
    for t in kfs:
        if len(t) == 3:
            pts.append(FakeKeyframePoint(t[0], t[1], t[2]))
        else:
            pts.append(FakeKeyframePoint(t[0], t[1]))
    return FakeFCurve(data_path, pts, axis)


def test_no_animation_means_empty_animations():
    scene = FakeScene([FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["version"] == 2
    assert payload["animations"] == []


def test_empty_action_single_keyframe_rest_delta_zero():
    """单个 keyframe 且值=rest → 通道一个 keyframe,delta 全 0。"""
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Walk", [_fcurve('location', [(1, 0.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["animations"]) == 1
    anim = payload["animations"][0]
    assert anim["id"] == "Walk" and anim["name"] == "Walk"
    assert anim["loop"] == "once"
    assert anim["fps"] == 24
    ch = anim["bones"]["uE"]["position"]
    assert len(ch) == 1
    assert ch[0]["time"] == 0.0
    assert ch[0]["value"] == [0.0, 0.0, 0.0]
    assert ch[0]["interpolation"] == "linear"


def test_position_animation_delta_and_axis_mapping():
    """位置动画:帧 1 静止 (0,0,0),帧 10 在 Blender +X 方向 2 米。

    rest 在帧 1 之前(帧 0)。帧 10 的局部位置 (2,0,0) → BB [-2, 0, 0] × scale 1。
    delta = pose − rest = [-2, 0, 0]。
    """
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Move", [_fcurve('location', [(1, 0.0), (10, 2.0)], axis=0),
                 _fcurve('location', [(1, 0.0)], axis=1),
                 _fcurve('location', [(1, 0.0)], axis=2)]))
    scene = FakeScene([e], fps=24)
    payload = serialize_scene(scene, scale=1.0)
    anim = payload["animations"][0]
    ch = anim["bones"]["uE"]["position"]
    assert len(ch) == 2
    # time = (frame − 首帧 1)/fps
    assert abs(ch[1]["time"] - 9.0 / 24.0) < 1e-6
    # 帧 10 位置 (2,0,0) → [-x, z, y] → [-2, 0, 0];rest 为 0
    assert abs(ch[1]["value"][0] - (-2.0)) < 1e-6
    assert abs(ch[1]["value"][1]) < 1e-6
    assert abs(ch[1]["value"][2]) < 1e-6
    # 帧 1(keyframe 帧)也输出,值为 rest delta = 0
    assert abs(ch[0]["value"][0]) < 1e-9


def test_rotation_animation_bezier_maps_to_catmullrom():
    """BEZIER 插值 → catmullrom;旋转经 [-x,z,y] 映射与 rest delta。"""
    import math
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Spin", [_fcurve('rotation_euler', [(1, 0.0, 'BEZIER')], axis=0),
                 _fcurve('rotation_euler', [(1, 0.0, 'BEZIER')], axis=1),
                 _fcurve('rotation_euler', [(1, 0.0, 'BEZIER'),
                                            (20, math.radians(90.0), 'BEZIER')], axis=2)],
        frame_range=(1, 20)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    anim = payload["animations"][0]
    ch = anim["bones"]["uE"]["rotation"]
    # 采样帧 = {1, 20}(该通道 keyframe 帧);插值取各帧 BEZIER → catmullrom
    assert len(ch) == 2
    assert ch[0]["interpolation"] == "catmullrom"
    assert ch[1]["interpolation"] == "catmullrom"
    # 帧 20 旋转 90°(绕 Blender Z)→ BB [-0, +90, 0](Z→Y 映射,翻 X 无影响)
    assert abs(ch[1]["value"][1] - 90.0) < 1e-6


def test_constant_interpolation_maps_to_step():
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Teleport",
        [_fcurve('location', [(1, 0.0, 'LINEAR'), (8, 1.0, 'CONSTANT')], axis=0),
         _fcurve('location', [(1, 0.0)], axis=1),
         _fcurve('location', [(1, 0.0)], axis=2)],
        frame_range=(1, 8)))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    ch = payload["animations"][0]["bones"]["uE"]["position"]
    # position 通道采样帧 = {1, 8};帧 8 是 CONSTANT → step,帧 1 是 LINEAR → linear
    assert len(ch) == 2
    assert ch[0]["interpolation"] == "linear"
    assert ch[1]["interpolation"] == "step"


def test_shared_action_merges_into_one_animation():
    """两个 Empty 共享同一 action → 一个 animation,bones 两个通道。"""
    a = FakeObj("A", "uA", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    b = FakeObj("B", "uB", 'EMPTY', FakeMatrix((5.0, 0.0, 0.0)))
    act = FakeAction("Shared", [_fcurve('location', [(1, 0.0), (10, 1.0)], axis=0),
                                _fcurve('location', [(1, 0.0)], axis=1),
                                _fcurve('location', [(1, 0.0)], axis=2)])
    a.animation_data = FakeAnimationData(act)
    b.animation_data = FakeAnimationData(act)
    scene = FakeScene([a, b])
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["animations"]) == 1
    bones = payload["animations"][0]["bones"]
    assert "uA" in bones and "uB" in bones


def test_mesh_action_ignored_with_count():
    """mesh 有 action → 忽略,不计入 animations,返回提示计数。"""
    m = FakeObj("M", "uM", 'MESH', FakeMatrix((0.0, 0.0, 0.0)))
    m.animation_data = FakeAnimationData(FakeAction(
        "MeshAnim", [_fcurve('location', [(1, 0.0)], axis=0)]))
    scene = FakeScene([m])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["animations"] == []


def test_loop_mapping_use_cyclic():
    e = FakeObj("E", "uE", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    e.animation_data = FakeAnimationData(FakeAction(
        "Loop", [_fcurve('location', [(1, 0.0)], axis=0)], use_cyclic=True))
    scene = FakeScene([e])
    payload = serialize_scene(scene, scale=1.0)
    assert payload["animations"][0]["loop"] == "loop"
```

- [ ] **Step 3: 运行确认失败**

Run: `.venv/bin/python -m pytest tests/test_serializer.py -v`
Expected: FAIL — `serialize_scene` 尚无 `animations` 字段(部分用例报 `KeyError: 'animations'`)

- [ ] **Step 4: 实现 serialize_animations**

在 `blender_addon/serializer.py` 中,`_obj_id` 之前追加 helper,文件末尾追加主函数:

```python
def _action_of(obj: Any):
    """对象的活动 action;无 animation_data 或无 action 时返回 None。"""
    ad = getattr(obj, "animation_data", None)
    if ad is None:
        return None
    return getattr(ad, "action", None)


def _fcurve_channel(fcurve: Any) -> str:
    """fcurve.data_path → 通道名('rotation'/'position'/'scale')或 ''(忽略)。"""
    dp = getattr(fcurve, "data_path", "")
    if dp == "location":
        return "position"
    if dp == "rotation_euler":
        return "rotation"
    if dp == "scale":
        return "scale"
    return ""


def _collect_action_frames(action: Any, scene: Any) -> List[float]:
    """action 全部 keyframe 帧号并集(限制在 scene.frame range 内),去重排序。"""
    frames: set = set()
    for fc in getattr(action, "fcurves", []):
        if not _fcurve_channel(fc):
            continue
        for kp in getattr(fc, "keyframe_points", []):
            f = float(kp.co[0])
            frames.add(f)
    lo = getattr(scene, "frame_start", None) or 1
    hi = getattr(scene, "frame_end", None) or 250
    return sorted(f for f in frames if lo <= f <= hi)


def _frame_interpolation(action: Any, channel: str, frame: float) -> str:
    """该通道在指定帧的 keyframe 插值映射;无匹配 keyframe 时默认 linear。

    LINEAR→linear, CONSTANT→step, 其余(BEZIER 等)→catmullrom。
    """
    for fc in getattr(action, "fcurves", []):
        if _fcurve_channel(fc) != channel:
            continue
        for kp in getattr(fc, "keyframe_points", []):
            if abs(float(kp.co[0]) - frame) < 1e-9:
                interp = getattr(kp, "interpolation", "LINEAR")
                if interp == "CONSTANT":
                    return "step"
                if interp == "LINEAR":
                    return "linear"
                return "catmullrom"
    return "linear"


def serialize_animations(scene: Any, scale: float = 16.0):
    """序列化场景中 Empty 的动画为 animations 数组。

    采样式导出(mcblend 同款):
    1. 按 action 名分组(共享 action 合并为一个 animation)。
    2. rest pose:frame_set(首帧−1)采样每个 Empty 的局部变换(动画开始前静止)。
    3. 逐 keyframe 帧 frame_set 重采样,相对 rest 算 delta,套 [-x,z,y] 映射。
    4. 通道独立帧集:每个通道只输出该通道有 keyframe 的帧。

    返回 (animations_list, ignored_mesh_count)。
    """
    objects = getattr(scene, "objects", [])
    fps = float(getattr(getattr(scene, "render", None), "fps", 24) or 24)

    # 按 action 名分组:action -> [(obj, bone_id), ...]
    by_action: Dict[str, List] = {}
    ignored_mesh = 0
    for obj in objects:
        action = _action_of(obj)
        if action is None:
            continue
        otype = getattr(obj, "type", None)
        if otype != 'EMPTY':
            if otype == 'MESH':
                ignored_mesh += 1
            continue
        by_action.setdefault(action.name, []).append((obj, _obj_id(obj)))

    if not by_action:
        return [], ignored_mesh

    animations: List[Dict[str, Any]] = []
    original_frame = getattr(scene, "frame_current", 1)
    try:
        for action_name, entries in by_action.items():
            action = _action_of(entries[0][0])
            if action is None:
                continue
            frames = _collect_action_frames(action, scene)
            if not frames:
                continue
            frame_range = getattr(action, "frame_range", None)
            first = float(frame_range[0]) if frame_range else frames[0]
            rest_frame = max(first - 1, 0)

            # rest pose:每个 Empty 的 (pivot, rot, size)
            scene.frame_set(rest_frame)
            rest: Dict[str, tuple] = {}
            for obj, bid in entries:
                ancestor = _find_empty_ancestor(obj)
                t, e, d = _local_matrix_parts(obj, ancestor)
                rest[bid] = (
                    coord.pivot_from_translation(t, scale),
                    coord.rotation_from_xzy_euler(e),
                    coord.cube_size_from_dims(d, scale),
                )

            # 逐帧采样,按 bid 索引缓存(共享 action 多对象互不覆盖)
            per_bone: Dict[str, Dict[str, Dict[float, list]]] = {}
            for _, bid in entries:
                per_bone[bid] = {"rotation": {}, "position": {}, "scale": {}}
            for f in frames:
                scene.frame_set(f)
                for obj, bid in entries:
                    ancestor = _find_empty_ancestor(obj)
                    t, e, d = _local_matrix_parts(obj, ancestor)
                    pivot = coord.pivot_from_translation(t, scale)
                    rot = coord.rotation_from_xzy_euler(e)
                    size = coord.cube_size_from_dims(d, scale)
                    rp, rr, rs = rest[bid]
                    per_bone[bid]["rotation"][f] = coord.rotation_delta_near(rot, rr)
                    per_bone[bid]["position"][f] = [pivot[i] - rp[i] for i in range(3)]
                    per_bone[bid]["scale"][f] = [
                        size[i] / rs[i] if rs[i] else 1.0 for i in range(3)]

            bones_out: Dict[str, Dict[str, list]] = {}
            for obj, bid in entries:
                chans: Dict[str, list] = {"rotation": [], "position": [], "scale": []}
                for channel in ("rotation", "position", "scale"):
                    for f in frames:
                        interp = _frame_interpolation(action, channel, f)
                        val = per_bone[bid][channel][f]
                        chans[channel].append({
                            "time": round((f - first) / fps, 4),
                            "value": [round(v, 4) for v in val],
                            "interpolation": interp,
                        })
                bones_out[bid] = chans

            use_cyclic = bool(getattr(action, "use_cyclic", False))
            animations.append({
                "id": action_name,
                "name": action_name,
                "length": round((frames[-1] - first) / fps, 4),
                "loop": "loop" if use_cyclic else "once",
                "fps": fps,
                "bones": bones_out,
            })
    finally:
        scene.frame_set(original_frame)

    return animations, ignored_mesh
```

- [ ] **Step 5: serialize_scene 接入 animations 与 version 2**

修改 `serialize_scene` 的 return:

```python
    animations, _ = serialize_animations(scene, scale)
    return {
        "protocol": "blockblend",
        "version": 2,
        "source": "blender",
        "scene_id": scene_name,
        "scale": float(scale),
        "bones": bones,
        "cubes": cubes,
        "animations": animations,
    }
```

同时 `serialize_scene` 需兼容 dict 场景(现有测试用 `{"objects": [...]}`):dict 没有 `frame_set`。在 `serialize_animations` 开头对 dict 场景直接短路:

```python
    if isinstance(scene, dict):
        return [], 0
```

放在 `objects = getattr(scene, "objects", [])` 之前。

- [ ] **Step 6: 更新现有测试的 version 断言**

`tests/test_serializer.py` 的 `test_empty_scene_has_only_root_bone` 断言 `payload["version"] == 1`,需改为 2:

```python
    assert payload["version"] == 2
```

- [ ] **Step 7: 运行确认通过**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: 27 + 4(coord) + 8(serializer) = 39 用例全部 PASS(dict 场景短路后 animations 恒为 [])

- [ ] **Step 8: Commit**

```bash
git add blender_addon/serializer.py tests/test_serializer.py
git commit -m "feat(serializer): serialize_animations — 采样式导出 + rest pose delta + 协议 v2"
```

---

### Task 4: diff.ts — 动画级 diff

**Files:**
- Modify: `blockbench_plugin/diff.ts`
- Test: `blockbench_plugin/diff.test.ts`

- [ ] **Step 1: 写失败测试**

`blockbench_plugin/diff.test.ts`:
- payload helper 的 `version: 1` → `version: 2`,并补 `animations: []`
- 末尾追加动画用例:

```ts
import type { AnimationPayload, BoneChannel } from './types.ts';

function animation(id: string, over: Partial<AnimationPayload> = {}): AnimationPayload {
  return {
    id, name: id, length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } },
    ...over,
  };
}

test('animations added when new', () => {
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk')];
  const diff = computeDiff(null, next);
  assert.equal(diff.animations.added.length, 1);
  assert.equal(diff.animations.removed.length, 0);
  assert.equal(diff.animations.updated.length, 0);
});

test('animations removed', () => {
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk')];
  const next = payload([rootBone], [], 's1');
  next.animations = [];
  const diff = computeDiff(prev, next);
  assert.equal(diff.animations.removed.length, 1);
  assert.equal(diff.animations.added.length, 0);
});

test('animation keyframe change detected as updated', () => {
  const ch: BoneChannel = {
    rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
    position: [], scale: [],
  };
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk', { bones: { bb_root: ch } })];
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk', {
    bones: { bb_root: { ...ch, rotation: [{ time: 0.5, value: [1, 0, 0], interpolation: 'step' }] } },
  })];
  const diff = computeDiff(prev, next);
  assert.deepEqual(diff.animations.updated.map(a => a.id), ['Walk']);
});

test('identical animations not updated', () => {
  const prev = payload([rootBone], [], 's1');
  prev.animations = [animation('Walk')];
  const next = payload([rootBone], [], 's1');
  next.animations = [animation('Walk')];
  const diff = computeDiff(prev, next);
  assert.equal(diff.animations.updated.length, 0);
});

test('scene change marks animations all added', () => {
  const next = payload([rootBone], [], 'sceneB');
  next.animations = [animation('Walk')];
  const diff = computeDiff(null, next);
  assert.equal(diff.sceneChanged, true);
  assert.equal(diff.animations.added.length, 1);
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd blockbench_plugin && node --test --experimental-strip-types diff.test.ts`
Expected: FAIL — `diff.animations` undefined(类型层面 `Diff` 无 `animations` 字段,`computeDiff` 未返回)

- [ ] **Step 3: 实现动画 diff**

`blockbench_plugin/diff.ts`:

```ts
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, Diff } from './types.js';

export interface AnimationDiff {
  added: AnimationPayload[];
  removed: string[];
  updated: AnimationPayload[];
}

// Diff 接口扩展(types 里 Diff 一并更新)
```

`Diff` 接口在 `types.ts` 中定义,需加字段。在 `types.ts` 末尾:

```ts
export interface AnimationDiff {
  added: AnimationPayload[];
  removed: string[];
  updated: AnimationPayload[];
}

export interface Diff {
  bones: BoneDiff;
  cubes: CubeDiff;
  animations: AnimationDiff;
  sceneChanged: boolean;
}
```

`diff.ts` 实现:

```ts
export function animationSig(a: AnimationPayload): string {
  return JSON.stringify(a);
}

export function computeDiff(prevPayload: SyncPayload | null, next: SyncPayload): Diff {
  if (prevPayload === null || prevPayload.scene_id !== next.scene_id) {
    return {
      sceneChanged: true,
      bones: { added: next.bones, removed: [], updated: [] },
      cubes: { added: next.cubes, removed: [], updated: [] },
      animations: { added: next.animations ?? [], removed: [], updated: [] },
    };
  }
  const prev = snapshotIndex(prevPayload);
  const nextIdx = snapshotIndex(next);
  const prevAnims: Record<string, AnimationPayload> = {};
  for (const a of prevPayload.animations ?? []) prevAnims[a.id] = a;
  const nextAnims: Record<string, AnimationPayload> = {};
  for (const a of next.animations ?? []) nextAnims[a.id] = a;
  const anims = diffSet(prevAnims, nextAnims, animationSig);
  return {
    sceneChanged: false,
    bones: diffSet(prev.bones, nextIdx.bones, boneSig),
    cubes: diffSet(prev.cubes, nextIdx.cubes, cubeSig),
    animations: anims,
  };
}
```

`diffSet<T extends { id: string }>` 已泛型,`AnimationPayload` 有 `id`,直接复用。注意 `diffSet` 的 `sig` 参数用 `animationSig`。

- [ ] **Step 4: 运行确认通过**

Run: `cd blockbench_plugin && node --test --experimental-strip-types diff.test.ts`
Expected: PASS(7 + 5 = 12 用例)

- [ ] **Step 5: Commit**

```bash
git add blockbench_plugin/diff.ts blockbench_plugin/types.ts blockbench_plugin/diff.test.ts
git commit -m "feat(diff): 动画级 diff — 指纹变化整条重建,场景切换全量 added"
```

---

### Task 5: applier.ts — 动画应用

**Files:**
- Modify: `blockbench_plugin/applier.ts`
- Test: `blockbench_plugin/applier.test.ts`

- [ ] **Step 1: 写失败测试 — 动画 mock**

`blockbench_plugin/applier.test.ts` 追加(文件顶部 mock 区补 Animation/BoneAnimator):

```ts
// 动画 mock:Animation/BoneAnimator/Keyframe
const animations = new Map();
let animSeq = 0;

class MockBoneAnimator {
  constructor(animation, name) {
    this.animation = animation;
    this.name = name;
    this.keyframes = [];
  }
  addKeyframe(data) {
    this.keyframes.push(data);
    return this;
  }
}

class MockAnimation {
  constructor(opts) {
    this.uuid = `anim_${++animSeq}`;
    this.name = opts.name;
    this.length = opts.length;
    this.loop = opts.loop;
    this.animators = {};
    animations.set(this.uuid, this);
  }
  add() { return this; }
  extend(data) { Object.assign(this, data); return this; }
  getBoneAnimator(node) {
    if (!node) return null;
    if (!this.animators[node.uuid]) {
      this.animators[node.uuid] = new MockBoneAnimator(this, node.name);
    }
    return this.animators[node.uuid];
  }
  removeAnimator(uuid) { delete this.animators[uuid]; }
  remove() { animations.delete(this.uuid); }
}

globalThis.Animation = MockAnimation;

// 清理:每次测试前重置
function resetAnimMocks() { animations.clear(); animSeq = 0; }
```

注意 mock 的 `getBoneAnimator(node)` 用 `node.uuid` 索引——MockGroup 已有 `uuid`。`removeAnimator` 的参数是 animator 的 uuid,我们 mock 里用 group uuid 近似。

追加用例(文件末尾):

```ts
test('动画 added 创建 Animation 与 keyframes', () => {
  resetAnimMocks();
  const p = cubeAt(0);
  p.version = 2;
  p.animations = [{
    id: 'Walk', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: {
      bb_root: {
        rotation: [{ time: 0, value: [0, 0, 0], interpolation: 'linear' }],
        position: [{ time: 0.5, value: [1, 0, 0], interpolation: 'step' }],
        scale: [],
      },
    },
  }];
  applier.apply(p);
  assert.equal(animations.size, 1);
  const anim = [...animations.values()][0];
  assert.equal(anim.name, 'Walk');
  // bb_root 无 Group 节点 → getBoneAnimator(undefined) → null → 跳过(不报错)
});

test('动画引用已存在 bone 时创建 animator 与 keyframe', () => {
  resetAnimMocks();
  // 先建一个 bone 为 bb_root 之外的 Empty(需要 Group 存在)
  const p = cubeAt(0);
  p.version = 2;
  p.bones = [
    { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
    { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
  ];
  p.animations = [{
    id: 'Swing', name: 'Swing', length: 1, loop: 'loop', fps: 24,
    bones: {
      uE: {
        rotation: [{ time: 0, value: [0, 45, 0], interpolation: 'linear' }],
        position: [], scale: [],
      },
    },
  }];
  applier.apply(p);
  const anim = [...animations.values()][0];
  const animator = Object.values(anim.animators)[0];
  assert.ok(animator, 'bone uE 应创建 animator');
  assert.equal(animator.keyframes.length, 1);
  assert.equal(animator.keyframes[0].channel, 'rotation');
  assert.equal(animator.keyframes[0].data_points[0].y, 45);
});

test('动画 updated 重建 keyframes 不新建 Animation', () => {
  resetAnimMocks();
  const mk = (val) => ({
    protocol: 'blockblend', version: 2, source: 'blender', scene_id: 's1', scale: 1,
    bones: [
      { id: 'bb_root', name: 'bb_root', parent: null, pivot: [0,0,0], rotation: [0,0,0] },
      { id: 'uE', name: 'Arm', parent: 'bb_root', pivot: [0,8,0], rotation: [0,0,0] },
    ],
    cubes: [],
    animations: [{
      id: 'Swing', name: 'Swing', length: 1, loop: 'loop', fps: 24,
      bones: { uE: { rotation: [{ time: 0, value: [0, val, 0], interpolation: 'linear' }], position: [], scale: [] } },
    }],
  });
  applier.apply(mk(45));
  applier.apply(mk(90));
  assert.equal(animations.size, 1, 'updated 不应新建 Animation');
  const anim = [...animations.values()][0];
  const animator = Object.values(anim.animators)[0];
  assert.equal(animator.keyframes[0].data_points[0].y, 90, 'keyframe 值应更新');
});

test('动画 removed 删除 Animation', () => {
  resetAnimMocks();
  const p1 = cubeAt(0);
  p1.version = 2;
  p1.animations = [{ id: 'Walk', name: 'Walk', length: 1, loop: 'once', fps: 24,
    bones: { bb_root: { rotation: [], position: [], scale: [] } } }];
  applier.apply(p1);
  assert.equal(animations.size, 1);
  const p2 = cubeAt(0);
  p2.version = 2;
  p2.animations = [];
  applier.apply(p2);
  assert.equal(animations.size, 0, 'removed 应删除 Animation');
});
```

- [ ] **Step 2: 运行确认失败**

Run: `cd blockbench_plugin && node --test --experimental-strip-types applier.test.ts`
Expected: FAIL — `applier.apply` 尚未处理 animations(payload 多字段无影响,但动画未创建,断言失败)

- [ ] **Step 3: 实现动画应用**

`blockbench_plugin/applier.ts`:

```ts
import type { SyncPayload, BonePayload, CubePayload, AnimationPayload, KeyframePayload, Diff } from './types.ts';

class Applier {
  private lastPayload: SyncPayload | null = null;
  private boneNodes: Record<string, Group> = {};
  private cubeNodes: Record<string, Cube> = {};
  private animNodes: Record<string, Animation> = {};
  private animWarnings: string[] = [];
```

`apply()` 内,`applyCubes` 之后插入 `applyAnimations(diff)`:

```ts
      if (diff.sceneChanged) this.clearAll();
      this.applyBones(payload, diff);
      this.applyCubes(diff);
      this.applyAnimations(diff);
      this.lastPayload = payload;
```

新增方法:

```ts
  private applyAnimations(diff: Diff) {
    for (const id of diff.animations.removed) {
      this.animNodes[id]?.remove(false, false);
      delete this.animNodes[id];
    }
    for (const a of diff.animations.added) this.addAnimation(a);
    for (const a of diff.animations.updated) this.updateAnimation(a);
  }

  private addAnimation(a: AnimationPayload) {
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop });
    this.animNodes[a.id] = anim;
    this.fillAnimation(anim, a);
  }

  private updateAnimation(a: AnimationPayload) {
    const anim = this.animNodes[a.id];
    if (!anim) { this.addAnimation(a); return; }
    // 重建:清空 animators 后按新数据填充(保持同一 Animation 对象)
    for (const uuid of Object.keys(anim.animators)) anim.removeAnimator(uuid);
    anim.extend({ name: a.name, length: a.length, loop: a.loop });
    this.fillAnimation(anim, a);
  }

  private fillAnimation(anim: Animation, a: AnimationPayload) {
    for (const boneId of Object.keys(a.bones)) {
      const group = this.boneNodes[boneId];
      // 动画只作用于已同步的 bone(Group);bb_root 从不建 Group(一期决策),
      // 且引用不存在 bone 时显式跳过——不能依赖 getBoneAnimator(undefined)
      // 的返回值,真实 API 对 undefined 参数行为未定义,可能抛异常变 500。
      if (!group) {
        this.animWarnings.push(`动画 ${a.name}: bone ${boneId} 不存在,跳过通道`);
        continue;
      }
      const animator = anim.getBoneAnimator(group);
      if (!animator) continue;
      const ch = a.bones[boneId];
      this.addChannel(animator, 'rotation', ch.rotation);
      this.addChannel(animator, 'position', ch.position);
      this.addChannel(animator, 'scale', ch.scale);
    }
  }

  private addChannel(animator: BoneAnimator, channel: string, kfs: KeyframePayload[]) {
    for (const k of kfs) {
      animator.addKeyframe({
        channel,
        time: k.time,
        data_points: [{ x: k.value[0], y: k.value[1], z: k.value[2] }],
        interpolation: k.interpolation,
      });
    }
  }
```

`clearAll()` 增加动画清理:

```ts
  private clearAll() {
    for (const id in this.cubeNodes) { this.cubeNodes[id]?.remove(); }
    for (const id in this.boneNodes) {
      if (id !== ROOT_ID) this.boneNodes[id]?.remove();
    }
    for (const id in this.animNodes) { this.animNodes[id]?.remove(false, false); }
    this.boneNodes = {}; this.cubeNodes = {}; this.animNodes = {};
    this.animWarnings = [];
  }
```

注意:`Animation` 构造后需调用 `add()` 加入项目(Blockbench API:`anim.add(undo?)`)。在 `addAnimation` 中:

```ts
    const anim = new Animation({ name: a.name, length: a.length, loop: a.loop });
    anim.add(false);
```

`apply()` 的 applied 计数保持 bones/cubes(动画不计数,或加 animations——保持现有字段不动,避免破坏测试断言)。

- [ ] **Step 4: 运行确认通过**

Run: `cd blockbench_plugin && node --test --experimental-strip-types applier.test.ts`
Expected: PASS(1 + 4 = 5 用例)

- [ ] **Step 5: Commit**

```bash
git add blockbench_plugin/applier.ts blockbench_plugin/applier.test.ts
git commit -m "feat(applier): 动画 added/updated/removed — new Animation + getBoneAnimator + addKeyframe"
```

---

### Task 6: props / watcher / ui — mesh 动画忽略提示

**Files:**
- Modify: `blender_addon/props.py`
- Modify: `blender_addon/watcher.py`
- Modify: `blender_addon/ui.py`

- [ ] **Step 1: props.py 加属性**

`blender_addon/props.py` 中 Scene 属性组追加:

```python
    blockblend_anim_warning: bpy.props.StringProperty(
        name="动画警告",
        description="动画同步提示(如 mesh 动画被忽略)",
        default="",
    )
```

- [ ] **Step 2: watcher.py 写入警告**

`_timer_callback` 中序列化后写入:

```python
    try:
        payload = serialize_scene(scene, scale=scene.blockblend_scale)
    except Exception as e:
        scene.blockblend_last_error = f"序列化失败: {e}"
        _timer = None
        return None
    if payload.get("animations") is not None:
        # 通过 serializer 模块函数拿忽略计数
        from .serializer import serialize_animations
        _, ignored = serialize_animations(scene, scale=scene.blockblend_scale)
        scene.blockblend_anim_warning = (
            f"{ignored} 个 mesh 动画未同步(Bedrock cube 不能动画)"
            if ignored else "")
    port = scene.blockblend_port
```

`_retry_callback` 与 `sync_now` 同样处理(三处序列化点)。为避免重复,提取 helper:

```python
def _serialize(scene):
    """序列化 + 更新动画警告。返回 payload 或 None(失败)。"""
    try:
        payload = serialize_scene(scene, scale=scene.blockblend_scale)
    except Exception as e:
        scene.blockblend_last_error = f"序列化失败: {e}"
        return None
    from .serializer import serialize_animations
    _, ignored = serialize_animations(scene, scale=scene.blockblend_scale)
    scene.blockblend_anim_warning = (
        f"{ignored} 个 mesh 动画未同步(Bedrock cube 不能动画)"
        if ignored else "")
    return payload
```

三处调用点(`_timer_callback`、`_retry_callback`、`sync_now`)改为 `payload = _serialize(scene); if payload is None: return ...`。

- [ ] **Step 3: ui.py 显示警告**

`BlockBlendPanel.draw` 状态框内,`blockblend_last_error` 之后:

```python
        if scene.blockblend_anim_warning:
            box.label(text=scene.blockblend_anim_warning, icon='INFO')
```

- [ ] **Step 4: 验证**

Run: `.venv/bin/python -m pytest tests/ -v`
Expected: 39 PASS(纯逻辑不变;props/ui 无单测覆盖,由真实 Blender 渲染验证)

- [ ] **Step 5: Commit**

```bash
git add blender_addon/props.py blender_addon/watcher.py blender_addon/ui.py
git commit -m "feat(ui): mesh 动画忽略提示 — 状态框显示忽略计数"
```

---

### Task 7: e2e 联调 + 全量验证 + 文档

**Files:**
- Modify: `blockbench_plugin/e2e_harness.mjs`
- Modify: `README.md`、`docs/specs/2026-07-30-blockblend-design.md`(后续路线更新)、`CLAUDE.md`(如有)

- [ ] **Step 1: e2e_harness 日志带 animations**

`blockbench_plugin/e2e_harness.mjs` 的 onSync 日志:

```js
  onSync: (p) => {
    lastPayload = p;
    applyCount++;
    console.log(`[server] 收到 sync #${applyCount}: scene=${p.scene_id} bones=${p.bones.length} cubes=${p.cubes.length} animations=${(p.animations ?? []).length}`);
    return { ok: true, applied: { bones: p.bones.length, cubes: p.cubes.length } };
  },
```

- [ ] **Step 2: 全量测试**

Run: `.venv/bin/python -m pytest tests/ -v` → 39 PASS
Run: `cd blockbench_plugin && node --test --experimental-strip-types *.test.ts` → 7+5+4=16 PASS
Run: `cd blockbench_plugin && node build.mjs` → 构建成功

- [ ] **Step 3: e2e 手动联调**

```bash
# 终端 1
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
# 终端 2:构造带动画的 payload 打 server
.venv/bin/python - <<'EOF'
import json, urllib.request
from blender_addon.serializer import serialize_scene
# 复用 FakeScene 不易(测试模块),改用最小 dict 场景验证协议 roundtrip
body = {
  "protocol": "blockblend", "version": 2, "source": "blender",
  "scene_id": "e2e", "scale": 1.0,
  "bones": [{"id": "bb_root", "name": "bb_root", "parent": None, "pivot": [0,0,0], "rotation": [0,0,0]}],
  "cubes": [],
  "animations": [{
    "id": "Walk", "name": "Walk", "length": 1.0, "loop": "once", "fps": 24,
    "bones": {"bb_root": {"rotation": [], "position": [{"time": 0.0, "value": [0,0,0], "interpolation": "linear"}], "scale": []}}
  }],
}
req = urllib.request.Request("http://127.0.0.1:32456/sync",
  data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
EOF
```

Expected: 终端 1 日志显示 `animations=1`;Python 侧输出 `{"ok":true,...}`

- [ ] **Step 4: 文档更新**

`README.md`:
- 架构图 payload 描述加 animations
- 「使用」加一节动画同步说明(Empty 加 keyframe → Blockbench 出现 Animation)
- 「已知限制」加:仅 Empty 动画、mesh 动画忽略、BEZIER→catmullrom 近似
- 「验证状态」加二期动画验证占位(待真实 Blender 手动验证)

`docs/specs/2026-07-30-blockblend-design.md` §11 后续路线:动画同步从「后续路线」移除或标注「已实现于二期」,新增反向同步为下一项。

- [ ] **Step 5: 真实 Blender 冒烟**

按项目已验证模式(禁旧版 addon → spec_from_file_location 加载仓库代码 → 注册),headless 验证:
- `serialize_scene` 在真实 bpy 场景跑通(有 Empty + action 的场景)
- 检查 payload version==2 且 animations 结构正确
- 面板 draw 无法 headless 调用(踩坑 #10),由用户真实渲染验证

- [ ] **Step 6: Commit**

```bash
git add blockbench_plugin/e2e_harness.mjs README.md docs/specs/2026-07-30-blockblend-design.md
git commit -m "docs+test: 二期动画 — e2e 联调、全量测试、README 与一期 spec 路线图更新"
```

---

## 执行后验收清单

- [ ] `.venv/bin/python -m pytest tests/` → 39 passed
- [ ] `cd blockbench_plugin && node --test --experimental-strip-types *.test.ts` → 16 passed
- [ ] `cd blockbench_plugin && node build.mjs` → 构建成功
- [ ] e2e:带 animations 的 payload roundtrip 成功
- [ ] 真实 Blender headless:serialize_scene 对含动画场景输出 version 2 + animations
- [ ] 用户手动验证:Blender Empty 动画 → Blockbench 同名 Animation 可播放;mesh 动画面板提示;BEZIER 段 catmullrom 近似

## 已知限制(交付时向用户说明)

1. 动画同步只覆盖 Empty;mesh 动画忽略并提示。
2. NLA 多轨道不展开,只读活动 action。
3. BEZIER 降级 catmullrom(视觉近似,非精确)。
4. 动画级 diff 整条重建:用户在 Blockbench 手动编辑的动画会被下次同步覆盖。
5. position delta 不做父 scale 补偿(与 mcblend 不同)——需真实 Blender 验证,若发现父 scale 下位置漂移,回看 spec §5.1 注记。
