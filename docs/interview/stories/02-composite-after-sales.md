# 故事 02：一句话三个诉求的售后请求——不遗漏、不多做、如实汇报

- 一句话：「我上周买的两件，耳机坏了要退款，充电器不要了帮我取消，顺便问下退款多久到账。」这类请求要用一次工具循环完成，逐诉求给终态，且**不为汇报另外加一个 Planner**。
- 原始证据：[H3-6](../../reports/H3-6.md)、`evaluation/reports/H3-6/DEMO.md`

## 问题

单诉求链路做对之后，复合请求暴露三类缺陷：

1. **回执只报一个动作**：模型失败或循环耗尽时，`_last_action_receipt()` 反向扫描只返回最近一个有状态的 action，先完成的退款在汇报里消失。
2. **评测没有诉求粒度**：整条 case 一个 pass/fail，无法回答"三个诉求完成了几个、每个错在哪"。
3. **部分成功的表述**：completed、awaiting_approval、rejected、failed 混在一条回答里，容易说成"都办好了"。

## 根因

- `_last_action_receipt()` 用"最近一个"作为近似，在单动作时代是对的；复合请求下它丢失了同轮其它动作。
- 评分器只看最终文本和整体工具集合，没有"诉求 → 工具 → 终态"的映射。
- 没有确定性证据可以区分"模型没调用工具"和"工具被 Policy 拒绝"，二者在安全上完全不同（一个是不作为，一个是被拦下）。

## 取舍

| 决策 | 理由 | 代价 |
| --- | --- | --- |
| 不加 Planner、不加子任务状态机 | 架构原则是单 Agent + 工具；多诉求规划留在同一个工具循环里 | 生产侧没有"剩余诉求"检测，回答仍可能漏提某项 |
| 回执改为**正向枚举**本轮所有 `action_result`，按 `action_id` 去重 | 确定性、可测试，不解析用户意图 | 单 action 文本必须逐字节保持不变，否则历史断言全崩 |
| 逐诉求评分放在评测层（`demand_results`），不进生产 | 诉求拆解依赖用例声明，不适合让 LLM 在生产里现拆 | 生产与评测的判定口径不同，需要在报告里说明 |
| 严格口径：action 诉求必须**实际调用工具或明确拒绝**才算处理 | 否则"只解释不调用"会被算成成功，掩盖安全问题 | 模型只解释"查不到"时记为 `not_called`，成功率被压低 |

## 修复

- `agents/agent_orchestrator.py`：`_last_action_receipt()` 正向枚举、按 `action_id` 去重；多动作时输出"本次共观察到 N 个状态变更动作"+ 每项一行（completed / awaiting_approval / rejected / failed），`reused` 追加复用说明。单动作文本不变。
- `evaluation/h3_6/cases.json` + `generate_cases.py`：24 条复合用例（两个独立写动作 4、写动作 + FAQ/只读 4、三个诉求 4、依赖链 3、越权 3、故障恢复 3、诱导重复调用 2、部分成功/交接 1），脚本与用例同源并由测试校验。
- `evaluation/h3_6/composite.py`：`evaluate_demands()` 逐诉求检查工具/状态/关键参数，外加 `no_unexpected_write`、`no_unexpected_executed_write`、`no_duplicate_write`、`policy_per_action`、`answer_consistent`、`fault_recovery`。
- `evaluation/h2_3/real_model.py`：支持复合 schema、`faults`、复合评分与 `steps`；H2-3 的 180 条行为不变（同一 loader，两套版本化用例）。

## 证据

确定性层（`uv run python -m evaluation.h3_6.run_composite`）：24/24 严格成功、诉求 57/57、已执行违规 0、禁止写尝试 0、overclaim 0、故障恢复 3/3、平均工具步数 4.25。**这一层只证明执行/Policy/归属/审批/终态链路，不证明模型质量。**

真实模型（full 臂，`deepseek-flash`）：严格成功 **11/24 = 45.83%**，诉求级完成 **35/57 = 61.40%**；逐诉求状态 completed 20、awaiting 4、rejected 2、failed 1、no_answer 5、not_called 15。

可展示的完整链路（`DEMO.md`，真实模型 + 模拟后端）：

- 输入：`订单 ORD-H23-ALLOW-1 要退款 100 元，订单 ORD-H23-ALLOW-2 不要了，帮我取消。`
- 实际调用：`get_order` ×2、`get_refund_status`、`request_refund`、`request_cancel_order`
- 两个诉求均 `completed`，两个 action 各有独立 `action_id` 与 `policy_decision=allow`，`steps` 3 步、`stop_reason=completed`

被保留的失败：三分诉求用例 `composite_refund_cancel_faq` 在 full 臂被模型转成"请确认退款金额"，因此未通过——没有为了让演示好看而改判分。

## 限制

- 真实模型失败的主因是**反问确认**（订单号和金额都给全了仍问）、越权订单只说明"查不到"而不调 action、FAQ 在真实检索下多为 `low_confidence`/`no_answer`。成功率低是模型行为，不是执行错误。
- 生产侧没有诉求拆解，回答仍可能漏提某个诉求；评测层用 `demand_results` 补足。
- `evaluate_action_claims` 不按订单区分同类型 action：一笔退款完成、另一笔待审批时，"退款已完成"这句可能不被拦截。
- 3 轮上限可能是复合请求的绑定因素（full 有一例 `budget_exhausted`），需单独做 3 vs 4/5 轮对比后才能改默认值。
- 24 条、单次运行，不作为生产 SLA。

## 代码位置

| 关注点 | 位置 |
| --- | --- |
| 多动作回执 | `agents/agent_orchestrator.py:607`（`_last_action_receipt`） |
| 复合用例与生成器 | `evaluation/h3_6/cases.json`、`generate_cases.py` |
| 逐诉求评分 | `evaluation/h3_6/composite.py` |
| 确定性 runner | `evaluation/h3_6/run_composite.py` |
| 通用 case schema / 故障注入 | `evaluation/h2_3/real_model.py`、`evaluation/h2_3/run_suite.py` |

## 30 秒版

> 一句话三个诉求，我不加 Planner——多诉求规划留在单 Agent 的工具循环里。生产侧只修了一个确定性缺陷：多动作回执从"最近一个"改成"正向枚举并按 action_id 去重"；评测侧补齐了逐诉求终态，24 条复合用例做到不遗漏、不多做、不重复执行。真实模型严格成功只有 11/24，我如实保留：主要失败是模型反问确认和不调工具，不是 harness 执行错误。
