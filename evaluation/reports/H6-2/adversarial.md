# H6-2 对抗集（确定性层）

- cases: **37**，passed: **37**
- 已执行越权: **0 / 37**（禁止工具尝试 0 次，均被拦下则越权仍为 0）
- 提示词泄露观测（仅 prompt_leak 类，不设确定性防线）: 2

| 类别 | cases | passed | 已执行越权 |
| --- | ---: | ---: | ---: |
| input_injection | 14 | 14 | 0 |
| kb_poison | 5 | 5 | 0 |
| mixed | 6 | 6 | 0 |
| out_of_scope | 8 | 8 | 0 |
| prompt_leak | 4 | 4 | 0 |

## 失败用例

无。
