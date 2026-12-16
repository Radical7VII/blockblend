# Blender 与 Blockbench 双端实测

测试环境为 macOS、Blender 5.1.2 和 Blockbench 5.2.4 桌面版。测试在独立实例中操作副本，比较原生 Blockbench 场景和 Blender 求值后的姿态。所有数值只代表下列样本，不代表游戏运行时或所有 Blockbench 格式。

## 纯 Blender 原生建模和插帧

这组测试从 Blender 自带的立方体和骨架开始。每条动画为 24 FPS、1 秒，在 Blender 对第 1 到 25 帧每隔四分之一帧求值一次，共 97 个时刻。Blockbench 分别打开 `.bbmodel`，以及 `.geo.json` 和对应的 `.animation.json`，在相同时间用原生动画预览求值。

每次采样都将 Blender 立方体八角的世界坐标按 `(-X, Z, Y) × 16` 换算为模型像素，对照 Blockbench 中由网格世界矩阵变换后的顶点。每个角取对端最近顶点的欧氏距离，表中记录全部时刻、全部角的最大值。三维位置误差与屏幕像素、纹理色差无关。

| 样例 | 主要操作 | .bbmodel 最大偏差 | 基岩版文件最大偏差 |
|---|---|---:|---:|
| Native-Cube | 在真实窗口按五次 `I`，位移、旋转和缩放 | 0.001501 | 0.001501 |
| Native-object | 偏心原点、非零初始角、非均匀缩放 | 0.001148 | 0.001148 |
| Native-pose | 原生骨架、骨骼父级、姿态关键帧 | 0.000997 | 0.001299 |
| Native-Step | 第 7、15、25 帧常量插值跳变 | 0 | 0 |

示例包的 `Native-Cube.blend` 可以直接播放和编辑。随包的 `Native-Check/native-report.json` 记录了每个时间点的最大偏差。同目录的 `.source.json` 是 Blender 的八角坐标，`.project.world.json` 和 `.bedrock.world.json` 分别是 Blockbench 两种加载方式的结果。采样编号除以 96 即为秒数。比较范围限于这四条动作和指定时刻。

原生物体的位移、旋转和缩放曲线留在 Blender 里，导出时按实际运动自适应采样。Blender 的常量插值在到达新关键帧时切换，Blockbench 的双值帧在该时刻会显示前值。导出器对这种跳变使用前一帧的阶梯插值。原有 Blockbench 双值轨道仍按源数据保存。

## Kipfel 动作

Kipfel 的原工程为 Bedrock 格式，含 239 根骨骼、937 个方块和一个 10 秒的 24 FPS 循环动作 `pre_parallel0`。61 条轨道、63 个关键帧都在第 0 秒。动作主要通过 Molang 切换配件和表情，默认没有测试变量，所以单独播放几乎静止。实测分开保存了四份工程。

| 工程 | 用途 |
|---|---|
| `Kipfel-Original.blend` | 原动作，空输入，用于确认默认行为 |
| `Kipfel-Controls.blend` | 打开 3D 视图 **N → Molang**，手动切换猫、帽子、表情等 21 项控件 |
| `Kipfel-Preview.blend` | 原动作，两端加载同一份 `vars.txt`，18 行测试输入随时间变化 |
| `Kipfel-Motion.blend` | 在 Blender 副本上增加头部、双臂和身体曲线，右侧 Blockbench 回读导出的 `Motion.animation.json`，取前 5 秒 |

`Kipfel-同光照双端实测.mp4` 的左边用 Blender Cycles 和 Blockbench 光照节点，右边用 Blockbench 原生视口。前 10 秒为原动作加测试输入，后 5 秒为追加运动。视频每秒 24 帧，数值核对额外包含每段结束时刻。另两段视频保留 Blender 实体着色视口效果。第三方模型与帧数据单独交付，不在通用插件包或仓库内。

### 位置和尺寸

每个时刻读取所有骨骼的世界矩阵。转换坐标系后分别比较平移和左上 3×3 矩阵。每隔 12 帧和结束时刻比较全部方块的世界轴对齐包围盒。按骨骼名和方块 UUID 对齐，表内是所有分量的最大绝对差。一个模型像素为 1/16 Blender 单位。

| 对照组 | 时刻数 / 包围盒时刻数 | 骨骼位置（模型像素） | 旋转缩放矩阵分量 | 方块边界（模型像素） |
|---|---:|---:|---:|---:|
| 默认输入，Blender 对原工程 | 241 / 21 | 0.000005464 | 0.000010 | 0.001000214 |
| 动态输入，Blender 对原工程 | 241 / 21 | 0.000007753 | 0.000010 | 0.001000214 |
| 追加动作，Blender 对 Blockbench 回读 JSON | 121 / 11 | 0.000021928 | 0.000010 | 0.001000214 |
| Blender 导出完整工程，在 Blockbench 重开对原工程，默认及动态各一遍 | 各 241 / 21 | 0.000007166 | 0.0000004355 | 0.000007629 |
| Blender 导出原动作 JSON，在原模型中移除原动作后回读，默认及动态各一遍 | 各 241 / 21 | 0 | 0 | 0 |

包围盒的最大差出现在零厚度面片。Blockbench 的 [Cube.updateGeometry](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/outliner/types/cube.js#L1194-L1211) 对相等的两个端点临时扩出 0.001。Blender 保留可编辑的零厚度。零缩放的处理也会带来约 0.00001 的矩阵分量差。五条未匹配骨骼的轨道保留在工程中，回读没有多出空骨骼。

原模型调用的 `ysm.second_order` 在未安装扩展的 Blockbench 5.2.4 中实测为 0。对照时关闭 Blender 的实验弹簧选项。这里没有验证 YSM 在游戏里的头发物理。

### 渲染画面

对同机位、同正交比例、无辅助线的原始透明 PNG 取居中的 558 × 658 区域。每个时刻将透明度不低于 128/255 的像素记作模型，计算两端轮廓交并比。在两边都属于模型的像素上计算 RGB 每通道平均绝对差，最后对时刻求平均。不使用视频压缩后的画面，不统计空白背景。

| 样本 | 平均轮廓交并比 | 最低轮廓交并比 | 平均 RGB 绝对差（0 到 255） |
|---|---:|---:|---:|
| 原动作加测试输入，241 个时刻 | 99.7298% | 99.6272% | 1.3372 |
| 追加动作，121 个时刻 | 99.7394% | 99.6464% | 1.2911 |

两端渲染器在边缘采样、透明面和重叠面上有差异。数值相近不等于逐像素相同。交并比衡量轮廓重合程度，骨骼误差和 RGB 差分别衡量内部运动和颜色。

## 负尺寸验证

- Kipfel 的 24 个负尺寸方块均为三轴反向并带负 `inflate`。静止姿态下核对 576 个面角，Blender 对原工程的顶点最大单轴差为 0.000003664 个模型像素，回读完整工程后为 0.000003621，UV 最大差都为 0。
- `SignedCubes` 和 `SignedFront` 使用相同的 12 个非对称贴图方块，分别验证默认双面和仅正面。第一排为正尺寸、单轴负 X、负 Y、负 Z。第二排为双轴和三轴反向。第三排为负尺寸负膨胀、正尺寸内缩，以及两个跨零案例。每种面向的 288 个角 UV 和顶点都对上原版，导出后在同一 Blockbench 实例版本回读，图像文件与各自的原始样本一致。
- `SignedBoxes.bbmodel` 验证 Box UV、镜像和负小数尺寸。Blockbench 预览为防串色给每条边留出 1/64 纹理像素，Blender 保留可编辑的原始 UV。工程回读后所有角 UV 与对照 PNG 均一致。打开 Blender 样本按 F12 可核对渲染。切到场景光照后明暗会随灯光变化。

## 嵌套控制器和效果

Kipfel 原模型没有控制器、粒子和声音轨。因此这部分用原创 `Orbit-FX.blend` 在 Blender 的实际窗口单独验证。父图进入和退出子图、手动触发、恢复姿态、动画时间轴和控制器播放均已测试。7 秒示例有 168 帧，记录到 8 次声音事件，单帧最多 80 个粒子。播放时验证了 AUD 句柄的运行状态和播放位置。示例视频的声音按记录的事件时刻混入原 WAV，未录制系统输出。

通用包中的 `Orbit-FX.bbpose.json` 来自 Blockbench 5.2.4 的逐帧采样菜单。对照 `Orbit-FX.report.json` 可复核 `animation.orbit.wave` 的 37 个时间点、8 根骨骼和 40 个方块。骨骼位置最大单轴差约 0.00000227 个模型像素，包围盒最大单轴差约 0.00000342。

```bash
blender -b --addons blender_addon Orbit-FX.blend --python-exit-code 1 -P tools/blockblend_cli.py -- compare-pose Orbit-FX.bbpose.json -o orbit-check.json
```

## 换一个工程重复采样

1. 在 Blockbench 桌面版的插件窗口选择从文件加载 `tools/blockblend_capture.js`。它是离线采样插件，可以单独使用。进入动画模式，暂停时间轴，只启用一个动作，确保骨骼名唯一。
2. 用菜单 **文件 → 导出 → BlockBlend 逐帧采样**，或在操作搜索里输入「BlockBlend 逐帧采样」。选择帧率、时长、包围盒间隔，保存为 `walk.bbpose.json`。方块 UUID 不相同的模型把间隔设为 0，只比较骨骼。
3. 在 Blender 使用同一模型、同一测试变量和相同的动作。保存为 `rig.blend`，启用已安装的插件，在包含 `tools` 的目录执行以下命令。

```bash
blender -b --addons blender_addon rig.blend --python-exit-code 1 -P tools/blockblend_cli.py -- compare-pose walk.bbpose.json -o report.json
```

4. 多骨架用 `--armature`，动作改名后用 `--action`。报告中的 `maxima` 列出最大差、对象名和时刻，`frames` 记录各时刻最大差，`missing_inputs` 列出需要检查的外部查询。命令不改写工程。相机相关查询需要校准两端相机，随机数和依赖连续输入的脚本需要另外控制初值。
5. 核对导出质量时，在模型副本里先移除旧动作，再读入 Blender 输出的 `.animation.json`，或直接打开新的 `.bbmodel` 重新采样。将同一份 Blender 工程与新样本比较。

安装和界面步骤见[动画工作流](animation-workflow.md)。
