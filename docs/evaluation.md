# 历史实验归档定位

离线实验工具、固定实验集、原始 JSON/JSONL、成功/失败/中断结果、任务报告、面试材料、旧 Wiki 和历史变更日志已从公共主线移出。应用及默认测试不依赖这些文件。当前验证方法见 [测试说明](testing.md)。

归档标识为 `c886c89-mainline-cleanup/phase3`，基线提交 `f147d96ed7cf35f79803cedcb9d935a23103e525`。维护者本机存放在仓库父目录的 `CartCare-archives/c886c89-mainline-cleanup/phase3/`；尚未发布公共下载地址。需要原始研究材料时向维护者索取，不能把本机路径当成公开可下载证据。

- `source-f147d96-raw.zip`：完整原始已跟踪工作副本，内部维持原相对路径；包括原 `docs/evaluation.md` 的指标/口径完整摘要。
- `snapshot.sha256`、`snapshot-manifest.json`：ZIP 与逐文件的原始字节 SHA256。
- `migration-manifest.json`：迁移映射；历史 `evaluation/`、`docs/reports/`、旧 Wiki 和其他材料按原路径查找。
- `supplemental-vectors.zip`、`supplemental-manifest.json`：历史 H2-5 离线向量输入。
- `RESTORE.md`：独立目录恢复、字节校验、依赖与复现边界。

归档不保证外部模型/服务仍可获得，也不代表已重新复现旧实验。复现须恢复独立版本和依赖，在隔离状态中运行；真实模型另需授权与预算，新结果写新目录，禁止覆盖旧证据。不同版本的测试与 import 路径不要混用。

`CARTCARE_PLAN.md` 暂留历史任务定义及状态，H7-1/H7-2 的用户验收状态未被整理工作更改。当前工作仅按用户明确批准的范围推进。
