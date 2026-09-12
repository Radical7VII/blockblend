> 2026-09-12 勘误：本文把 `undo_post` 当作操作确认通知的描述已被真实运行验证否定；确认门控依赖 modal 结束检测。最新完成项与剩余边界见 [本次审计](2026-09-12-confirm-sync-audit.md)。

# BlockBlend「confirm 式同步」缺口分析（方向层 + 功能域层）

- 日期：2026-09-06
- 背景：BL→BB 已实现「只在 Blender 编辑 confirm/cancel 后同步」（模态门控 + undo_post 提交触发，见 `docs/blender/01-operator-edit-lifecycle.md`）。本文从该 confirm 概念出发，盘点 Blockbench 端还有哪些功能没有这种「提交即同步」。
- 结论一句话：**confirm 门控目前只接了 BL→BB 一个方向；BB→BL 整条是手动，Blockbench 端没有任何功能在用 confirm 式自动同步。**

> **用户终局设计（2026-09-06 定稿）**：自动同步**只**走 BL→BB 且**只增量**；
> Blockbench **永不自动推回 Blender**；BB→BL 只在 Blender 插件手动按
> 「同步到 Blender」按钮发生；**全量同步也一律靠按钮**（开启开关 = 一次全量建立
> 增量基线 / 手动按钮），不通过自动同步。因此本文 §1 的「恢复 BB→BL finished_edit
> 自动推」及 §4 建议路线 1 **已被用户否决，不作实现**；`blockbench_plugin/index.ts`
> 里保留的 `markDirty/detectAndPush/pushSnapshot` 与 `receiver.py` 仍为不可达死代码
> （勿再接回）。

## 0. confirm 模型（两端的"提交"信号）

| 端 | 确认提交信号 | 语义 |
|---|---|---|
| Blender | 编辑算子推 undo 步（`undo_post`） | 一次 modal 编辑（G/R/S/gizmo）在 confirm/cancel 收尾时一步 undo；拖拽中无 undo 步 → 中间态不触发 |
| Blockbench | `Undo.finishEdit → finished_edit` 事件 | 一次拖动/编辑（进入 Undo 历史）= 一次事件（`docs/blockbench/09-edit-infra.md` §2.2/§8） |

两端同构：**「确认提交」= 进一次 undo 步 = 一次事件**。理想状态是两条方向都按此门控；现状只有 BL→BB 一条。

## 1. 方向层缺口（最大）：BB→BL 整条没有 confirm 自动同步

- **现状**：BB 编辑确认后不自动去 Blender，只能点「同步到 Blender」手动拉取（`GET /snapshot`）。这是 2026-08-18 用户决策：BB 端不再自动推回 BL。
- **代码仍在（潜在复用）**：`blockbench_plugin/index.ts` 保留 `markDirty / detectAndPush / pushSnapshot`、增量基线 `sentFps`、单调 `seq`、`projectEpoch/applyEpoch` 作废在途、退避重试——唯独监听器没接（`editListener/loadListener/newProjectListener = null`，index.ts:377-417）。`receiver.py`（BL :32457 收 `POST /sync-reverse`）也未启动。
- **可行性**：BB 的 confirm 与 BL undo 步同构（几何/动画/层级/UV 编辑都走 Undo → finished_edit）。当初回退的双向回声死循环，靠两端各自的回声基线应可终止：
  - BL 侧 ack 基线（`_last_acked_fp`）+ 刚加的 confirm 门控，不把自己 apply 的结果当编辑重推；
  - BB 侧 apply 后重置 `pushBaseline/sentFps`，不把自己 apply 的结果当编辑重推。
  - 真并发冲突（两端同时改同一对象）仍是 LWW（后确认者赢），不是回声——这是需要 F9.3 冲突提示的范畴。
- **恢复前需端到端验证**：双向回声收敛（apply 结果不互推）+ 同对象并发 LWW 行为。

## 2. 功能域层缺口（即使有通道，这些 BB 功能还没同步）

| 功能域（源码文档） | 有 finished_edit confirm？ | 现状 | 缺口 |
|---|---|---|---|
| D8 网格建模：mesh 顶点/面/seams/权重（08） | 是 | 完全无同步 [待做] | 协议 v4 mesh 类型 + 顶点 key 映射 + UV 岛 |
| D5 纹理：flipbook / 图层 / PBR 材质组（05） | 图层合成是；flipbook 无参数化编辑 | [待做] | 拆帧/元数据、位图反向传输 |
| D4 per-face 六面贴图（04 §2） | 是 | 只「保留语义」不传差异 | 协议六面材质字段 |
| D3 动画反向导入（BB→BL keyframe） | 是 | **[已回退 2026-09-06]**（animations 拉取透传随 BB→BL 更改集整体废弃移除，`_P_ANIMATIONS` 回到休眠） | 要恢复按 S1 整条重做 + 真机复验（历史「只有起始第一帧」曾指向 BB 快照 rotation 通道） |
| D3 Molang 表达式 / 四元数插值 | 是 | 只同步纯数值 | F3.6 / F3.8 |
| D4/F5 纹理编辑检测（BL→BB 换材质） | — | serialize_mc [迁移中] | F4.1 / F5.5 从材质槽/节点反提取 |
| D4 box_uv 重建 | 是 | [待做] | 拉取按十字布局重建六面 UV |

明确不做（原理性排除，confirm 模型也覆盖不到也无需覆盖）：DisplaySlot/相机/视图（D7）、动画控制器状态机（F3.9）、multi-file scope（F1.5）、NLA 多轨道（README）。

## 3. 原理性硬边界（两端相同，confirm 模型覆盖不到）

**不走 Undo 的修改**没有 `finished_edit` / undo 步 → 永远没有 confirm 信号：

- Blockbench：控制台/脚本直改属性、**纹理像素画笔**；
- Blender：脚本/API 直改、纹理绘制（CLAUDE.md 已记「不走 Undo 的修改不触发」）。

要覆盖只能靠内容指纹轮询，与「只在 confirm 同步」原则冲突。纹理画笔是天然盲区。

## 4. 建议路线

1. **最大杠杆 = 恢复 BB→BL finished_edit 门控自动推**：代码现成，接监听器 + 双向回声端到端验证；一次让 BB 所有进 Undo 的功能获得与 BL 对称的 confirm 同步。需放开 2026-08-18 决策（人肉拍板）。
2. 功能域缺口按现有 P0–P4 分期补（P2 mesh、P3 纹理、D3 反向等，见 `2026-08-23-blockblend-features.md` 分期）。

## 5. 相关索引

- 触发/基线/回声现状：CLAUDE.md「同步架构」段、`2026-08-23-blockblend-features.md` §D9/F9
- BL confirm 门控：`docs/blender/01-operator-edit-lifecycle.md`
- BB 事件模型 / finished_edit：`docs/blockbench/09-edit-infra.md` §2.2、§8
