# 模板 04 · 周期性费用计提（可选参考）

> **模板是可选的**：仅说明字段形状，不是必填集合或固定表头。唯一契约是
> `efs/periodic-accrual-item/v1` / `efs/periodic-accrual-policy/v1` 解析器。示例均为虚构。

对应入口：`scripts/periodic_accrual.py`（run / verify / publish）。

## 费用事项（`efs/periodic-accrual-item/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 事项编号 | `itemId` | 是 | 单段 ID | 参与业务身份与快照键 | `expense-bay-rent` |
| 事项版本 | `revision` | 是 | 正整数 | 变化即新条款 | `1` |
| 费用范围 | `expenseScope` | 是 | 文本 | 进来源证据 | `虚构办公场地月度租金` |
| 业务性质 | `nature` | 是 | `ACCRUAL` / `PAYMENT` / `AMORTIZATION` | 仅计提可算 | `ACCRUAL` |
| 起始期间 | `startPeriod` | 是 | `YYYY-MM` | 闭区间 | `2026-01` |
| 结束期间 | `endPeriod` | 是 | `YYYY-MM` | 不早于起始 | `2026-12` |
| 频率 | `frequency` | 是 | `MONTHLY` / `QUARTERLY` / `SEMIANNUAL` / `ANNUAL` | 发生频率 | `MONTHLY` |
| 每次金额 | `amountPerOccurrence` | 是 | 金额，正数 | 年/季分摊须可整除 | `3000.00` |
| 费用科目 | `expenseAccountCode` | 是 | 科目编码 | 借方 | `6602` |
| 计提科目 | `accrualAccountCode` | 是 | 科目编码 | 贷方，须不同 | `2241` |
| 反转政策 | `reversalPolicy` | 是 | `NONE` / `MANUAL_ONLY` / `AUTO_NEXT_PERIOD` | 不自动反转 | `NONE` |
| 配置编号/版本 | `policyId` / `policyRevision` | 是 | ID + 正整数 | 须一致 | `bay-periodic` / `1` |

## 模块配置（`efs/periodic-accrual-policy/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 |
|---|---|---|---|---|
| 支持频率 | `supportedFrequencies` | 是 | 数组 | 白名单 |
| 支持性质 | `supportedNatures` | 是 | 数组 | 只能含 `ACCRUAL` |
| 支持反转 | `supportedReversalPolicies` | 是 | 数组 | 不含 `AUTO_NEXT_PERIOD` |

## 最小可用组合

事项编号、范围、性质、起止期间、频率、每次金额、两个科目、反转政策、配置版本，
以及本期期间与期初基线。频率/金额由年/季合同分摊时，必须能整除且资料写明分摊规则。

## 构造后自检

- `nature=ACCRUAL`；付款/摊销明确阻断；
- 金额为正且量化后不为零；费用科目 ≠ 计提科目；
- 期初/前序已确认，累计与已完成次数自洽；
- 到期月之后不再计提，绝不自动冲销。
