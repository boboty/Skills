# 损益结转批量样例（虚构）

本目录全部企业、账套、科目与金额均为**虚构**，仅用于演示与自测，不得替换为真实资料。

| 文件 | 用途 |
|---|---|
| `trial-balance-2026-12.json` | 首次结转：一份完整批量 JSON（政策 + 科目类别 + 本期余额表） |
| `trial-balance-2027-01.json` | 次月续算：只给身份/期间 + 本期余额表，分类从 `--state` 读取 |
| `basis-update-2027-01.json` | 分类变更：显式 `effectivePeriod=2027-01` 的增量科目映射 |

用法见 `../batch-profit-close.md` 第 10 节（分类变更须在对应月份首次结转之前执行）。
`../profit_close_classification.json` 已同步更新为 r2（与上述批量样例科目一致）；
旧审计治理样例 `../profit_close_example_bundle.json` 保持原样可用。
