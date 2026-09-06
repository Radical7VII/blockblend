"""vendored third-party packages（不自动 import/register，仅真 Blender 里按需 import）。

- `mcblend`（MIT © 2020 Artur D./Nusiq，https://github.com/Nusiq/mcblend）：
  本项目建模/导入/导出的基座。2026-09-06 clone 自 master（tree
  sha 3c603712），仅含运行时包 mcblend/，LICENSE 见 vendor/mcblend/LICENSE。
  子模块依赖一并 vendor：
  - `operator_func/sqlite_bedrock_packs`（github.com/Nusiq/sqlite_bedrock_packs_core，
    @b4380ad）
  - 其下 `better_json_tools`（github.com/Nusiq/better_json_tools_core，@c0c9598）
  升级方式：整目录替换后重跑
  `/Applications/Blender.app/Contents/MacOS/Blender --background --factory-startup
   --python <vendor 导入冒烟脚本>`。

用途路线（见 docs/specs/2026-09-06-blockblend-mcblend-base.md）：
- B：模型导入（同步到 Blender / 文件导入）改走
  mcblend.operator_func.importer ModelLoader + ImportGeometry.build_with_armature；
- A：BL→BB 动画导出采样改走 mcblend AnimationExport；
- C：属性模型对齐 mcblend 官方属性（最终删掉 blockblend_* 平行存储）。

offline pytest 不加载本包（顶层 import 需真 Blender 的 bpy）。
"""
