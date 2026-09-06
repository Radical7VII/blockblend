# BlockBlend 动画反向补全 S2/S3：hold 三态 + keyframe pre/post + Molang 保留

- 日期：2026-09-06
- 依据（逐行核对源码）：Blockbench `js/animations/keyframe.js`（data_points/pre-post/compileBedrockKeyframe）、`bedrock_animation.js`（getKeyframeDataPoints + step-fold）、`animation.js`（loop 三态、Animation.properties）、`timeline_animators.js`（interpolate dp 语义）、`timeline.js`（播放末端行为）；mcblend（/tmp/mcblend，**仅导出**，无动画导入——BB→BL 方向必须自研，见 `docs/specs/2026-09-06-blockblend-mcblend-base.md`）。
- 范围：用户 2026-09-06 选定 S2（hold + pre/post + uniform 等价）+ S3（Molang 表达式保留 + Bedrock 动画级字段）。协议**纯增量可选字段**，version 保持 3（与 centered_grid/textures 先例一致）。
- 架构约束：自动同步只走 BL→BB 增量；BB 永不自动推回；BB→BL 只靠按钮（CLAUDE.md 终局设计）。本 spec 不改方向层。

## 1. 源码事实（S2/S3 的语义锚点）

1. **BB 关键帧值 = Molang 字符串**（`keyframe.js` Property 'molang' x/y/z；`set` 把 number 转字符串）。`get(axis, dp)` 返回原样：数值字符串或表达式。
2. **data_points[0] = pre（入值）、[1] = post（出值）**（keyframe.js:1563 UI 标签 pre/post）。普通关键帧单 dp（pre==post）。两 dp 只在 pre≠post 时存在。
3. **插值段语义**：段 A→B 用 `A.post → B.pre`（keyframe.js:214-222 getLerp 的 dp 选择）；时间恰在 kf.time（ε=1/1200）显示该 kf 的 dp0（timeline_animators.js dp_index=(time>=kf.time)?0:last）。
4. **step pre 在 BB 内部几乎不存在**：bedrock 导入 `{pre:X,post:Y}` 且 X==上一 kf post 时，BB 折叠 = 上一 kf 置 step + 本 kf 单 dp=Y（bedrock_animation.js:245-252 step-fold；dp 无折叠残差）。=> **真实 BB 工程里 2dp 关键帧极罕见**（UI 手工加 data point 或折叠不掉的不连续）。
5. **uniform**（keyframe.js:616）：仅 scale 通道；true 时 `set` 三轴同写；数值不等时构造器自动置 false（:97-101）。语义仅影响 BB UI 编辑手感与 bedrock 标量压缩，不影响数值。bbmodel 往返经 getUndoCopy 保留该位。
6. **loop 三态**（animation.js）：BB 内部 `'once'|'loop'|'hold'`；bedrock 导出 hold→`'hold_on_last_frame'`、loop→`true`、once→不写 loop 键；导入反向映射。播放末端：once 回卷暂停、loop 回绕、hold 钳在 length 暂停（timeline.js:630-690）。
7. **动画级 Molang 字段**（animation.js Animation.properties）：`anim_time_update / blend_weight / start_delay / loop_delay`（Molang 字符串）+ `override`。bedrock 导出非空才写（bedrock_animation.js:386-390）。
8. **四元数插值**（timeline_animators.js:431-434）：`Format.per_animator_rotation_interpolation ? animator.quaternion_interpolation : Format.quaternion_interpolation`；bedrock.js **不设**这些 flag → Bedrock 恒欧拉插值（S4 范畴，本 spec 不做）。
9. **mcblend 导出参考**：CONSTANT→STEP（`{pre: 前值, post: 本值}`）、BEZIER→SMOOTH（`{post, lerp_mode:"catmullrom"}`）、LINEAR→裸值；frame 1 = 0s；loop 只写 true/hold_on_last_frame；**无 uniform 压缩、无 data_points 概念、无 molang**。blockblend 的 BB→BL 导入是空白区（mcblend 无参考）——本 spec 按 BB 模型语义自行定义。

## 2. 现状缺口（本 spec 修复）

| 缺口 | 位置 | 后果 |
|---|---|---|
| BB snapshot 把 `hold` 压成 `once` | snapshot.ts:503 `anim.loop==='loop'?'loop':'once'`；types.ts:134 类型无 hold | BL 拉取后 hold 动画变 once；BL 推回 hold（serialize_mc 已发）到 BB 也落 once |
| BB→BL 2dp 关键帧只取 dp0 | snapshot.ts extractChannel `kf.get('x')`；jsonimport `_anim_write_bone` | pre≠post 的出入值对丢失，回推后 BB 动画形状改变 |
| molang 关键帧整体跳帧 | snapshot.ts:101-104（任一轴非数值 continue） | ysm 等物理动画（表达式）BB→BL 后丢失；再整库推回 = **删掉 BB 侧这些关键帧**（molang 保护只对空轨 origin=bb 有效，混有数值帧的动画照发照丢） |
| 动画级 Molang 字段无载体 | 协议/BB/BL 均无 | anim_time_update/blend_weight/start_delay/loop_delay 拉取即丢 |
| BL 导入遇 molang 值会崩 | `_anim_rotation_to_bl` 等 `float('query...')` ValueError | 旧 BL + 新 BB（发表达式帧）整次导入失败 |

## 3. 协议扩展（增量、可选）

### 3.1 AnimationPayload（types.ts:130）
```ts
loop: 'once' | 'loop' | 'hold';                       // 原 'loop'|'once'，加 'hold'
anim_time_update?: string;   // Molang，BB 非空才发；BL 存注册表 entry，原样回推
blend_weight?: string;
start_delay?: string;
loop_delay?: string;
```
- `schema.json` animations loop enum + 四个可选 string 同步。
- 不发即缺省（BL 旧端忽略；BB 旧插件忽略）。

### 3.2 KeyframePayload（types.ts:118）
```ts
time: number;
interpolation: 'linear' | 'step' | 'catmullrom';
value?: [number, number, number];     // dp0(pre) 数值三元组——数值帧才有
post?: [number, number, number];      // dp1(post) 数值三元组——2dp 且 ≠ value 才有（仅 BB 发）
expr?: { x: string | number; y: string | number; z: string | number };  // dp0 原样——任一轴非数值才有（仅 BB 发）
```
不变量：数值帧必带 `value`（`post` 可选）；表达式帧必带 `expr`（无 `value`/`post`）；`value` 与 `expr` 互斥。

### 3.3 通道与表达式关键帧的取舍
- **数值帧 value = dp0(pre)**（现状不变）：Blender scrub 到该帧与 BB 显示一致（事实 #3）。
- **2dp 的 post 侧存**：BL 拉取时 post 落 action sidecar；仅当导出时该帧 fcurve 值仍等于导入的 pre 才回发 post——BL 用户改动 pre 自动解除 post 对（近似 BB 拆开 data points 的可接受语义）。**不表达为两个同帧 fcurve 点**（Blender 单值模型）。
- **表达式帧整帧原样保留**（含 time/interpolation/dp0 字符串），BL 不建 fcurve（无法数值化/求值），sidecar 载体；导出原样回发。表达式帧对 BL 用户不可见不可编辑（可见性不在本 spec；删除 = 删整条动画或回 BB 改）。
- **uniform 不传输（终稿）**：协议无 uniform 字段、BL 不推导。BB 侧 Keyframe 构造器自带 uniform 语义（`uniform=true` 且三轴不等自动置 false，keyframe.js:97-101；数值等轴写入 → BB 默认设置/自愈）。格式影响仅 UI 编辑手感与 bedrock 标量压缩，数值/曲线完全等价，spec 定为已知近似（§8）。

## 4. BL 侧设计

### 4.1 载体：action sidecar（新）
每 action 自定义属性 `blockblend_kf`（item 语法，JSON）：
```jsonc
{
  "post": { "<bone_name>": { "<channel>": { "<time秒>": {"pre":[…3], "post":[…3]} } } },
  "expr": { "<bone_name>": { "<channel>": { "<time秒>": {
      "interpolation": "linear|step|catmullrom",
      "x": "…", "y": 0, "z": "…" } } } }
}
```
（实现与初稿差异：post 侧带 pre 值——导出只在该帧数值仍 == pre 时才附 post，用户改 pre 自动解除。）
- 键 = bone **名**（与 fcurve data_path / serialize 采样一致）；channel ∈ rotation/position/scale；time = BB 秒（float，round 4 键）。
- 放 action 上：随 action 改名/复制存活（dup 时 copy() 连属性一起复制，新 id 由 add_entry 重写，sidecar 内容语义随内容 action 复制 = BB「复制动画」行为）。
- 重导入同一动画（update）→ 先整体清 `blockblend_kf` 再按 payload 重建（防 stale）。

### 4.2 jsonimport（BB→BL）
`import_animations_into`（+ `GeometryImport` 阶段同构）：
1. anim 级字段（§3.1 四个可选 string）→ registry entry 同名字段（见 4.3）；loop 'hold' 原样（已支持）。
2. 数值 kf：现状落 fcurve（value=pre）；`post` 存在且 ≠ value → sidecar `post`。
3. 表达式 kf（`expr`）：不进 fcurve → sidecar `expr`（含 interpolation）。
4. **防御**：任一轴 `float()` 失败（旧 BL/外部 payload 混入字符串）→ 该 kf 跳过并记 warning，绝不抛（旧行为 = 跳过 molang 帧）。

### 4.3 animlib entry 扩展
- entry 键 + `anim_time_update/blend_weight/start_delay/loop_delay`（可选 string，normalize_entry 白名单补 4 键，缺失缺省 None/不发）。
- 导入 upsert 写 entry 字段；导出 serialize 读 entry 字段回发。
- dup（ui BlockBlendAnimDupOperator + animlib）复制这 4 字段。

### 4.4 serialize_mc（BL→BB）
`_serialize_pose_animations.sample_one` 合并：
1. 数值 fcurve 帧：现状采样 → kf {time, value, interpolation}；sidecar post 命中（bone/chan/time 与 fcurve 帧一致且采样值 ≈ pre，tol 1e-3）→ 附 `post`。uniform 不处理（§3.3）。
2. 表达式帧：sidecar expr → 逐条发射 {time, interpolation(存值), expr:{…}}（字符串原样，不 round）。
3. **空轨判定变化**：action 无 fcurve 但 sidecar expr 非空 → **非空**，照发（不再被 origin=bb 空轨保护跳过——否则表达式-only 动画整库推回会把 BB 侧清掉，正是本 spec 修的坑）。bones 从 fcurve ∪ sidecar 取并集。
4. anim 级：payload dict 附 entry 的四个字段（非空才发）。
5. 时间排序：每 channel kfs 按 time 升序合并（数值帧时间来自 frame_to_time，表达式帧时间原样——同一动画同一通道数值+表达式混排按秒排序）。

### 4.5 legacy Empty 体系（serializer.py）
不扩展：payload 新字段全部可选，旧 exporter 不产出即缺省；legacy 导入不存在（BB→BL 只进 armature）。唯一要求：不因 schema 变化破坏现有输出（loop 仍 once/loop——Empty 无 hold 载体）。

## 5. BB 侧设计

### 5.1 snapshot.ts
- `extractChannel` 重写：
  - dp0 = `kf.getArray(0)`（原始字符串/数）；全轴 `Number.isFinite(Number(v))` → 数值帧 `{time, value:[nums], interpolation: mapInterpolation(kf.interpolation)}`；`kf.data_points.length>1` 且 dp1 数值且 ≠ dp0 → 附 `post`。
  - 任一轴非数值 → 表达式帧 `{time, interpolation: mapInterpolation(…), expr:{x: raw0, y: raw1, z: raw2}}`（不再 continue 跳帧）。
- loop：`mapLoop(anim.loop)` = once/loop/hold 直通，其它 → once（替换 :503 的 once 压缩）。
- anim 级：非空 4 字段直通。
- fingerprint（objectFingerprints/projectFingerprint）：表达式帧并入指纹（值用原始字符串 join）——保持「payload 内容 ⇔ 指纹」对齐（该链路现为不可达死代码，但不得再引入不一致）。

### 5.2 applier.ts
- `addChannel`：数值帧 → `data_points:[{x:value…}]`（现状）；`post` → `data_points:[pre, post]` 双 dp；表达式帧 → `data_points:[{x: expr.x…}]`（字符串原样，BB Property merge 存字符串，MolangParser 求值原生支持）。uniform 不消费（§3.3）。
- loop 直通 `new Animation({loop})` / `anim.extend({loop})`（BB 三态原生支持）。
- anim 级 4 字段：非空才 extend 上（旧 BB 语义：属性 Property merge；空字符串会显 UI 空值——所以 BL 只在非空发、BB 只在非空写，且写前清旧值）。

## 6. 兼容性矩阵（版本斜接）
| BL 旧 | BB 新 | 效果 |
|---|---|---|
| jsonimport 遇 expr/post 新字段 | 发 expr kf | 旧 BL 无 sidecar 逻辑；数值帧照旧；expr 帧 float() 失败 → §4.2 防御 skip+warn（行为 = 旧版跳 molang） |
| serialize_mc 旧 | 收 hold | 旧 BL 不发 hold（legacy once/loop；pose 已发 hold——2026-09-06 已支持） |
| BB 旧 | BL 新 | BB 旧 applier 忽略新可选字段（loop 只认 'loop' else once；hold 落 once = 旧行为） |

## 7. 测试契约
TS（blockbench_plugin）：
- snapshot.test.ts：`hold` 直通（改 :477 断言）；表达式帧发射 shape；2dp post 发射；动画级字段。
- applier.test.ts：loop hold 建/更新；expr data_points 落字符串；post→2dp 双 dp；动画级字段 extend（含载荷缺省不清 BB 既有字段）。
BL（tests/）：
- test_jsonimport.py：sidecar post/expr 写入与重建（重导入清 stale）；非数值轴 skip+warn 不抛。
- test_animlib.py：normalize_entry 保留 4 字段（含 upsert 保留既有）、add_entry extra、kf_sidecar 读写清。
- headless RT（tests/headless_anim_import_rt.py）：hold + anim 字段 + expr + 2dp post 全链路 round-trip 原样。
- 附带修复回归：jsonimport `_anim_rotation_to_bl` 槽位逆映射（XZY 槽 = (ax,az,ay) → 写 (−r0, r2, r1)）——headless 实测旧公式 round-trip [0,10,0] 错落 [0,0,10]。

## 8. 明确不做（防御蔓延）
- S4 四元数插值 / rotation_global / relative_to（Bedrock 恒欧拉插值，事实 #8；另开）。
- bezier 控制柄映射 / catmullrom 反向原样（仍 bezier→catmullrom 近似，S2 后续）。
- 表达式帧在 BL 的可视化/编辑/求值（含 query.anim_time 语义）——仅 opaque 载体。
- flipCopyKeyframes（动画关键帧镜像）等 BB 编辑 UX。
- 动画级 override/markers/scope、sound/particle/timeline 效果通道。
