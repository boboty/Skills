# EFS-ACT-06 周期性费用计提（periodic-expense-accrual）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-06` |
| 动作键 | `periodic-expense-accrual` |
| 所属模块 | `periodic-expense-accrual` |
| 包内入口 | `scripts/periodic_accrual.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1` + `efs/periodic-accrual-item/v1`、`efs/periodic-accrual-policy/v1`、`efs/periodic-accrual-source/v1` |
| 能力状态 | **已实现**（仅 `ACCRUAL` 性质） |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-05（已验收） |

**已覆盖子集**：单费用事项、单自然月、显式起止期间与频率、按期计提、到期停止、
跨月承接、显式反转政策（`NONE`/`MANUAL_ONLY`）。

**明确阻断**：`nature=PAYMENT`/`AMORTIZATION`、`reversalPolicy=AUTO_NEXT_PERIOD`、
事项条款跨月变更、辅助核算、红字、负金额。

## 2 目的与适用条件

**目的**：对单个稳定的周期性费用事项（如按月租金、按季服务费），按显式计划判断
当期是否属于发生期间，计提当期金额并生成一条候选凭证，同时维护累计与承接状态。

**适用**：单事项、单账套、单本位币、单自然月；`nature=ACCRUAL`；起止期间、频率、
每次金额、费用与计提科目均显式；有经确认期初或紧邻上期前序。

**不适用**：付款、摊销性质、需要自动反转/冲销、跨期条款变更、按实际用量结算。

## 3 输入契约

### 3.1 公共上下文（必选）

同 `EFS-ACT-01` 第 3.1 节，另需 `accounting-period.json` 为 `open`。

### 3.2 专业对象

`periodic-accrual-item.json`（`efs/periodic-accrual-item/v1`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `itemId` | 单段 ID，参与 `businessId` 与快照对象键 | 是 | 费用台账 | 合同/审批 | — | — |
| `revision` | 正整数；变化即视为新条款 | 是 | 费用台账 | 合同/审批 | — | — |
| `expenseScope` | 显式费用范围描述，进入来源证据 | 是 | 费用台账 | 合同/审批 | — | — |
| `nature` | `ACCRUAL`（本动作唯一可算） | 是 | 费用台账 | 业务性质 | — | — |
| `startPeriod` / `endPeriod` | `YYYY-MM` 闭区间，止不得早于起 | 是 | 费用台账 | 合同/审批 | — | 受益期 |
| `frequency` | `MONTHLY`/`QUARTERLY`/`SEMIANNUAL`/`ANNUAL` | 是 | 费用台账 | 合同/审批 | — | — |
| `amountPerOccurrence` | 每次发生额，十进制字符串，须为正 | 是 | 费用台账 | 合同/审批 | 本位币 | 每次 |
| `expenseAccountCode` | 借方费用科目 | 是 | 科目映射 | 企业口径 | — | 当期 |
| `accrualAccountCode` | 贷方计提负债科目，须与费用科目不同 | 是 | 科目映射 | 企业口径 | — | 当期 |
| `reversalPolicy` | `NONE`/`MANUAL_ONLY`（`AUTO_NEXT_PERIOD` 阻断） | 是 | 费用台账 | 企业政策 | — | — |
| `policyId` / `policyRevision` | 须与随附配置逐字一致 | 是 | 模块配置 | 企业政策 | — | 版本化 |

`periodic-accrual-policy.json`（`efs/periodic-accrual-policy/v1`）

| 字段 | 约束 |
|---|---|
| `supportedFrequencies` | 非空、无重复；须包含事项所用频率 |
| `supportedNatures` | 只能含 `ACCRUAL`；声明其他性质视为错误政策 |
| `supportedReversalPolicies` | 只能含 `NONE`/`MANUAL_ONLY`；声明自动反转视为错误政策 |

### 3.3 月末材料（必选）

`review.json`、`review-evidence.json`、`history.json`；首次/期中另需
`opening-snapshot.json` + `opening-confirmation.json`。

## 4 处理步骤

1. 严格加载材料，核对绑定、身份、币种、模块、期间与政策覆盖。
2. 校验配置白名单不超模块能力（`EFS_PERIODIC_POLICY_INVALID`）。
3. 计算发生期间：`interval = FREQUENCY_MONTHS[frequency]`，
   发生期 = `startPeriod, startPeriod+interval, … ≤ endPeriod`，`totalOccurrences` 为个数。
4. `occurrencesThrough(P)`：`P < start` 为 0；`P > end` 为总次数；否则
   `(index(P) − index(start)) // interval + 1`。
5. 判定当期状态：

| 状态 | 条件 | 当期计提 |
|---|---|---|
| `not-started` | 当期早于 `startPeriod` | 0 |
| `accrued` | 当期为发生期间 | `amountPerOccurrence` 按 `scale` 量化 |
| `not-scheduled` | 期间内但非发生期间 | 0 |
| `expired` | 当期晚于 `endPeriod` | 0（到期停止） |

6. 校验前序：条款逐项一致；`occurrencesDone = occurrencesThrough(前序期间)`；
   累计 = 量化发生额 × 已完成次数；剩余/上次/下次/状态自洽。
7. 生成候选：借 `expenseAccountCode`、贷 `accrualAccountCode`，`slot="accrual"`；
   零额月份不生成候选。
8. 装配结果与专业证据，判定决策；`run` 写输出，`verify` 只读复算，
   `publish` 凭显式确认发布快照。

## 5 规则与判定

- 每次发生额按公共会计政策 `scale`/`rounding` 量化；量化到零的正金额阻断。
- 累计 `cumulativeAccrued` 是逐期独立复算的权威值，不由上月文件累加。
- 到期后冻结 `occurrencesDone=totalOccurrences`、`remainingOccurrences=0`、
  `nextOccurrencePeriod=null`，此后仍以零计提快照延续链。
- 模块**从不自动反转或冲销**；计算证据固定 `reversalApplied: false`。

**阻断码**

| 代码 | 含义 |
|---|---|
| `EFS_PERIODIC_ITEM_INVALID` | 事项结构非法 |
| `EFS_PERIODIC_TERM_INVALID` | 起止期间非法 |
| `EFS_PERIODIC_POLICY_MISSING` | 引用配置缺失或版本不符 |
| `EFS_PERIODIC_POLICY_INVALID` | 配置超出能力、空列表或重复 |
| `EFS_PERIODIC_NATURE_UNSUPPORTED` | 付款/摊销等非计提事项 |
| `EFS_PERIODIC_FREQUENCY_UNSUPPORTED` | 配置不支持该频率 |
| `EFS_PERIODIC_REVERSAL_UNSUPPORTED` | 需要自动反转/冲销 |
| `EFS_PERIODIC_ACCOUNT_INVALID` | 费用与计提科目相同 |
| `EFS_PERIODIC_AMOUNT_INVALID` | 金额非正或量化到零 |
| `EFS_PERIODIC_PRIOR_MISSING` | 缺经确认前序 |
| `EFS_PERIODIC_PRIOR_MISMATCH` | 前序条款/累计/状态与计划不符 |
| `EFS_PERIODIC_SCHEDULE_MISMATCH` | 完成次数不连续 |
| `EFS_PERIODIC_STATE_INVALID` | 身份、币种、模块或科目快照错配 |
| `EFS_SNAPSHOT_*` / `EFS_PERIOD_CLOSED` / `EFS_STRUCT_*` | 共享机制与入口错误 |

## 6 输出

`run` 写 `--out`：`month-end-result.json`、`execution-record.json`、
`voucher.json`（有候选时）、`periodic-accrual-result.json`（`efs/periodic-accrual-result/v1`）、
`snapshot-draft.json`、`summary.txt`（含 `accrualStatus`、`occurrencesDone`、
`cumulativeAccrued`）。

专业证据含：`item`/`policy` 版本、`prior`（期间/整份摘要/已完成次数/累计）、
`schedule`（起止/频率/间隔/总次数/发生期间列表/当期状态/上次与下次）、
`computation`（每次金额/当期计提/累计/已完成/剩余/`scale`/反转政策）。

明细单行，`slot="accrual"`，`voucherId=<executionId>/accrual`。

`publish` 只写受控 `--store`，快照键为 `itemId`；`notRequired` 只适用于无候选月份
（如 `not-scheduled`/`expired`），`posted` 须携带与候选逐项一致的正式投影。

## 7 历史、防重与重跑

- 同输入指纹 → `duplicate`，不新发候选、不新增快照。
- 指纹变化且前版已 `posted` → `conflict`/`blocked`，不重发全额。
- 未入账时，公共历史层支持显式撤回（`withdrawals`）与替代授权（`replacementRef`），
  判定为 `replace` 并生成新候选、记录 `previousExecutionId`；这是五个入口共有的
  历史层机制。
- 但**已发布快照不可由本入口更正**：`periodic_accrual.py publish` 没有
  `--correction-*` 参数，`store.publish` 也不传 `correction`。因此本入口只能发布
  首个版本或同内容幂等重发；同一期间存在不同内容的确认版本时返回
  `EFS_SNAPSHOT_CONFLICT`（"an explicit correction is required"）。
- 已入账后内容变化一律阻断，且本模块**没有差额引擎**：不计算应计差额、不生成
  调整凭证；需要更正已发布版本时，只能走折旧/摊销入口的能力或另行立项。
- 跳月、断链、摘要不符、多有效版本、无确认版本、遗留锁/临时文件一律阻断。

## 8 不支持范围与未来接入

不支持：付款与摊销性质、自动反转、红字、辅助核算、负金额、事项条款跨月变更后的
自动承接、正式记账/关账/审批、跨设备唯一性。

未来接入：若需自动反转，必须新增显式反转动作与授权，不得在本模块内隐式冲销；
条款变更需新的经确认基线。

## 9 自检

```sh
STORE=$(mktemp -d)
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/periodic_accrual.py run \
    --materials dist/2.0.0/enterprise-month-end/references/periodic_accrual-example \
    --store "$STORE" --out "$STORE/out" \
    --opening dist/2.0.0/enterprise-month-end/references/periodic_accrual-example/opening-snapshot.json \
    --opening-confirmation dist/2.0.0/enterprise-month-end/references/periodic_accrual-example/opening-confirmation.json \
    --execution-id 33333333-3333-4333-a333-333333333333 \
    --started-at 2026-03-31T10:00:00Z
cat "$STORE/out/summary.txt"   # 预期 status=success decision=new candidates=1
```

`--started-at` 必须落在虚构样例的复核窗口内（`review.json` 的
`asOf=2026-03-31T10:00:00Z`、`validUntil=2026-03-31T10:00:01Z`）。省略它时程序取
当前时间，窗口早已过期，会得到 `rejected`/`blocked`（`EFS_EVIDENCE_EXPIRED`）而
不产生候选——这是证据有效期规则，不是计算失败。
