# 03 — 动画系统

> 源码：`js/animations/**`（animation.js / keyframe.js / timeline.js / timeline_animators.js / animation_mode.js / molang.js / animation_controllers.js）、`js/formats/bedrock/bedrock_animation.js`
> 对应同步关注点：Animation/Keyframe/Animator 数据结构、五种插值算法、Molang 求值、时间轴采样、loop 行为、Bedrock JSON 序列化。

## 1. 数据结构总览

```
Animation (js/animations/animation.js)
├── name / uuid / loop('once'|'loop'|'hold') / override / length / snapping / scope / path
├── anim_time_update / blend_weight / start_delay / loop_delay   (Molang 字符串)
├── markers: TimelineMarker[]
├── animators: { [uuid]: BoneAnimator | ArmatureBoneAnimator | NullObjectAnimator | EffectAnimator }
│       ↑ key = 目标 Group/Element 的 uuid（'effects' 为特殊 key）
│       ├── channels: { rotation, position, scale }（BoneAnimator）
│       ├── rotation_global / quaternion_interpolation
│       └── [channel]: Keyframe[]     （如 animator.rotation = [kf, kf, ...]）
└── (AnimationItem 子类; AnimationItem.all = Project.animations)
```

**关键**：动画通过 `animators[uuid]` 绑定到 Group/Element（`uuid` = outliner 节点 uuid）。`Animation.getBoneAnimator(group)`（animation.js:357）按 group.uuid 取/建 animator；**匹配失败时按名字大小写回退**（`animator._name.toLowerCase() === group.name.toLowerCase()`）。

### 1.1 关键帧与数据点

```
Keyframe (js/animations/keyframe.js)
├── uuid / time / channel('rotation'|'position'|'scale'|'particle'|'sound'|'timeline')
├── interpolation: 'linear'|'step'|'bezier'|'catmullrom'|'smooth'|'hold'
├── data_points: KeyframeDataPoint[]   （通常 1 个，bezier/catmullrom 可有 2 个：前后）
│       └── x / y / z （Molang 表达式字符串，scale 默认 '1'，其余默认 '0'）
│           effect / locator / script / file / bind_to_actor （粒子/声音/时间轴通道）
├── uniform: boolean   （scale 通道：三轴同一值）
├── bezier_left_time/value / bezier_right_time/value   （bezier 控制柄）
├── bezier_linked: boolean
├── color: number
└── transform: boolean  （是否变换通道，由 animator.channels[channel].transform 决定）
```

### 1.2 通道定义（BoneAnimator.prototype.channels）

```js
rotation: {mutable:true, transform:true, max_data_points:2}
position: {mutable:true, transform:true, max_data_points:2}
scale:    {mutable:true, transform:true, max_data_points:2}
```

`max_data_points:2` 允许一个关键帧有"进/出"两个值（pre/post），用于 bezier/catmullrom 的连续曲线。

### 1.3 Keyframe 的 get/calc/set

- `get(axis, data_point)`：返回**导出用** Molang 字符串（`exportMolang`），无值返回 `transform ? 0 : ''`。
- `calc(axis, data_point)`：**求值**。`Animator.MolangParser.parse(data_point[axis], {'this': last_value, 'query.anim_time': animation.time})`，返回数值。last_value 来自 `Animator._last_values[channel][axis]`（前一次求值，支持 `query.anim_time` 相对增量）。
- `set(axis, value, data_point)`：写回（uniform 时三轴同写）；`offset(axis, amount)` 支持对 Molang 表达式做数值增量（解析首/尾数字加减）。

## 2. 动画求值核心：BoneAnimator.interpolate（timeline_animators.js:423）

`interpolate(channel, allow_expression, axis)` 是动画采样心脏。步骤：

1. **找前后关键帧**：遍历 `this[channel]`，`kf.time < time` 的取最近为 `before`，`kf.time >= time` 的取最近为 `after`。
2. **loop 环绕**：`Format.animation_loop_wrapping && loop=='loop' && channel.length>=2` 时，若 before/after 缺失，用 `findHighest` 取首尾 + 加减 `animation.length`。
3. **边界命中**：`Math.epsilon(time, kf.time, 1/1200)` → 直接用该关键帧；`before.interpolation=='step'` → 用 before；`!after` → before；`!before` → after。
4. **插值**（关键！）：

```js
alpha = Math.getLerp(before_time, after_time, time)   // = (time-before)/(after-before)

if (use_quaternions) {
    // 四元数 slerp
    quat_before = before.getFixed(1, true)   // 关键帧值 + fix_rotation → 四元数
    quat_after  = after.getFixed(0, true)
    slerp = quat_before.slerp(quat_after, alpha)
    euler = slerp 转欧拉(order=scene_object.rotation.order) - fix_rotation
    return radToDeg(euler)（逐轴）
}
else if (before.interpolation === linear && (after.interpolation === linear || step)) {
    return before.getLerp(after, axis, alpha)   // 线性：calc + (calc2-calc1)*alpha
}
else if (before.interpolation === catmullrom || after.interpolation === catmullrom) {
    // 取前前/后后两个额外关键帧做 Catmull-Rom 样条
    sorted = channel.sort(); before_plus = sorted[idx-1]; after_plus = sorted[idx+2]
    return before.getCatmullromLerp(before_plus, before, after, after_plus, axis, alpha)
}
else if (before.interpolation === bezier || after.interpolation === bezier) {
    return before.getBezierLerp(before, after, axis, alpha)   // 三次贝塞尔 + 采样最近点
}
```

### 2.1 四种插值的数学实现

**线性 getLerp（keyframe.js:196）**：
```js
data_point 选择：this.time < other.time → this 用 dp[1]（出值），other 用 dp[0]（入值）；反之 this 用 dp[0]
return this.calc(axis, dp_this) + (other.calc(axis, dp_other) - this.calc(axis, dp_this)) * amount
```

**Catmull-Rom getCatmullromLerp（keyframe.js:207）**：
```js
vectors = [before_plus, before, after, after_plus].map(kf => new Vector2(kf.time, kf.calc(axis, dp)))
curve = new THREE.SplineCurve(vectors)
time = (alpha + (before_plus?1:0)) / (vectors.length-1)
return curve.getPoint(time).y
```

**Bezier getBezierLerp（keyframe.js:224）**：
```js
控制点：
  p0 = (before.time, calc(before))
  p1 = (before.time + clamp(before.bezier_right_time, 0, time_gap), calc(before) + before.bezier_right_value)
  p2 = (after.time  + clamp(after.bezier_left_time, -time_gap, 0),  calc(after) + after.bezier_left_value)
  p3 = (after.time, calc(after))
curve = new THREE.CubicBezierCurve(p0, p1, p2, p3)
目标时间 t = before.time + time_gap * alpha
curve.getPoints(200) 采样 → 找离 t 最近的两个点 → 线性插值 y
```

**四元数（getFixed，keyframe.js:256）**：
```js
fix = animator.group.mesh.fix_rotation   // 静态姿态旋转
if (use_quaternions) {
    euler = (degToRad(calc(x)), degToRad(calc(y)), degToRad(calc(z)), order)
    quat = fix_quat * euler_quat          // 先乘 fix（静态），再乘关键帧 delta
    return quat（或转 euler）
} else {
    euler = fix + degToRad(calc)          // 分量相加（非四元数路径）
}
```

### 2.2 displayFrame —— 把采样值应用到 bone mesh

`BoneAnimator.displayFrame(multiplier)`（timeline_animators.js:589）：
```js
if (!muted.rotation) displayRotation(interpolate('rotation'), multiplier)
if (!muted.position) displayPosition(interpolate('position'), multiplier)
if (!muted.scale)    displayScale(interpolate('scale'), multiplier)
```

- `displayRotation(arr, multiplier)`：`bone.rotation += degToRad(arr) * multiplier`（**在静态姿态之上累加**）。`rotation_global` 时 `bone.quaternion.premultiply(父世界四元数逆)` 转全局。
- `displayPosition(arr, multiplier)`：`bone.position += arr * multiplier`。
- `displayScale(arr, multiplier)`：`bone.scale *= (1 + (arr-1)*multiplier)`（比值乘法）。

### 2.3 播放语义：showDefaultPose + 累加（rest pose delta）

`Animator.showDefaultPose()`（animation_mode.js:103）先把所有可动画节点复位：
```js
mesh.rotation.copy(mesh.fix_rotation)
mesh.position.copy(mesh.fix_position)
mesh.scale = (1,1,1)
```
然后 `displayFrame` 把插值结果**累加**到 fix 之上。**结论（BlockBlend 已验证）**：Blockbench/Bedrock 动画 keyframe 值是**相对静止姿态（rest pose）的 delta，不是绝对值**。`fix_rotation/fix_position` 是元素从 outliner 变换（Group.rotation/origin）生成的静态姿态。

> 同步含义：Blender fcurve 值 = rest + 映射(delta)，逐轴；BlockBlend 已按此实现（reverse-sync spec §5.2）。

## 3. 时间与 loop（Animation 类）

`Animation.time` getter（animation.js:277）：
```js
if (!length || loop=='once')  return Timeline.time
else if (loop=='loop')        return ((Timeline.time - 0.001) % length) + 0.001
else if (loop=='hold')        return Math.min(Timeline.time, length)
```

- `setLength(len)`：`len = clamp(len, getMaxLength(), 1e4)`（`getMaxLength` = 最晚关键帧时间，catmullrom 最后一个不计）。
- `calculateSnappingFromKeyframes()`：找 10..100 中所有 keyframe.time 都能整除的数作为 snapping。
- `Timeline.snapTime(time, animation)`：按 `snapping` 吸附（`Math.round(time*snapping)/snapping`）。

## 4. Molang 求值（animation_mode.js + molang.js）

`Animator.MolangParser = new MolangParser()`（基于 molangjs）。求值上下文：
- `Animator._last_values[channel][axis]`：该通道上一次采样值（`this`）。
- `query.anim_time`：`animation.time`。
- 全局变量：`processVariablePlaceholderText(Project.variable_placeholders)` 注入项目级变量占位符。
- `resetVariables()`：播放前重置。

`Keyframe.calc` 用 `MolangParser.parse(expr, {'this': last, 'query.anim_time': anim.time})`。Molang 表达式里可以是纯数字、`query.*` 调用、算术表达式。

## 5. Timeline 播放循环（timeline.js）

`Timeline.start/loop/pause` 驱动播放：
```js
loop()：Timeline.time += getStep(); 若超过 length（且非 loop 或到末尾）→ 停止或回绕
Animator.preview()   // 每帧调用
```

`Animator.preview()`（animation_mode.js）核心：
```js
showDefaultPose(true)               // 复位所有节点到静态姿态
Timeline.animators.forEach(animator => {
    animator.displayFrame(multiplier)   // 累加插值
})
displayMeshDeformation()            // armature 蒙皮
```

`Timeline.getStep()` = 基于 snapping 的播放步长。

## 6. 镜像动画（mirror_animating.ts）

`flipCopyKeyframes(axis)`：把选中关键帧绕 axis 镜像（rotation/position 翻对应轴、bezier 控制柄取反），可带相位偏移（offset）沿时间平移。与几何 mirrorSelected 的动画分支（transform.js）共用 `kf.flip(axis)`。

## 7. Bedrock JSON 序列化（formats/bedrock/bedrock_animation.js）

### 7.1 compileAnimation（导出，bedrock_animation.js:376）

```jsonc
{
  "loop": "hold_on_last_frame" | true,      // hold→'hold_on_last_frame'; loop 或无长度→true
  "animation_length": 2.5,                   // 仅 length 非 0
  "override_previous_animation": true,
  "anim_time_update": "expr", "blend_weight": "...", "start_delay": "...", "loop_delay": "...",
  "bones": {
    "<bone_name>": {
      "relative_to": {"rotation": "entity"},  // rotation_global 时
      "rotation": {"0.0": [x,y,z], "1.0": {...}},
      "position": {...},
      "scale": {...}
    }
  },
  "sound_effects": {"0.5": {effect, locator, ...}},
  "particle_effects": {...},
  "timeline": {"0.0": "script; ..."}
}
```

**关键处理**：
- **X/Y 翻转**：`compileBedrockKeyframe` 里 `flipArray`——position 通道 `x *= -1`；rotation 通道 `x *= -1; y *= -1`。**这是 Bedrock 坐标系（右撇 X 翻转）与 Blockbench 内部 Y-up 的换算**（BlockBlend 同步时反向做 invertMolang）。
- **bezier 烘焙**（compileAnimation 里 "Bake bezier keyframe curve"）：把 bezier 曲线按 `1/snapping` 步长采样成密集关键帧（`getBezierLerp`），再按阈值优化（scale 0.005 / rotation 0.1 / position 0.01）剔除近似共线的点。**导出时 bezier 被采样成 keyframe 数组**。
- **单关键帧压缩**：`timecodes.length===1 && dp.length==1 && interpolation!='catmullrom'` → 值直接写成数组/标量（不嵌套时间）。
- **scale 单值**：三轴相等时压成标量。
- **IK 采样**：`animation.sampleIK()` 按 `settings.animation_sample_rate` 采样 IK 骨骼旋转。

### 7.2 关键帧 JSON 结构（compileBedrockKeyframe，keyframe.js:341）

```jsonc
// transform 通道
{ "0.0": [x, y, z] }                                  // 单 data_point，普通
{ "0.0": {"pre": [x,y,z], "post": [x,y,z]} }          // 双 data_point（bezier/catmullrom）
{ "0.0": {"pre": [x,y,z], "post": [x,y,z], "lerp_mode": "catmullrom"} }  // catmullrom
// 前一个 keyframe 是 step 时:
{ "0.0": {"pre": <前值>, "post": [x,y,z]} }
// timeline 通道
{ "0.0": "script;" } 或 ["script1;", "script2;"]
// particle/sound 通道
{ "0.5": {"effect": "name", "locator": "...", "bind_to_actor": false, "pre_effect_script": "..."} }
```

**重要**：`lerp_mode` 只在 catmullrom 写（bezier 已被烘焙成密集 keyframe）。`pre/post` 表达进出值。

## 8. 动画控制器（animation_controllers.js）

`AnimationController` + `AnimationControllerState`：状态机。state 有 `name/transitions/animations`（molang 条件 → 目标状态）；`getStateTime`、`calculateBlendValue`（blend molang）、`updatePreview` 按 transition 条件转移。序列化为 bedrock `animation_controllers` 文件（format_version 1.19.0）。

## 9. 动画文件的序列化（bbmodel 内嵌）

`Animation.getUndoCopy(options, save)`（animation.js:135）：
```jsonc
{
  "uuid", "name", "loop", "override", "length", "snapping", "selected",
  "anim_time_update", "blend_weight", "start_delay", "loop_delay",  // 非空才写
  "markers": [{time, color, name}],
  "animators": {
    "<uuid>": {
      "name", "type": "bone"|"armature_bone"|"null_object"|"effect"|元素类型,
      "rotation_global"?, "quaternion_interpolation"?,
      "keyframes": [{
        "channel", "uuid", "time", "color", "uniform"?, "interpolation",
        "bezier_linked"?, "bezier_left_time"?, "bezier_left_value"?, "bezier_right_time"?, "bezier_right_value"?,
        "data_points": [{x, y, z, effect?, locator?, script?, file?, bind_to_actor?}]
      }]
    }
  }
}
```

非 bezier 关键帧删除 bezier 字段。解析时 `Animation.extend` 按 `animators[key]`（key 为 uuid 或旧版名字）创建 animator，`addKeyframe` 逐个还原。

## 10. 同步语义要点

1. **keyframe 值是 rest delta**：播放 = showDefaultPose + 累加。Blender fcurve = rest + 映射(delta)，逐轴。这是 BlockBlend 动画同步的基石。
2. **插值映射**：linear→LINEAR、step→CONSTANT、catmullrom/bezier→BEZIER（导出时 bezier 会被烘焙成采样点，所以反向导入看到的是密集关键帧 + linear 或 catmullrom）。
3. **时间**：`frame = scene.frame_start + time×fps`（frame 模式）；`loop:'loop'` → `action.use_cyclic=True`。normalized 模式 `frame = time×fps`（不可精确 round-trip）。
4. **坐标翻转**：Bedrock 导出对 position 翻 x、rotation 翻 x/y（`invertMolang`）。BlockBlend 同步时按自身坐标系映射（`[-x,z,y]` 位置、`(-rad(rx),rad(rz),rad(ry))` 旋转）。
5. **动画绑定**：`animators[uuid]` 绑 Group/Element uuid。同步时用稳定 id（BlockBlend 用 `action.blockblend_id`）而非名字（名字会被 Blender 去重成 .001）。
6. **Molang**：keyframe 值可能是 Molang 表达式（`query.anim_time` 等），纯数值是最简单情形。同步工具应至少支持纯数值，复杂表达式可跳过或原样保留。
7. **uniform scale**：scale 通道三轴相等可压成标量；导入时若 `uniform:true` 则三轴同值。
8. **loop 语义**：`once/loop/hold` 三态；Bedrock `loop:true` ↔ Blockbench `loop=='loop'`，`hold_on_last_frame` ↔ `hold`。
