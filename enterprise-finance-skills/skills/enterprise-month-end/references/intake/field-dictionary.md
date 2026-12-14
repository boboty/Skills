# 五模块字段字典（智能输入）

本字典说明"资料里的说法"如何落到五个既有契约的字段上：**中文名、内部字段、别名、
必选/条件必填、类型·单位·精度、允许的推导与政策依据、禁猜与异常**。它解释契约，
不新增契约；唯一契约仍是 v1 契约闭包与各模块自有对象的解析器。

> 字典不是固定表头：资料可以是中文表格、合同摘要、系统导出文本或自然语言备注。
> 只要事实可定位、可确认，就映射到内部字段；字段顺序、文件名、列名都不作要求。

## 0. 跨模块通用规则

| 主题 | 规则 |
|---|---|
| 金额 | 十进制字符串，小数位 = 会计政策 `scale`；不带千分位、空格、`+`、指数、前导零、负零；多数金额字段要求非负 |
| 日期/时间 | 日期 `YYYY-MM-DD` 真实日历；时间戳 `YYYY-MM-DDTHH:MM:SSZ`（UTC） |
| 标识 | 单段 `[A-Za-z0-9._-]{1,128}`；企业/账套/币种/对象/期间逐项核对，不由名称或路径推导 |
| 期间 | `YYYY-MM`；自然月首尾日由期间对象给出；关账期间不得生成候选 |
| 枚举 | 只能取模块声明值；非法枚举即入口拒绝，不做同义词猜测 |
| 空白 | **未提供**，不等于 `0`、`""`、`false`；必填空白按缺项阻断 |
| 已提供 | 资料中已明确给出的事实直接采用，不再追问；近似表述以精确来源为准 |
| 推导 | 只允许显式规则、可复算、可回指的换算（见下）；结果必须能落在契约精度上 |
| 政策 | 方法、起算/止月、残值率、科目映射、分类规则必须来自确认政策，不取默认值 |
| 异常 | 冲突、缺项、不支持分支只阻断**受影响动作**；独立的完整动作照常执行 |

**允许推导（需在独立映射中登记规则与来源）**

1. 年限 ↔ 月数：月数 = 年 × 12（整数）。
2. 比率残值：残值 = 原值 × 残值率，须在 `scale` 上精确或按政策舍入，并保留计算式。
3. 单位换算：`万元 × 10000 = 元`；换算后精度须与政策一致。
4. 分摊：年/季/月金额互算，仅在**能整除且资料/政策明确允许按月分摊**时成立。
5. 规范化：去千分位与空白、`借/贷 → debit/credit`、全角转半角、日期写法归一。
6. 期间稳定编号：损益结转 `sourceId = profit-close-<periodId>`（契约固定规则）。

**禁止推导**：含税↔不含税（除非税率与口径明确且可复算）、科目属性（余额方向、
费用性质、结转属性）由编码前缀推断、缺项补零、由最近修改时间挑选前序、由目录为空
推断首次、由显示名推断身份、由示例值反推政策。

---

## 1. 公共上下文（全部五个入口共享）

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 企业 | `companyId` | 企业编号、公司代码 | 是 | 单段 ID | 以账套绑定为准 | 不由名称/路径推导；跨企业即拒绝 |
| 账套 | `ledgerId` | 账套号、账簿 | 是 | 单段 ID | 外部工作区绑定 | 空目录不能绕过防重 |
| 币种 | `currency` | 本位币 | 是 | 3 位大写 | 绑定显式给出 | 不按金额猜测 |
| 显示名 | `company.name` | 企业名称 | 是 | 文本 | — | 仅显示，不进计算指纹 |
| 精度 | `accounting-policy.scale` | 小数位、保留位数 | 是 | 整数 | 政策显式 | 不取 2 作默认 |
| 舍入 | `accounting-policy.rounding` | 四舍五入、银行家舍入 | 是 | `HALF_UP`/`HALF_EVEN` | 政策显式 | 不按语言默认 |
| 政策有效期 | `validFrom`/`validTo` | 适用期间 | 是 | 日期 | 覆盖本期即可 | 过期政策阻断 |
| 科目编码 | `chart.accounts[].code` | 科目号 | 是 | 单段 ID | 科目表快照 | 不由前缀推断属性 |
| 科目启用/可记账 | `enabled`/`postable` | 是否可用 | 是 | 布尔 | 科目表快照 | 停用/不可记账阻断 |
| 会计期间 | `periodId` | 年月、所属期 | 是 | `YYYY-MM` | 期间对象 | 不按文件名推断 |
| 期间起止 | `startDate`/`endDate` | 月初/月末 | 是 | 日期 | 期间对象 | 不按 30 天推算 |
| 期间状态 | `status` | 开账/关账 | 是 | `open`/`closed` | 期间对象 | 关账不得生成候选 |
| 复核截止 | `review.asOf`/`validUntil` | 复核时点 | 是 | 时间戳 | 复核材料 | 执行时间须落在窗口内 |
| 复核依据 | `review.basisRef` | 依据编号/摘要 | 是 | `{id,sha256}` | 引用表 | 摘要须等于引用对象 |
| 历史完整性 | `review.historyComplete` | 历史是否完整 | 是 | 布尔 | 复核材料 | 不完整阻断重算 |
| 财务状态 | `review.financialStatus` | 已入账/未入账 | 是 | `posted`/`unposted` | 复核材料 | 不把候选当已入账 |
| 历史执行 | `history[]` | 历史结果数组 | 是 | 数组（首次 `[]`） | 显式材料 | 不省略、不由上一次结果补造 |
| 期初基线 | `opening-snapshot`+`opening-confirmation` | 期初、上期基线 | 条件必填：首次建档/期中接入 | 快照+确认 | 外部确认 | 缺失即阻断，不解释为零 |

---

## 2. 固定资产折旧（`fixed-asset-depreciation`）

来源对象 `efs/asset-ledger/v1` 与 `efs/depreciation-policy/v1`。

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 资产编号 | `assetId` | 设备编号、卡片号 | 是 | 单段 ID | — | 跨执行须不变 |
| 台账版本 | `revision` | 卡版本 | 是 | 正整数 | — | 版本变化改变来源证据 |
| 资产名称 | `assetName` | 设备名称 | 是 | 文本 | — | 仅显示，不进指纹 |
| 用途键 | `usage` | 使用部门/用途 | 是 | 枚举键 | 须在政策 `usageAccounts` 中 | 无映射即阻断 |
| 原值 | `originalCost` | 原值、原价、购置价、不含税价 | 是 | 金额，≤ `scale` | 直接采用不含税原值 | **不猜**；不把价税合计当原值 |
| 残值 | `residualValue` | 净残值、预计残值 | 是 | 金额，< 原值 | 可由确认残值率 × 原值推导 | 空白不得按零；不猜残值率 |
| 折旧月数 | `usefulLifeMonths` | 使用年限、折旧期 | 是 | 正整数（月） | 年 × 12 | 不猜年限，不默认 60 |
| 启用日 | `inServiceDate` | 投用日、验收日、入账日 | 是 | 日期 | — | **不猜**购置/投用日 |
| 处置日 | `disposalDate` | 停用日、报废日 | 条件必填：有处置时 | 日期 | 影响止月规则 | 早于启用日即拒绝 |
| 折旧政策编号/版本 | `depreciationPolicyId`/`Revision` | 政策引用 | 是 | ID + 正整数 | 须与随附政策一致 | 不一致即阻断 |
| 折旧方法 | `depreciationMethod` | 年限平均法、直线法 | 是 | `STRAIGHT_LINE` | 政策显式 | 双倍余额/年数总和等阻断 |
| 起算规则 | `startRule` | 当月/次月起提 | 是 | `IN_SERVICE_MONTH`/`MONTH_AFTER_IN_SERVICE` | 政策显式 | 不按经验默认 |
| 止月规则 | `endRule` | 处置当月/前一月 | 是 | `DISPOSAL_MONTH`/`MONTH_BEFORE_DISPOSAL` | 政策显式 | 不猜 |
| 用途→科目 | `usageAccounts[]` | 费用科目、累计折旧科目 | 是（每个 usage） | `{usage, expenseAccountCode, accumulatedDepreciationCode}` | 政策显式 | 不按编码前缀推断 |

**异常**：缺台账/政策/用途映射、方法不支持、残值 ≥ 原值、月度量化到零、
累计超过可折旧基数、前序与本期条款不一致 → 阻断，不试算。

---

## 3. 通用摊销（`generic-amortization`）

来源对象 `efs/amortization-ledger/v1` 与 `efs/amortization-policy/v1`。

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 对象编号 | `objectId` | 资产编号、项目号 | 是 | 单段 ID | — | 跨期不变 |
| 对象名称 | `objectName` | 名称、项目名 | 是 | 文本 | — | 仅显示 |
| 类别 | `category` | 无形资产/长期待摊 | 是 | `INTANGIBLE_ASSET`/`LONG_TERM_DEFERRED_EXPENSE` | 政策/资料显式 | 类别变化阻断 |
| 用途键 | `usage` | 用途 | 是 | 枚举键 | 须在政策映射中 | 无映射阻断 |
| 原值 | `originalAmount` | 原值、入账价值 | 是 | 金额 | 直接采用 | 不猜；不拆分税额 |
| 残值 | `residualValue` | 残值 | 是 | 金额，< 原值 | 显式写零才取零 | 空白不得按零 |
| 摊销月数 | `termMonths` | 摊销期、受益期 | 是 | 正整数 | 与到期日交叉核对 | 不猜期限 |
| 启用日 | `inServiceDate` | 启用日、开始使用 | 是 | 日期 | — | 不猜 |
| 政策编号/版本 | `amortizationPolicyId`/`Revision` | 政策引用 | 是 | ID + 正整数 | 须一致 | 不一致阻断 |
| 摊销方法 | `amortizationMethod` | 直线法 | 是 | `STRAIGHT_LINE` | 政策显式 | 其他方法阻断 |
| 起算/到期规则 | `startRule`/`endRule` | 次月起摊、到期月 | 是 | `MONTH_AFTER_IN_SERVICE`/`IN_SERVICE_MONTH`；`MATURITY_MONTH`/`MONTH_BEFORE_MATURITY` | 政策显式 | 不猜 |
| 用途→科目 | `usageAccounts[]` | 费用/累计摊销科目 | 是 | `{usage, expenseAccountCode, accumulatedAmortizationCode}` | 政策显式 | 不推断属性 |

**异常**：提前终止（`EFS_AMORTIZATION_TERMINATION_UNSUPPORTED`）、缺政策、期限与
到期日不一致、类别变化、减值/税会差异/外币/红字 → 阻断。

---

## 4. 工资及单位承担计提（`payroll-accrual`）

来源对象 `efs/payroll-accrual-source/v1` 与模块专属确认表。

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 部门编号 | `departmentId` | 部门代码 | 是 | 单段 ID | — | 不按部门名猜 |
| 部门名称 | `departmentName` | 部门 | 是 | 文本 | — | 仅显示 |
| 费用性质 | `expenseNature` | 费用类别 | 是 | 枚举键 | 资料显式 | 不推断 |
| 费用科目 | `expenseAccountCode` | 费用归集科目 | 是 | 科目编码 | 政策显式 | 不按前缀推断 |
| 应发工资 | `grossWages` | 应发、工资总额、应付工资 | 是 | 金额，非负 | 直接采用 | **不混实发**；不做税后反推 |
| 单位社保 | `employerSocialInsurance` | 单位承担社保 | 是 | 金额，非负 | 直接采用 | 不混个人承担 |
| 单位公积金 | `employerHousingFund` | 单位承担公积金 | 是 | 金额，非负 | 直接采用 | 不混个人承担 |
| 个人社保 | `personalSocialInsurance` | 个人承担社保、代扣 | 是 | 金额，非负 | 直接采用 | 只列示，不进费用/候选 |
| 个人公积金 | `personalHousingFund` | 个人承担公积金、代扣 | 是 | 金额，非负 | 直接采用 | 同上 |
| 应付款科目映射 | `accountMapping` | 工资/社保/公积金应付 | 是 | `{revision, chartId, chartRevision, wagePayableCode, socialInsurancePayableCode, housingFundPayableCode}` | 政策显式 | 三科目互不相同且不等于费用科目 |
| 来源系统/批次/版本 | `sourceSystem`/`sourceId`/`sourceRevision` | 来源系统、批次号 | 是 | ID + 正整数 | 外部提供 | 不按文件名/时间补造 |
| 外部确认 | `payroll-evidence` | 确认表、确认摘要 | 是（生成候选时） | 确认对象 | 外部确认 | 摘要/身份/时间不符阻断 |

**异常**：五个金额缺失或全零行、个人承担合计 > 应发、科目未映射/冲突/科目表不符、
期间关闭、未确认 → 阻断；金额按政策逐行量化，尾差逐行报告不跨行归属。

---

## 5. 周期性费用计提（`periodic-expense-accrual`）

来源对象 `efs/periodic-accrual-item/v1` 与 `efs/periodic-accrual-policy/v1`。

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 事项编号 | `itemId` | 合同号、费用事项 | 是 | 单段 ID | — | 参与业务身份与快照键 |
| 事项版本 | `revision` | 版本 | 是 | 正整数 | — | 变化视为新条款 |
| 费用范围 | `expenseScope` | 用途说明 | 是 | 文本 | — | 进来源证据 |
| 业务性质 | `nature` | 计提/付款/摊销 | 是 | `ACCRUAL`/`PAYMENT`/`AMORTIZATION` | 仅 `ACCRUAL` 可算 | 其余明确阻断 |
| 起止期间 | `startPeriod`/`endPeriod` | 租期、合同期 | 是 | `YYYY-MM`，闭区间 | 资料显式 | 止早于起阻断 |
| 频率 | `frequency` | 月/季/半年/年 | 是 | `MONTHLY`/`QUARTERLY`/`SEMIANNUAL`/`ANNUAL` | 分摊规则明确时可推导 | 不按付款频率直接当选 |
| 每次发生额 | `amountPerOccurrence` | 月租、每次金额 | 是 | 金额，正数 | 年/季金额按可整除规则分摊 | 不可整除或缺口径须追问 |
| 费用/计提科目 | `expenseAccountCode`/`accrualAccountCode` | 借/贷科目 | 是 | 科目编码，须不同 | 政策显式 | 相同即阻断 |
| 反转政策 | `reversalPolicy` | 是否自动冲回 | 是 | `NONE`/`MANUAL_ONLY`/`AUTO_NEXT_PERIOD` | 政策显式 | 自动反转明确阻断 |
| 模块配置引用 | `policyId`/`policyRevision` | 配置版本 | 是 | ID + 正整数 | 须一致 | 不一致阻断 |
| 模块白名单 | `supportedFrequencies`等 | 配置支持项 | 是 | 数组 | 不得超出模块能力 | 声明付款/摊销/自动反转即错误政策 |
| 期初基线 | `opening-snapshot`+确认 | 期初、上期基线 | 条件必填：首次/期中 | 快照+确认 | 外部确认 | 缺失即阻断 |

**异常**：付款/摊销性质、频率不支持、自动反转、金额非正或量化到零、科目相同、
前序条款/累计/状态不符、跳月断链 → 阻断。

---

## 6. 损益结转（`profit-close`）

材料通常是一个 bundle：`binding/company/policy/chart/period/source/classification/
review/reviewEvidence/history`。来源对象 `efs/profit-close-source/v2`。

| 中文名 | 内部字段 | 别名/资料写法 | 必选 | 类型·单位·精度 | 允许推导/政策依据 | 禁猜与异常 |
|---|---|---|---|---|---|---|
| 材料类别 | `source.materialKind` | 调整后余额表 | 是 | `confirmed-adjusted-trial-balance` | 契约固定 | 其他类别拒绝 |
| 来源 | `source.origin` | 外部/内部 | 是 | `external` | 契约固定 | 内部生成拒绝 |
| 来源系统 | `source.sourceSystem` | 来源 | 是 | 固定 `profit-close` | 契约固定 | 其他命名空间拒绝 |
| 来源编号 | `source.sourceId` | 批次号、单元号 | 是 | `profit-close-<periodId>` | 期间稳定编号规则 | 导出批次不能当来源编号 |
| 导出证据 | `source.export` | 导出系统/批次/时间 | 是 | `{sourceSystem, sourceId, exportedAt}` | 外部提供 | 不参与业务身份 |
| 科目表版本 | `source.chartId`/`chartRevision` | 科目快照版本 | 是 | ID + 正整数 | 须与当期一致 | 不一致阻断 |
| 余额表摘要 | `source.trialBalanceSha256` | 余额表摘要 | 是 | 64 位小写 hex | 规范化后计算 | 摘要不符拒绝 |
| 余额行 | `source.balances[]` | 科目、方向、余额 | 是 | `{accountCode, side, amount}` | 借/贷→debit/credit；千分位去除 | 重复科目/非正/不平衡拒绝 |
| 外部确认 | `source.confirmation` | 已确认、外部、时间 | 是 | 布尔 + 时间 + 依据 | 外部确认 | 未确认/内部确认拒绝 |
| 科目分类 | `classification` | 收入/费用/资产负债表 | 是 | 分类资源 | 政策显式 | 未分类/异常方向按规则阻断 |
| 本年利润科目 | `profitAccountCode` | 结转目标 | 是 | 科目编码 | 政策显式 | 缺失阻断 |
| 复核 | `review`/`reviewEvidence` | 复核时点与依据 | 是 | 复核对象 | 窗口校验 | 过期/不完整阻断 |
| 历史 | `history[]` | 历史结果 | 是 | 数组 | 显式 | 由历史判定 duplicate/conflict |

**异常**：未确认/内部来源、余额表不平衡、科目前缀推断分类、异常方向按政策阻断、
候选 `status` 恒为 `candidate`，绝不出现 `posted` 或正式凭证号。

---

## 7. 五模块"不猜"清单（硬规则）

1. 资产购置/投用日期、原值、残值、累计折旧/摊销、折旧/摊销方法：**不猜**。
2. 工资总额、实发、个人承担、单位承担：**不混**；实发不得当应发。
3. 科目属性（余额方向、费用性质、结转属性）：**不从编码前缀推断**。
4. 期间状态、账套身份、前序基线：**只取权威来源**，不由目录/文件名/修改时间推断。
5. 缺项、冲突、不支持分支：**不执行受影响动作**；不试算、不补零、不取默认政策。
6. 独立且材料完整的动作：**不受其他动作缺项/冲突影响**，照常构造并执行。
