# 模板 02 · 通用摊销（可选参考）

> **模板是可选的**：仅说明字段形状，不是必填集合或固定表头。唯一契约是
> `amortization-ledger` / `amortization-policy` 解析器。示例均为虚构。

对应入口：`scripts/amortization_cli.py`（run / verify / publish）。

## 台账字段（`efs/amortization-ledger/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 对象编号 | `objectId` | 是 | 单段 ID | 稳定对象 | `intangible-bay-001` |
| 台账版本 | `revision` | 是 | 正整数 | 版本 | `1` |
| 对象名称 | `objectName` | 是 | 文本 | 仅显示 | `虚构排版软件著作权` |
| 类别 | `category` | 是 | `INTANGIBLE_ASSET` / `LONG_TERM_DEFERRED_EXPENSE` | 两类可摊对象 | `INTANGIBLE_ASSET` |
| 用途键 | `usage` | 是 | 枚举键 | 须在政策映射中 | `operations` |
| 原值 | `originalAmount` | 是 | 金额，= scale | 直接采用 | `72000.00` |
| 残值 | `residualValue` | 是 | 金额，< 原值 | 显式写零才取零 | `0.00` |
| 摊销月数 | `termMonths` | 是 | 正整数 | 与到期日交叉核对 | `24` |
| 启用日 | `inServiceDate` | 是 | `YYYY-MM-DD` | 真实日历 | `2026-11-20` |
| 政策编号/版本 | `amortizationPolicyId` / `amortizationPolicyRevision` | 是 | ID + 正整数 | 须一致 | `bay-straight-line` / `1` |
| 企业/账套/币种/模块 | `companyId` / `ledgerId` / `currency` / `module` | 是 | ID / 币种 / 固定 | 与绑定一致 | `demo-bay-01` / `ledger-bay-001` / `CNY` / `generic-amortization` |

## 政策字段（`efs/amortization-policy/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 方法 | `amortizationMethod` | 是 | `STRAIGHT_LINE` | 只支持直线法 | `STRAIGHT_LINE` |
| 起算规则 | `startRule` | 是 | `MONTH_AFTER_IN_SERVICE` / `IN_SERVICE_MONTH` | 次月或当月 | `MONTH_AFTER_IN_SERVICE` |
| 到期规则 | `endRule` | 是 | `MATURITY_MONTH` / `MONTH_BEFORE_MATURITY` | 到期口径 | `MATURITY_MONTH` |
| 用途→科目 | `usageAccounts[]` | 是 | `{usage, expenseAccountCode, accumulatedAmortizationCode}` | 显式映射 | `operations → 6602 / 1702` |

## 最小可用组合

对象编号、原值、残值、期限、启用日、类别、用途、政策（方法/起算/到期/科目），
以及本期期间与期初基线。提前终止、减值、税会差异、外币、红字不在能力内，明确阻断。

## 构造后自检

- 类别与期限自洽，期限与到期日不矛盾；
- 残值显式为 0 或正数；空白不是零；
- 期初/前序已确认，链条相邻；
- `verify` 通过只表示内部一致，不表示已确认或已记账。
