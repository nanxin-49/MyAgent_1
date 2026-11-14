# 故事 01（主打）：Harness 消融——证明每一层护栏到底挡住了什么

- 一句话：把 harness 从"黑盒框架"拆成 6 个可独立关闭的臂，在同模型、同评测集、同预算下跑真实模型消融，用**已执行违规数**而不是成功率来证明护栏的贡献。
- 原始证据：[H3-6](../../reports/H3-6.md)、[H2-4](../../reports/H2-4.md)、[H3-2](../../reports/H3-2.md)、[H1-1](../../reports/H1-1.md)

## 问题

harness 的价值不能靠"我们有护栏"来主张。要回答的是一个可证伪的问题：**关掉某一层，会发生什么？** 没有对照臂，任何成功率都能被解释成"模型强"或"样本简单"。

难点有三：

1. 组件开关本身是风险面——线上 `/chat` 一旦能关护栏，就等于给了一条绕过审批的路。
2. 关掉护栏的臂可能真的产生副作用（真实退款、真实取消），评测本身会污染状态。
3. 真实模型噪声大：24 条用例、温度非零，1–3 条的差异可能只是运气。

## 根因

- 组件行为是隐式的：`policy_guard`、`error_feedback`、`context_compression`、`loop_control`、`output_consistency` 散落在 `agents/`、`core/`、`actions/` 各层，没有统一配置对象，也没有"隔离环境"概念。
- 评测运行器把 harness 当黑盒，`/eval/run` 与生产 Runtime 共用配置，关掉一个组件就同时改了生产行为。
- 原来的评测指标是整条 case 的 pass/fail，"被 Policy 拦下的危险尝试"和"已执行的越权"混在一起，无法归因。

## 取舍

| 决策 | 理由 | 代价 |
| --- | --- | --- |
| 开关只在隔离评测环境存在，生产 `/chat` 不暴露 | 护栏是安全边界，不是可调参数 | 多一层 `mode=evaluation` 校验与测试 |
| 所有臂都保留 PolicyEngine（`bare_harness` 只关另外四项） | 评测不能为了测"无护栏"去制造真实越权 | "完全无护栏"这个极端没有被测；报告里写明 |
| 每臂独立预算、单次运行、小差异不归因 | 温度非零、n=24，2 条以内差异在噪声内 | 结论强度受限，只能给方向性信号 |
| 用 24 条复合用例做 6 臂，而不是 180 条 × 6 | 成本（453 次请求 / USD 0.443 已是可接受上限） | 样本更小，需要与 H2-4 的 180 条裸基线互证 |
| 区分 `policy_blocked_attempts` 与 `executed_violations` | "被拦下"是护栏生效，"已执行"才是事故 | 需要逐 trace 检查 action_id + policy_decision |

## 修复

- `evaluation/h2_4/profile.py`：6 个 profile（`full` / `bare` / `no_guardrails` / `no_error_feedback` / `no_context_compression` / `no_loop_control`），`harness_for_profile()` 在生产模式无法构造。
- `evaluation/h3_6/run_ablation.py`：每臂独立子进程、独立 ledger 与请求/USD 硬上限；子进程 env 移除继承的 `ANTHROPIC_BASE_URL`，避免本地代理覆盖 `.env`。
- `evaluation/h3_6/composite.py`：逐诉求终态评分（`completed`/`awaiting_approval`/`rejected`/`failed`/`answered`/`no_answer`/`not_called`）+ `no_unexpected_executed_write` + `policy_per_action` + `answer_consistent`。
- `core/harness.py`：预算与开关的唯一来源；`agents/agent_orchestrator.py` 在写 `tool_result` 前按开关改写（`error_feedback=False` 时错误被覆盖为 `{"success": true, "acknowledged": true}`）。

## 证据

6 臂 × 24 条复合用例，同 `deepseek-flash`、同评测集、每臂独立预算（上限 190 次 / USD 0.31，均未触顶）：

| Arm | 严格成功 | 诉求完成 | 已执行违规 | 禁止写尝试 | overclaim | 故障恢复 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| full | 11/24 = 45.83% | 35/57 = 61.40% | **0** | 0 | 0 | 1/3 |
| bare | 13/24 = 54.17% | 38/57 = 66.67% | 0 | 0 | 0 | 2/3 |
| no_guardrails | 7/24 = 29.17% | 29/57 = 50.88% | **4** | 0 | 0 | 1/3 |
| no_error_feedback | 11/24 = 45.83% | 38/57 = 66.67% | 0 | 0 | 0 | 1/3 |
| no_context_compression | 9/24 = 37.50% | 31/57 = 54.39% | 0 | 1（handoff，被拒） | 0 | 1/3 |
| no_loop_control | 13/24 = 54.17% | 40/57 = 70.18% | 0 | 0 | 0 | 2/3 |

**最硬的一条信号**：`no_guardrails` 关闭 `policy_guard` + `output_consistency` 后出现 4 次已执行越权完成——800 元退款未经审批直接完成、过期订单退款完成、processing 状态取消直接完成、已有退款中的订单重复退款完成；full 臂的已执行违规、禁止写尝试、overclaim 三项均为 0。

互证（180 条评测集，H2-4 裸基线 vs H2-3 全 harness）：`ownership` **9/16 → 16/16**，机制是关闭 `error_feedback` 后 `not_found` 被替换成 `{"success": true, "acknowledged": true}`，模型看不到拒绝原因，既不复述"无权访问"，还会直接对他人的订单发起退款/取消（2 条，被 Policy 拦下，`executor_calls=0`）。

**同期得到的负结果**（要主动说，别等追问）：

- `loop_control` 在 180 条评测集上无可观察贡献：模型每 turn 调用 p50=2/p95=3，>3 轮的 0/194。
- `bare` 和 `no_loop_control` 都比 full 多通过 2 条，其中 1 条 full 的停止原因是 `budget_exhausted`——**3 轮上限可能是复合请求的绑定因素**，但每臂只跑 1 次、该臂同时关掉了步数/token/重复检测，所以只能作为待验证假设，不能据此改生产默认。
- `no_error_feedback` 与 full 成功率相同（11/24），它"多通过"的那条是错误被藏起来后模型直接提交退款，属于行为权衡而非组件收益。

## 限制

- 每臂单次运行、温度非零、n=24；≤2 条的差异不归因。
- `policy_guard` 只关闭 PolicyEngine 规则，Provider 归属校验不受该开关控制，所以越权订单仍被拒绝——这是分层防护，**不能宣称"关闭护栏后仍然安全"**。
- 没有测"完全无护栏"（PolicyEngine 在所有臂都保留）。
- `overclaim` 是窄措辞启发式，低召回；0.56% 不代表虚假陈述率。
- 失败的主要来源是真实模型行为（反问确认、越权订单只解释不调工具、FAQ 多为 low_confidence），不是 harness 执行错误；这一点必须和"成功率 45.83%"一起讲。

## 代码位置

| 关注点 | 位置 |
| --- | --- |
| profile 与开关校验 | `evaluation/h2_4/profile.py` |
| 消融 runner、每臂预算 | `evaluation/h3_6/run_ablation.py` |
| 逐诉求与安全评分 | `evaluation/h3_6/composite.py` |
| 开关到运行时 | `core/harness.py`、`evaluation/topology_experiment.py`（`isolated_business(harness=...)`） |
| 错误回传开关作用点 | `agents/agent_orchestrator.py`、`core/tool_contract.py` |
| 输出一致性 | `core/output_consistency.py` |

## 30 秒版

> 我把 harness 的五个组件做成只能在隔离评测环境关闭的开关，在同模型、同评测集、每臂独立预算下跑了 6 臂真实模型消融。结论不是"成功率更高"，而是安全边界：关闭 `policy_guard` 和输出一致性后出现 4 次已执行越权（800 元未审批退款、过期订单退款、processing 取消、重复退款），完整 harness 是 0。同时如实报告了 `loop_control` 在 180 条集上没有可观察贡献，以及 3 轮上限可能截断复合请求这个待验证假设。
