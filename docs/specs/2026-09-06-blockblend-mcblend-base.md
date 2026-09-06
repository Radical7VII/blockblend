# BlockBlend 以 mcblend 为基座（vendor + 复用路线，2026-09-06）

用户决定：轨道功能当前正确可用，此后本项目以 **mcblend 插件为基地**——
mcblend 已做好的建模/导入/导出代码尽可能直接用，不再"逐项复刻"。

## 决策
- 依赖方式：**内嵌** `blender_addon/vendor/mcblend`（MIT，可分发），后续可抽外部。
- 复用次序（每块独立真机验收，C 最大放最后）：
  **B 模型导入 → A 动画导出采样 → C 属性模型对齐**。

## Vendor 布局与版本
- `blender_addon/vendor/mcblend`：Nusiq/mcblend master（2026-09-06，tree 3c603712），
  含顶层 `mcblend/` 运行时包 + LICENSE。
- 子模块（原仓库 git submodule，clone 须递归；此处已 materialize）：
  - `mcblend/operator_func/sqlite_bedrock_packs`（sqlite_bedrock_packs_core @b4380ad）
  - `…/sqlite_bedrock_packs/better_json_tools`（better_json_tools_core @c0c9598）
- 无绝对 `import mcblend`（全相对导入）；注册只在 `register()` 里 → 顶层 import
  无副作用。Blender 5.2 headless 冒烟通过（见 tests 命令）。
- 冒烟命令：
  `/Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup --python <脚本>`，
  脚本里 `import blender_addon.vendor.mcblend` + ModelLoader 解析 payload 包装 dict。

## B 接缝：模型导入走 mcblend 本体
现状：`jsonimport.GeometryImport`（分块 modal）+ `importer.py`/`serializer.py` 复刻。
目标：payload（我们的 BB 快照）→ mcblend 文件形状 dict：
```
{"format_version": "1.16.0",
 "minecraft:geometry": [ {description:{identifier,texture_width/height,
   visible_bounds_*}, bones:[{name,parent,pivot,rotation,cubes:[...]}]} ]}
```
→ `ModelLoader(data, "geometry.<name>")`（已 headless 验证解析）
→ `ImportGeometry(loader).build_with_armature(context)` → 返回 armature。

mcblend 导入完成后由我们补挂：
- armature/objects 上的 BlockBlend 身份（blockblend_id / bb_bones 侧记；最终随 C 消除）；
- 动画：payload.animations → animlib 注册表（现有 `import_animations_into` 逻辑保留做这层）。

开放接缝（B 落地时逐个确认）：
- geometry_name/identifier 约定与 model_name 命名；
- 分块防卡（mcblend 官方导入是全量 build，需要大模型时再议 modal 化/后台线程）；
- 纹理：mcblend loader 期望的 data 纹理形状 vs 我们的纹理快照通道；
- 单步撤销/现有 headless RT 断言迁移到 mcblend 结果对象。

## A 接缝：动画导出采样走 mcblend 本体
现状：`serialize_mc._serialize_pose_animations` 自采样（第 0 帧基准、插值检测为
复刻子集；缺 IK/物理/平滑插值细节）。
目标：插帧推送时逐条动画（animlib 注册表 entries）临时挂载后调用
`mcblend.operator_func` 的 `AnimationExport`（同 batch export 语义：每条 entry
配 name/loop/frame 范围 + `load_poses_and_bone_states` 采样当前视口状态），把
产出的 bedrock 动画 dict 再映射回我们 payload 单条：
`{id, name, length=(fe−1)/fps, loop, fps, bones:{BB骨id:[{time,value,interpolation}]}}`。

前置条件：mcblend 采样/导出读的是 mcblend 属性模型的对象状态（McblendObjectGroup
从 mcblend props 取骨骼/空体）→ **A 需要 B（导入已产出 mcblend 属性）或 C 的属性
迁移**之后才成立；旧工程（blockblend_* props）继续走现有 fallback 采样。

保留语义（由我们注册表层保证，不随 A 丢失）：
- 空轨只删显式；origin=bb 空不推（molang 保护）；每动画独立帧长；
- BL 新建空动画出现在 BB；BB 不反向自动推。

## C 路线（后续单独切）
blockblend_* 属性模型（bb_bones / mesh bb / animlib 注册表）迁到 mcblend 官方
属性（object_data 的 mcblend_*、armature.mcblend.animations + save/load 切换），
删除自研平行存储；动画列表复用 mcblend.animations（需补 BB id 侧记）。

## 测试策略
- offline pytest：不 import vendor（需真 bpy），现有 399 例继续守协议/注册表纯逻辑。
- headless：每块 B/A 落地新增 RT（导入产物断言、动画 payload 形状断言），
  vendor 冒烟脚本入库防回退。
