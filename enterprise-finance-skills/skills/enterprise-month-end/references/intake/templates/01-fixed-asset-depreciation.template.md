# 模板 01 · 固定资产折旧（可选参考）

> **模板是可选的**：它只说明"字段长什么样"，不是必填集合、不是固定表头、不是运行时
> 解析格式；不要求资料按此顺序或文件名提供。唯一契约是 v1 契约闭包与
> `asset-ledger` / `depreciation-policy` 解析器。示例均为虚构。

对应入口：`scripts/enterprise_month_end.py`（run / verify / publish）。

## 台账字段（`efs/asset-ledger/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 资产编号 | `assetId` | 是 | 单段 ID | 稳定对象，跨执行不变 | `asset-cnc-001` |
| 台账版本 | `revision` | 是 | 正整数 | 卡版本 | `1` |
| 资产名称 | `assetName` | 是 | 文本 | 仅显示 | `虚构数控铣床` |
| 用途键 | `usage` | 是 | 枚举键 | 须在政策映射中 | `production` |
| 原值 | `originalCost` | 是 | 金额（元），= scale | 不含税原值 | `120000.00` |
| 残值 | `residualValue` | 是 | 金额，< 原值 | 可由确认残值率推导 | `6000.00` |
| 折旧月数 | `usefulLifeMonths` | 是 | 正整数（月） | 年 × 12 | `96` |
| 启用日 | `inServiceDate` | 是 | `YYYY-MM-DD` | 真实日历 | `2026-11-20` |
| 处置日 | `disposalDate` | 否 | `YYYY-MM-DD` | 有处置时填 | — |
| 政策编号/版本 | `depreciationPolicyId` / `depreciationPolicyRevision` | 是 | ID + 正整数 | 须与随附政策一致 | `bay-straight-line` / `1` |
| 企业/账套/币种/模块 | `companyId` / `ledgerId` / `currency` / `module` | 是 | ID / 币种 / 固定 | 与绑定一致 | `demo-bay-01` / `ledger-bay-001` / `CNY` / `fixed-asset-depreciation` |

## 政策字段（`efs/depreciation-policy/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 政策编号/版本 | `policyId` / `revision` | 是 | ID + 正整数 | 版本化 | `bay-straight-line` / `1` |
| 方法 | `depreciationMethod` | 是 | `STRAIGHT_LINE` | 只支持直线法 | `STRAIGHT_LINE` |
| 起算规则 | `startRule` | 是 | `IN_SERVICE_MONTH` / `MONTH_AFTER_IN_SERVICE` | 当月或次月 | `MONTH_AFTER_IN_SERVICE` |
| 止月规则 | `endRule` | 是 | `DISPOSAL_MONTH` / `MONTH_BEFORE_DISPOSAL` | 处置口径 | `DISPOSAL_MONTH` |
| 用途→科目 | `usageAccounts[]` | 是 | `{usage, expenseAccountCode, accumulatedDepreciationCode}` | 显式映射 | `production → 5101 / 1602` |

## 最小可用组合

资料至少给出：资产编号、原值、启用日、使用年限、用途、残值（或确认的残值率）、
政策（方法/起算/止月/科目映射），以及本期期间与期初基线。缺任一项则阻断该动作，
不猜、不补零、不用默认政策。

## 构造后自检

- 原值/残值小数位 = `scale`；残值 < 原值；
- 台账引用的政策版本与随附政策逐字一致；
- 期初或前序存在且已确认，未把"找不到"当零；
- 结果 `status` 可能是 `blocked`，退出码 0 不代表成功。
