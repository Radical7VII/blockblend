# BlockBlend 功能补齐盘点与路线（Bedrock 实体 / 动画优先）

> 此文保留 2026 年 9 月的历史盘点。当前实现和适用范围见[方块建模与像素吸附](../modeling-workflow.md)及[动画工作流](../animation-workflow.md)。

- 日期：2026-09-06
- 依据：Blockbench 官网（blockbench.net 功能页）+ `docs/blockbench/01-09`（源码原理，逐行核对）+ `docs/specs/2026-08-23-blockblend-features.md`（功能域/状态）+ CLAUDE.md。
- 架构约束（用户终局设计 2026-09-06）：**自动同步只走 BL→BB 且只增量；BB 永不自动推回；BB→BL 与全量同步只靠按钮**。下列所有实现都落在这条约束内。
- 状态标记沿用：`[已实现]`/`[迁移中]`/`[待做]`/`[搁置]`/`[不做]`。

## 1. Blockbench 功能总览（8 组，覆盖状态一行版）

| 组 | 覆盖状态 |
|---|---|
| G1 几何/Outliner：Cube/Group(bone)/Mesh/ArmatureBone 元素、层级树、属性面板字段 | Cube+bone 层级 [已实现]；Mesh/ArmatureBone [待做]；Locator 等非 cube 类型拉取安全跳过 |
| G2 变换编辑：move/rotate/roll/镜像/居中/缩放/枢轴/吸附/格式能力 | [已实现]（roll=BL 对象旋转、负尺寸镜像、inflate/stretch、centered_grid） |
| G3 UV 与纹理 | 已实现箱型展开、镜像、整块偏移、逐面矩形、贴图生成和追加。移动、UV 像素吸附和纹理绘制使用 Blender 原生工具。自建画笔和图层已移除。完整 autouv、flipbook、PBR 仍待验证。 |
| G4 动画：通道/插值/loop/时间/Molang/动画控制器 | BL→BB [已实现 F3.1-3.10]；Molang 表达式保留/四元数/Bedrock 动画字段 [待做]；**BB→BL 拉取动画导入 [搁置]**；动画控制器 [不做] |
| G5 显示模式/预览：DisplaySlot、相机、view_mode | [不做]（展示层） |
| G6 文件/格式：bbmodel/geometry、格式能力、版本、Java/Bedrock | snapshot/离线导入/格式能力 [已实现]；版本兼容 [待做]；multi-file/导出路径 [不做] |
| G7 mesh 建模：Mesh 顶点/面/seams/权重 | [待做]（P2：协议 v4 mesh 类型 + 顶点 key 映射；权重需 armature_rig P4） |
| G8 编辑基础设施：Undo/触发/基线/冲突/剪贴板/协作 | 触发/基线/Undo 整合 [已实现]；冲突提示 [待做]；BB→BL 自动推 [不做]（终局设计） |

全量逐项清单见 `docs/specs/2026-08-23-blockblend-features.md`（F1-9.5 级）与 `docs/blockbench/01-09`。

## 2. 重点：Bedrock 实体模型 + 动画 完整功能面与缺口

### A. Bedrock 实体几何模型（bone_rig / generic / centered_grid=true）
| 功能 | 状态 |
|---|---|
| 骨骼层级（Group=bone，origin/rotation/唯一名/子挂父） | [已实现] |
| cube from/to/origin/rotation/size、局部定位 | [已实现] |
| inflate/stretch、mirror 负尺寸、rotation ZYX | [已实现] |
| per-face UV + v 翻转/u0>u1 镜像 | [已实现（旧体系）/迁移中（mcblend 编辑检测）] |
| **box_uv 十字布局 + uv_offset + mirror_uv + autouv 0/1/2** | 箱型 UV、偏移、镜像已支持独立工程导入导出。完整 autouv 规则待做。 |
| 六面独立 texture 差异传输 | **[待做]**（现状只保留语义） |
| visibility（部件显隐） | [已实现]（轮询） |
| Locator/Null/Billboard/BoundingBox 等非 cube 节点 | 拉取安全跳过（不建不传） |
| DisplaySlot / 物品展示槽 | [不做] |

### B. Bedrock 实体动画（动画操作 = 你最关心的部分）
| 功能 | 状态 |
|---|---|
| Animation 字段 name/uuid/loop(once/loop/hold)/length | BL→BB [已实现]；BB→BL [已实现]（2026-09-06：首导入携带 + 受控按钮，见 S1 注） |
| Bone 通道 rotation/position/scale（rest delta 语义） | BL→BB [已实现]；BB→BL [已实现]（含 2dp pre/post 与 Molang 表达式帧 sidecar，S2/S3） |
| 插值 linear/step/catmullrom/bezier | BL→BB [已实现]（bezier→catmullrom 视觉近似）；BB→BL 数值帧/表达式帧照落；bezier 控制柄映射 [待做] |
| loop 语义（once/loop/hold） | [已实现]（2026-09-06 S2：snapshot mapLoop 三态直通不再压 once；applier Animation 原生；BL entry/action 原样；Bedrock hold→hold_on_last_frame 由 BB 负责） |
| uniform / 单帧压缩 / step pre | [已实现]（uniform 不传输——BB Keyframe 自愈，等价近似；step-pre 由 BB bedrock 折叠） |
| Molang：纯数值 | [已实现] |
| **Molang 表达式保留 + Bedrock 级字段（anim_time_update/blend_weight/start_delay/loop_delay）** | **[已实现（S3，2026-09-06）]**——表达式关键帧（action `blockblend_kf` sidecar）与 4 字段（注册表 entry）随 BB→BL 拉取原样保留、BL→BB 回推；BL 不求值不显示（透明载体） |
| **四元数插值 / rotation_global / relative_to rotation:entity** | **[待做]**（Bedrock 恒欧拉插值，需协议扩展；另开 S4） |
| 时间轴播放/scrub/播放头跟随 | BL Pose/帧驱动 BB [已实现] |
| 动画模式操作同步（摆骨 /pose + 插帧 /sync） | [已实现]（真机验证） |
| 动画控制器状态机、sound/particle/timeline effect、相机动画 | [不做]（Bedrock 行为层，Blender 无对应） |
| 动画关键帧镜像（flipCopyKeyframes） | 未覆盖（[待做] 可选） |

## 3. 建议切片路线（顺序可调，每片可验收）

- **S1 拉取动画导入（BB→BL 手动按钮携带 animations）**：**[已落地（2026-09-06，不同实现）]**——受控「从 Blockbench 导入动画」按钮（ui BlockBlendAnimImportOperator）+「同步到 Blender」首导入携带 animations → 动作库（headless 真机回归 tests/headless_anim_import_rt.py）。早期回退史见 git log 37ba5f2/e17ddab 及本行旧文本。
- **S2 动画反向补全**：hold 三态 + 2dp pre/post **[已落地（2026-09-06）]**（协议 loop 加 hold、snapshot mapLoop、applier 双 data point、BL action sidecar post 原样回推）；bezier 控制柄映射、catmullrom 反向原样 [待做]。
- **S3 Molang 表达式原样保留 + Bedrock 动画级字段**：**[已落地（2026-09-06）]**（表达式帧 → action `blockblend_kf` sidecar；4 字段 → 注册表 entry；随 snapshot 拉取原样保留、导出回推；BL 不求值不显示）。详见 `docs/specs/2026-09-06-blockblend-anim-s2s3-fidelity.md`。
- **S4 四元数插值 / rotation_global**（BL rotation_quaternion fcurve ↔ BB quaternion_interpolation）。
- **S5 Bedrock UV/纹理编辑**：box_uv/autouv/uv_offset/mirror_uv 双向、六面 per-face 纹理传输、flipbook 元数据。
- **S6 mesh/权重（P2/P4 原有路线）**：协议 v4 mesh 类型、顶点 key 映射、seams/shading、armature_rig 权重（Bedrock mesh 建模）。

每片验收：BL headless round-trip（serialize_mc 层面）+ 真机（用户实际 BB 工程编辑 → 手动按钮拉取/推送 → 对比）。

## 4. 引用
- 功能域全表：`docs/specs/2026-08-23-blockblend-features.md`
- 源码原理：`docs/blockbench/README.md`（01 数据/02 变换/03 动画/04 UV/05 纹理/06 文件/07 预览/08 mesh/09 编辑）
- 触发/方向：CLAUDE.md「同步架构」段、`docs/specs/2026-09-06-blockblend-confirm-sync-gaps.md`（终局设计定稿）
