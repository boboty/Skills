# 模板 03 · 工资及单位承担计提（可选参考）

> **模板是可选的**：仅说明字段形状，不是必填集合或固定表头。唯一契约是
> `efs/payroll-accrual-source/v1` 与模块确认表解析器。示例均为虚构。

对应入口：`scripts/payroll_accrual.py --input DIR`（生成）／`--verify result.json`（复验）。

## 汇总行字段（`efs/payroll-accrual-source/v1`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 部门编号 | `departmentId` | 是 | 单段 ID | 与费用性质共同构成行键 | `dept-admin` |
| 部门名称 | `departmentName` | 是 | 文本 | 仅显示 | `综合管理部` |
| 费用性质 | `expenseNature` | 是 | 枚举键 | 费用归集口径 | `ADMIN` |
| 费用科目 | `expenseAccountCode` | 是 | 科目编码 | 显式映射 | `5201` |
| 应发工资 | `grossWages` | 是 | 金额，非负 | 不混实发 | `268000.00` |
| 单位社保 | `employerSocialInsurance` | 是 | 金额，非负 | 进费用 | `42880.00` |
| 单位公积金 | `employerHousingFund` | 是 | 金额，非负 | 进费用 | `21440.00` |
| 个人社保 | `personalSocialInsurance` | 是 | 金额，非负 | 只列示 | `28140.00` |
| 个人公积金 | `personalHousingFund` | 是 | 金额，非负 | 只列示 | `21440.00` |

## 来源与映射字段

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 来源系统 | `sourceSystem` | 是 | 单段 ID | 稳定命名空间 | `payroll-book` |
| 来源批次 | `sourceId` | 是 | 单段 ID | 外部提供，不按文件名补造 | `payroll-bay-2026-12` |
| 来源版本 | `sourceRevision` | 是 | 正整数 | 内容变化即新版本 | `1` |
| 应付款映射 | `accountMapping` | 是 | `{revision, chartId, chartRevision, wagePayableCode, socialInsurancePayableCode, housingFundPayableCode}` | 三科目互不相同 | `2201 / 2202 / 2203` |
| 确认引用 | `confirmationRef` | 是 | `{id, sha256}` | 指向确认表对象 | `payroll-bay-confirm-01` |

## 外部确认（`payroll-evidence.json`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 |
|---|---|---|---|---|
| 确认类型 | `kind` | 是 | `payroll-confirmation` | 固定 |
| 业务身份 | `businessId` | 是 | 64 位 hex | 由企业/账套/期间/模块/来源派生 |
| 来源内容摘要 | `sourceContentSha256` | 是 | 64 位 hex | 与来源内容一致 |
| 确认时间/人 | `confirmedAt` / `confirmedBy` | 是 | 时间戳 / 文本 | 不晚于复核与执行 |

## 最小可用组合

每个部门的五个金额、部门/费用性质/费用科目、三个应付款科目映射、来源系统与批次、
外部确认。**应发、实发、个人承担、单位承担不得混用**；个人承担不进费用与候选。

## 构造后自检

- 五个金额齐全，缺一即拒绝；没有"默认补零"；
- 行键 `(departmentId, expenseNature)` 不重复；空数组拒绝；
- 确认摘要与来源内容摘要一致，确认身份/版本/时间匹配；
- 结果只有 `wages` 与 `employer` 两张候选；`personal-*` 只在明细。
