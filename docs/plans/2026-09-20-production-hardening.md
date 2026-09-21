# BlockBlend 生产化推进计划

日期：2026-09-20

目标：Blender 作为高效率创作环境，Blockbench 作为 Minecraft 语义与最终效果确认端。Blender 不直接承诺完整复刻游戏客户端，而是把求值后的姿态转换成 Blockbench/Minecraft 可理解的数据。

## 已落地的稳定性基线

- 拉取的新 armature 自动成为场景的活动模型。
- 多模型场景可以在 BlockBlend 面板显式选择活动模型；选择随 `.blend` 保存。
- 完整几何/动画序列化、Pose Preview、动画库面板共用同一活动模型选择规则。
- 显式选择失效时按当前活动 armature、首个受管理模型安全回退，不会把未管理 armature 推送到 Blockbench。

## 近期优先级

### P0：生产工作流稳定

1. 工程绑定：为 Blender 场景和 Blockbench 工程增加目标工程 ID、session 和 revision；过期请求返回可恢复错误，不静默覆盖。
2. 活动模型：补充“替换当前模型”操作，避免重复拉取后无法判断用户要编辑哪一套（已落地为可保存选项，默认关闭）。
3. 失败恢复：发送 ACK 带 revision，处理“对端已应用但本端超时”的幂等重试。
4. 生产诊断：面板显示活动模型、工程 ID、最后确认 revision、待发送对象数和最后错误。
5. 方向门控：反向接收端只接受 `source=blockbench`，误路由的正向 payload 直接拒绝（已落地）。

### P1：Mcblend 语义覆盖

1. 从当前 cube UV 层反推六面 UV/rotation，替换 mcblend 场景目前只读导入存值的路径（已落地；非 cube UV 与材质槽仍待补齐）。
2. 支持 per-face texture 到 Blender 多材质槽的映射（已加入可选面级纹理字段；单材质对象仍保留 BB 面纹理，避免破坏信息）。
3. 以 Mcblend 的 frame 0 rest、Active Action/NLA 收集、求值姿态采样和插值规则建立跨端 golden tests；已修复不可直接映射通道的整数帧烘焙漏采样，并加入纯函数回归测试；Blender 4.4+ 多 Action Slot 采样已统一切换并恢复 slot。
4. 完善 Catmull-Rom、step、loop/hold 和 Molang sidecar 的预览提示。

### P2：高效预览

1. 增加 Minecraft Animation Evaluator，导出和预览使用同一套 rest/delta、父子空间和时间规则。
2. Blender 视口显示“Minecraft 采样预览”模式；普通 Blender 预览仍保持可用。
3. 增加每帧采样差异检查，显示 Blender 当前姿态与导出姿态的最大误差。

## 不变的设计约束

- Blockbench→Blender 仍是用户主动拉取，避免双向自动推送回声。
- payload 的跨端引用始终使用稳定 ID，不使用名字作为身份。
- Mcblend 和 Blockbench 用作行为参考与测试 oracle，不把 Blockbench GPL 源码直接复制进本项目。
- 复杂 IK、约束和物理先在 Blender 求值，再烘焙成 Minecraft 支持的关键帧。
