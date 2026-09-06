# BlockBlend 以 mcblend 为参考，不内嵌（2026-09-06，修订）

用户决定：**mcblend 只作为本项目的代码参考**——研究其已实现的建模/导入/导出
思路，在本项目自己的数据结构/协议上移植可用算法；**不把 mcblend 打包进插件、
不进运行路径、不做运行依赖**。本项目保持自研、可离线 pytest（不依赖真 bpy）。

## 定位
- mcblend（Nusiq，MIT）源码 = 参考实现：读它了解"某个 Bedrock 模型/动画操作该
  怎么做才算对"（空体↔armature 构建、pivot/UV 语义、pose 采样与第 0 帧基准、
  插值检测、属性存哪）。
- 用法：需要时本地 `git clone`（或已有 /tmp/mcblend）查阅 → 提炼可移植算法 →
  用本项目的数据结构（blockblend_* 属性、animlib 注册表、serialize_mc / payload）
  实现为**纯、可离线测**的模块。
- 现状已如此：`jsonimport`/`serializer`/`serialize_mc`/`mcimport` 的注释即标注了
  "mcblend 式/原版"血统，是移植不是拷贝。

## 已从参考得到的对齐（沿此继续）
1. **动画库 = armature 上的注册表**（对 mcblend `armature.mcblend.animations`
   的实现；我们实现为 armature `blockblend_anims` JSON）→ 已落地
   `animlib` v2（见 commit 426bfb6）。
2. **切换/帧范围语义**：切走存 scene 范围回 entry、切回套 stored frames
   （对 mcblend save/load_animation_properties）；我们加了 scene-owner 规则防
   盖导入帧长。
3. 待移植候选（需要时对照参考实现增量做，逐个加 headless RT）：
   - **pose→BB 动画采样**：参考 mcblend `AnimationExport` 的"第 0 帧基准 +
     视口 pose 采样 + 插值检测/强制模式"，看我们 `serialize_mc` 采样还缺什么
     （IK/物理/平滑）；在自己的采样里补齐，不引入 mcblend 包。
   - **模型导入**：参考 mcblend `ImportGeometry.build_with_armature` 的空体→
     armature 转换与 UV 语义，核对我们的 `GeometryImport` 是否一致。
   - 长期：属性/数据模型是否进一步贴近 mcblend 官方模型（非移植目标则保持
     blockblend_* 自研存储）。

## 不做
- 不 vendor、不 git submodule、不要求用户装 mcblend、不在 blender_addon 里
  新增可运行依赖。
- 不整段拷贝 mcblend 文件进项目（含其子模块 sqlite_bedrock_packs /
  better_json_tools）。
- **不把 pose 采样改成 mcblend 的整树全局烘焙**（跨骨并集时刻、约束/IK 带动
  骨也烤进 payload）——用户 2026-09-06 明确：只导出 Blender 里有关键帧的
  骨头/帧。契约回归 `tests/headless_anim_authored_rt.py` 锁定（含约束带动但
  无自身关键帧的同步骨必须不进 payload、无中间补帧）。

## 测试策略
- 保持 offline 纯逻辑可测（无 bpy）；headless 真 Blender 只在验证
  移植后的行为时跑。
