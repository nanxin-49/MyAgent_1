# 面试材料（H5-4）

本目录把已验证的工程结论转成对外可用的表述。**所有数字都来自 `docs/reports/` 与 `evaluation/reports/` 的原始报告，不新增真实模型调用。**

## 统一口径

> 在指定模型（`deepseek-flash`）与模拟业务后端环境下，N 个任务、M 次真实请求，严格成功 P/M。

必须同时说清三件事，缺一条就不要说这个数字：

1. **模型**：`deepseek-flash`，温度非零，单次运行。
2. **后端**：商城/支付/退款执行/人工交接都是模拟后端。
3. **样本**：N 条用例、M 次请求、是否 k 次重复。

## 文件

| 文件 | 用途 |
| --- | --- |
| [resume-bullets.md](resume-bullets.md) | **项目总述**（简历项目块 5 行 / 90 秒口述版 / 四条线衔接）+ 简历条目 4 条 + 备选 3 条，附数字出处 |
| [stories/01-harness-ablation.md](stories/01-harness-ablation.md) | 主打故事：harness 消融 |
| [stories/02-composite-after-sales.md](stories/02-composite-after-sales.md) | 一句话多诉求售后 |
| [stories/03-approval-interruption-recovery.md](stories/03-approval-interruption-recovery.md) | 审批中断与崩溃恢复 |
| [stories/04-action-success-memory-failure.md](stories/04-action-success-memory-failure.md) | 动作已成功但 Memory 写失败 |
| [stories/05-identity-idempotency-handoff.md](stories/05-identity-idempotency-handoff.md) | 身份/幂等顺序与转人工误触发 |
| [faq.md](faq.md) | 常见追问的 30 秒回答 |

## 使用建议

- **简历**：先放 `resume-bullets.md` 第 0.1 节的项目块（5 行），再从 4 条主线里挑 2–3 条，工程化那条可压成一行。
- **面试**：开场用 0.2 的 90 秒口述版介绍整个项目，再用 0.3 的过渡句切到具体故事；01 必背；02/03 至少各背一个时序；04/05 用于回答“你怎么处理不一致/越权”。
- **不要背数字**：背「哪个数字、在什么口径下、误差多大」。被追问时打开报告念原表，比记错强。

## 禁止表述

以下说法一旦出现，就与项目证据矛盾：

| 不要说 | 实际边界 |
| --- | --- |
| 企业级 / 生产可用 / 高可用 | 单实例、进程内锁、无 TTL、无分布式锁 |
| 真实支付 / 真实退款到账 | 全部是模拟后端；`completed` 只表示模拟命令完成 |
| 成功率 83.33% 是产品成功率 | 那是 300 case-runs（180 条全量 + 关键路径 60 条 × 2 次额外）在指定模型上的一次运行结果；180 条全量本身是 79.44% |
| 确定性层 `task_success=1.0` 是模型能力 | 确定性层工具由脚本给定，模型指标为 `None` |
| 语义检索效果更好 | H2-5 结论是负面的：Recall 没赢 B0，只是误报更低；生产未切换 |
| 关闭护栏仍然安全 | `no_guardrails` 出现 4 次已执行越权；Provider 归属校验不在该开关内 |
| 多轮/多 Agent 带来收益 | T10 中 Single 与 Multi 同为 24/30，Single 延迟与调用数更低 |
| 关闭错误回传更好 | 那只是把错误藏起来，模型因此直接提交退款 |

## 证据层级（被问“数据怎么来的”时先答这个）

| 层级 | 项目例子 |
| --- | --- |
| 确定性 / Fake SDK | 180 条评测集确定性层、H3-2 恢复 5/5、H3-6 复合 24/24 |
| 真实 Redis / Chroma | H4-1/H4-2 live（真杀进程）、H2-5 检索、Memory live |
| 真实模型 | H2-3 180 条、H2-4 基线、H3-6 六臂消融 |
| 真实 HTTP E2E | H1-1 九场景、T11 18/18 |

不同层级数字不混写；确定性层通过不证明模型能力。

## 产出状态（H5-4）

本目录 7 个文件已按 `CARTCARE_PLAN.md` 的 H5-4 定义写完，全部数字取自 `docs/reports/`、`evaluation/reports/` 与只读归档材料，本轮未新增任何真实模型调用。

| 文件 | 状态 |
| --- | --- |
| `resume-bullets.md` | 4 条主打 + 3 条备选，逐条附数字出处 |
| `stories/01`~`05` | 五个故事，按「问题 → 根因 → 取舍 → 修复 → 证据 → 限制」+ 代码位置 + 30 秒版 |
| `faq.md` | 15 条追问 |

本轮验证：`pytest` 800 passed / 12 skipped（HEAD `ebd8478`）、Node 12 passed、`git diff --check` 通过。完整证据见 [H5-4](../reports/H5-4.md)。
