# EFS-ACT-02 无形资产摊销（generic-amortization / INTANGIBLE_ASSET）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-02` |
| 动作键 | `generic-amortization` + `category=INTANGIBLE_ASSET` |
| 所属模块 | `generic-amortization` |
| 包内入口 | `scripts/amortization_cli.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1` + `efs/amortization-ledger/v1`、`efs/amortization-policy/v1` |
| 能力状态 | **部分实现** |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-03（已验收） |

**已覆盖子集**：单对象、单月、直线法、显式期限、尾期清零、到期停止、跨期承接、
显式科目映射。

**未覆盖（明确阻断）**：减值、税会差异、辅助核算维度、红字凭证、外币折算、
**提前终止**（`EFS_AMORTIZATION_TERMINATION_UNSUPPORTED`）、双倍余额递减/年数总和。

## 2 目的与适用条件

**目的**：对单个无形资产，按显式摊销政策计算本期摊销额，生成一条摊销候选凭证，
并维护跨月承接状态。

**适用**：单对象、单账套、单本位币、单自然月；`category=INTANGIBLE_ASSET`；
直线法；期限与到期日自洽；有经确认的期初或紧邻上期前序。

**不适用**：使用寿命不确定的无形资产、按产量法摊销、研发支出资本化的过程判断、
提前处置/终止、减值测试。

## 3 输入契约

公共上下文同 `EFS-ACT-01` 第 3.1 节（`workspace-binding`、`company`、
`accounting-policy`、`chart-of-accounts`、`accounting-period`）。

`amortization-ledger.json`（`efs/amortization-ledger/v1`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `objectId` | 单段 ID，跨执行稳定 | 是 | 无形资产台账 | 资产主数据 | — | — |
| `revision` | 正整数 | 是 | 台账版本 | 资产主数据 | — | — |
| `objectName` | 文本，仅显示 | 是 | 台账 | — | — | — |
| `category` | `INTANGIBLE_ASSET`（本动作） | 是 | 台账 | 企业分类 | — | — |
| `usage` | 须存在于政策 `usageAccounts` | 是 | 台账 | 科目映射 | — | — |
| `amortizationPolicyId` / `amortizationPolicyRevision` | 与政策逐字一致 | 是 | 台账 | 企业政策 | — | — |
| `originalAmount` | 非负金额，小数位 = `scale` | 是 | 台账 | 原值 | 本位币 | — |
| `residualValue` | 非负金额，小于原值 | 是 | 台账 | 企业政策 | 本位币 | — |
| `termMonths` | 正整数 | 是 | 台账 | 企业政策 | 月 | — |
| `inServiceDate` | `YYYY-MM-DD` | 是 | 台账 | 启用事实 | — | — |
| `maturityDate` | 可选 `YYYY-MM-DD`，须与期限交叉核对 | 否 | 台账 | 合同/法律期限 | — | 到期规则用 |
| `earlyTerminationDate` | 可选；出现即阻断（不支持） | 否 | 台账 | — | — | — |

`amortization-policy.json`（`efs/amortization-policy/v1`）

| 字段 | 类型 / 约束 | 必选 |
|---|---|---|
| `policyId` / `revision` | 与台账引用一致 | 是 |
| `amortizationMethod` | 仅 `STRAIGHT_LINE` | 是 |
| `startRule` | `MONTH_AFTER_IN_SERVICE` / `IN_SERVICE_MONTH` | 是 |
| `endRule` | `MATURITY_MONTH` / `MONTH_BEFORE_MATURITY` | 是 |
| `usageAccounts[]` | 非空、升序唯一；含 `expenseAccountCode`、`accumulatedAmortizationCode` | 是 |

月末材料同 `EFS-ACT-01` 第 3.3 节；`verify` 时另需 `amortization-result.json`。

## 4 处理步骤

1. 加载 `efs_core` 与共享月末装配/快照机制；**不导入** `depreciation.py`。
2. 严格加载材料，核对绑定、身份、币种、模块、期间与政策覆盖。
3. 交叉核对 `termMonths` 与 `maturityDate`（若提供）；期限不自洽即阻断。
4. 构造 `source` 投影（`efs/amortization-source/v1`），排除 `objectName`。
5. 解析前序快照（紧邻上期唯一有效 / 显式期初）。
6. 计算：`base = originalAmount − residualValue`；`monthly = quantize(base / termMonths)`；
   按起止月规则推导应摊期数；末期 `base − 已累计` 补齐，累计恰好等于基数。
7. 生成候选：借 `expenseAccountCode`，贷 `accumulatedAmortizationCode`，
   `slot = "amort-" + usage`。
8. 装配结果、判定决策、写输出或发布（同 `EFS-ACT-01`）。

## 5 规则与判定

- 起算：`MONTH_AFTER_IN_SERVICE` 自启用次月；`IN_SERVICE_MONTH` 自启用当月。
- 到期：`MATURITY_MONTH` 含到期当月；`MONTH_BEFORE_MATURITY` 止于到期前一月。
- 到期后输出 `no-amortization`（零额，不生成分录），不自动冲销、不继续摊销。
- 每期金额量化到零 → `EFS_AMORTIZATION_TERM_INVALID`（不可表示为 0 元分录）。
- 末期补齐不得越过残值；`cumulative > base` 阻断。

**阻断码**

| 代码 | 含义 |
|---|---|
| `EFS_AMORTIZATION_POLICY_MISSING` | 缺政策或版本不符 |
| `EFS_AMORTIZATION_MAPPING_MISSING` | 用途无映射 / 映射重复或未排序 |
| `EFS_AMORTIZATION_TERM_INVALID` | 期限、到期日、基数、精度或累计越界 |
| `EFS_AMORTIZATION_PRIOR_MISMATCH` | 缺前序或前序与台账不符 |
| `EFS_AMORTIZATION_SCHEDULE_MISMATCH` | 前序期数与计划不一致 |
| `EFS_AMORTIZATION_STATE_INVALID` | 身份、币种、模块或状态错配 |
| `EFS_AMORTIZATION_TERMINATION_UNSUPPORTED` | 提前终止（不支持） |
| `EFS_AMORTIZATION_CHANGE_UNSUPPORTED` | 条款变更（不支持） |
| `EFS_SNAPSHOT_*` / `EFS_PERIOD_CLOSED` / `EFS_STRUCT_*` | 共享机制与入口错误 |

## 6 输出

同 `EFS-ACT-01` 的文件集合，专业证据文件为 `amortization-result.json`
（`efs/amortization-result/v1`）：期限、到期规则、每月定额、累计、剩余期数、
摊余净值、末期补齐标记。

明细单行，`slot = amort-<usage>`，`voucherId = <executionId>/amort-<usage>`。

## 7 历史、防重与重跑

同 `EFS-ACT-01`：`businessId` 的 `sourceId = objectId`；同指纹 `duplicate`；
指纹变化且已入账 `conflict`；更正需显式授权与预期版本/摘要；重算不累加。

## 8 不支持范围与未来接入

不支持：减值、税会差异、使用寿命不确定、产量法、提前终止/处置（需新的经确认
基线）、辅助核算、红字、外币、正式记账/关账/申报。

未来接入：减值需新模块对象与版本；税务差异由税务侧处理，不进入本模块。

## 9 自检

```sh
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/amortization_cli.py verify \
    --materials dist/2.0.0/enterprise-month-end/references/amortization/example \
    --store dist/2.0.0/enterprise-month-end/references/amortization/example/snapshot-store
```
