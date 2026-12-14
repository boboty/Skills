# 周期性费用计提（EFS-05）

本模块为 enterprise-month-end 的专业模块 `periodic-expense-accrual`，只处理
**一个稳定费用事项 + 一个自然月**。它复用 EFS-02 已验收的月末装配
（`month_end_assembly`）与快照机制（`month_end_snapshot`），不导入折旧、摊销、
工资或损益结转的专业计算。所有样例均为虚构。

> **普通月度批量计提请改用 `batch-periodic-accrual.md`**：`periodic_accrual.py basis`
> 与 `periodic_accrual.py accrue` 支持一份批量 JSON、一次调用输出多事项明细、汇总与
> 建议凭证，并把账套依据保存为跨会话可续算的 `basis.json`。本文件描述的
> `run / verify / publish` 是单事项、快照治理路径，仅作为底层兼容能力保留。

## 1. 边界

- 只计算 `ACCRUAL`（计提）。`PAYMENT`（付款）与 `AMORTIZATION`（摊销）是不同
  业务事实，明确阻断（`EFS_PERIODIC_NATURE_UNSUPPORTED`），不并入计提。
- 只接受本模块能兑现的反转政策：`NONE`、`MANUAL_ONLY`。模块**从不自动反转或
  冲销**；`AUTO_NEXT_PERIOD` 明确阻断（`EFS_PERIODIC_REVERSAL_UNSUPPORTED`），
  计算证据固定记录 `reversalApplied: false`。外部如需冲销，须另行授权处理，不在
  本模块。
- 不登账、不关账、不付款、不申报。候选凭证 `status` 恒为 `candidate`；正式过账
  由显式外部确认与投影单独表达。
- 缺企业会计政策、缺期初基线、缺前序、错链、跳月或摘要不符一律阻断，不猜测为
  零，不回退到最近文件，不用上次试算余额累加。

## 2. 输入材料

材料目录中的上下文与月末材料沿用 EFS-01/EFS-02：

| 文件 | 作用 |
|---|---|
| `workspace-binding.json` | `(companyId, ledgerId, currency)` 预期绑定 |
| `company.json` / `accounting-policy.json` / `chart-of-accounts.json` / `accounting-period.json` | 公共上下文；政策须覆盖整月，科目须存在、启用且可记账 |
| `review.json` / `review-evidence.json` / `history.json` | 本期复核、显式依据表与同业务历史执行 |
| `periodic-accrual-item.json` | 稳定费用事项（专业来源） |
| `periodic-accrual-policy.json` | 本模块版本化配置 |
| `opening-snapshot.json` / `opening-confirmation.json` | 首次建档或期中接入的显式期初基线 |

### 2.1 费用事项 `efs/periodic-accrual-item/v1`

| 字段 | 说明 |
|---|---|
| `itemId` | 稳定费用事项 ID，参与 `businessId` 与快照对象键 |
| `revision` | 事项版本，正整数；变化即视为新条款 |
| `expenseScope` | 显式费用范围（虚构用途描述），进入来源证据 |
| `nature` | `ACCRUAL` / `PAYMENT` / `AMORTIZATION`，仅 `ACCRUAL` 可计算 |
| `startPeriod` / `endPeriod` | 显式起止期间，闭区间，`YYYY-MM` |
| `frequency` | `MONTHLY` / `QUARTERLY` / `SEMIANNUAL` / `ANNUAL` |
| `amountPerOccurrence` | 每次发生额，十进制字符串，须为正 |
| `expenseAccountCode` | 借方费用科目 |
| `accrualAccountCode` | 贷方计提负债科目，须与费用科目不同 |
| `reversalPolicy` | `NONE` / `MANUAL_ONLY` / `AUTO_NEXT_PERIOD` |
| `policyId` / `policyRevision` | 引用的本模块配置版本，须与提供的一致 |

### 2.2 模块配置 `efs/periodic-accrual-policy/v1`

`supportedFrequencies`、`supportedNatures`、`supportedReversalPolicies` 为显式
白名单。配置本身不得超模块能力：声明 `PAYMENT`/`AMORTIZATION` 或
`AUTO_NEXT_PERIOD` 视为错误政策（`EFS_PERIODIC_POLICY_INVALID`）。

## 3. 计划与当期计算

令 `interval = FREQUENCY_MONTHS[frequency]`。发生期间为
`startPeriod, startPeriod+interval, … ≤ endPeriod`，`totalOccurrences` 为个数。

`occurrencesThrough(P)` = `[startPeriod, P]` 内已发生次数：

- `P < startPeriod`：0；
- `P > endPeriod`：`totalOccurrences`；
- 否则 `(index(P) − index(startPeriod)) // interval + 1`。

当期状态：

| 状态 | 条件 | 当期计提 |
|---|---|---|
| `not-started` | 当期早于 `startPeriod` | 0 |
| `accrued` | 当期为发生期间 | `amountPerOccurrence` 按政策 scale 量化 |
| `not-scheduled` | 期间内但非发生期间 | 0 |
| `expired` | 当期晚于 `endPeriod`（到期停止） | 0 |

- 每次发生额按公共会计政策的 scale 与舍入量化；明细的
  `roundingDelta = amount − rawAmount` 可见，量化到零的正金额阻断。
- 累计 `cumulativeAccrued = Σ 量化后的发生额`，是逐期独立复算的权威值。
- 到期后不再计提；快照内容冻结 `occurrencesDone = totalOccurrences`、
  `remainingOccurrences = 0`、`nextOccurrencePeriod = null`，状态 `expired`。
  之后月份仍以零计提快照延续链，绝不自动冲销。

## 4. 连续承接与快照

快照 `content` 由模块定义，包含事项版本、范围、起止、频率、金额、科目、反转
政策、配置版本、scale、总次数、已完成次数、累计、剩余、上次/下次发生期间与状态。

- 每月只接受同企业、同账套、同本位币、同模块、同 `itemId`、紧邻上期且唯一有效
  的已确认前序；12 月→次年 1 月同样按相邻自然月处理。
- 前序的每一项条款必须与当前事项一致，`occurrencesDone` 必须等于
  `occurrencesThrough(前序期间)`，累计必须等于“量化发生额 × 已完成次数”，
  剩余/上次/下次/状态必须自洽；否则 `EFS_PERIODIC_PRIOR_MISMATCH` 或
  `EFS_PERIODIC_SCHEDULE_MISMATCH` 阻断。
- 首次建档或期中接入必须显式提供经确认的期初基线与确认；缺失
  `EFS_SNAPSHOT_MISSING`，不把找不到文件解释为零。
- 跳月、断链、摘要不符、多有效版本、无确认版本、遗留锁/临时文件由快照机制阻断。
- 同一月份重复运行：同输入指纹为 `duplicate`，不新发候选、不新增快照；指纹变化
  且前版已 `posted` 为 `conflict`/`blocked`，不重发全额；未入账替换需显式的撤回
  与替代依据（公共月末契约）。

## 5. 命令（仅虚构材料）

从安装包根目录执行（`<skill>` 为安装后的 `enterprise-month-end` 目录）：

```sh
# 生成候选结果与专业计算证据
python3 -I -B -S <skill>/scripts/periodic_accrual.py run \
    --materials DIR --store STORE --out OUT \
    [--opening F --opening-confirmation F] \
    [--execution-id UUID] [--started-at TS]

# 用同一材料复算并核对已记录结果
python3 -I -B -S <skill>/scripts/periodic_accrual.py verify \
    --materials DIR --store STORE

# 由显式外部确认发布本月快照
python3 -I -B -S <skill>/scripts/periodic_accrual.py publish \
    --materials DIR --store STORE --confirmation F \
    [--confirmation-evidence F] [--result F] [--out OUT]
```

`run` 写出 `month-end-result.json`、`execution-record.json`、`voucher.json`（有候选时）、
`periodic-accrual-result.json`、`snapshot-draft.json` 与 `summary.txt`。发布必须
由调用者显式提供 `period-close` 确认；`notRequired` 只适用于无候选月份（如到期
停止月），`posted` 须携带与候选逐项一致的正式投影。程序不自动发布，也不把候选
当作已入账。

## 6. 计算证据

`periodic-accrual-result.json`（`efs/periodic-accrual-result/v1`）记录：

- `item` 与 `policy`：事项条款与配置版本；
- `prior`：前序 `periodId`、整份快照 `sha256`、已完成次数与累计；
- `schedule`：起止、频率、间隔、总次数、发生期间列表、当期状态、上次/下次发生
  期间；
- `computation`：每次发生额、当期计提、累计、已完成、剩余、scale、
  `reversalPolicy`、`reversalApplied: false`；
- `status` 与空 `issues`。

公共执行记录的证据角色为 `chart`、`company`、`period`、`policy`、`review`、
`source`，需要前序时增加 `opening` 或 `previous`，二者互斥。`source` 是本模块
`efs/periodic-accrual-source/v1` 投影，含全部影响金额的字段。计算指纹
`inputSha256` 覆盖除 `company`/`review` 外的证据；事项条款、配置、科目或前序
变化都会改变指纹并要求重新复核。

## 7. 稳定错误码

| 错误码 | 含义 |
|---|---|
| `EFS_PERIODIC_ITEM_INVALID` | 事项结构非法 |
| `EFS_PERIODIC_TERM_INVALID` | 起止期间非法（如止早于起） |
| `EFS_PERIODIC_POLICY_MISSING` | 引用配置缺失或版本不符 |
| `EFS_PERIODIC_POLICY_INVALID` | 配置超出模块能力或空列表/重复 |
| `EFS_PERIODIC_NATURE_UNSUPPORTED` | 付款/摊销等非计提事项 |
| `EFS_PERIODIC_FREQUENCY_UNSUPPORTED` | 配置不支持该频率 |
| `EFS_PERIODIC_REVERSAL_UNSUPPORTED` | 需要自动反转/冲销 |
| `EFS_PERIODIC_ACCOUNT_INVALID` | 费用与计提科目相同 |
| `EFS_PERIODIC_AMOUNT_INVALID` | 金额非正或量化到零 |
| `EFS_PERIODIC_PRIOR_MISSING` | 缺经确认前序 |
| `EFS_PERIODIC_PRIOR_MISMATCH` | 前序条款/累计/状态与计划不符 |
| `EFS_PERIODIC_SCHEDULE_MISMATCH` | 完成次数不连续 |
| `EFS_PERIODIC_STATE_INVALID` | 身份、币种、模块或科目快照错配 |

## 8. 批量入口（EFS-07，普通月度计提的主路径）

`periodic_accrual.py` 在保留 `run / verify / publish` 的同时新增两个子命令；它们
复用本文件的调度、量化与状态口径（`periodic_accrual_engine` 暴露的纯计算），但不再
要求期初快照、复核材料或历史执行：

```sh
# 首次：保存依据 + 计算当月多事项 + 输出建议凭证（1 次调用）
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-01 --input batch.json --save-basis \
    --state <state_root> --out <out_dir>

# 次月：只给期间与状态根，不重传清单
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-02 --state <state_root> --out <out_dir>

# 新增 / 变更事项
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action add|update --state <state_root> --input delta.json
```

- 状态根必须在安装目录之外；按 `companyId/ledgerId` 隔离，使用
  `periodic-expense-accrual/basis.json` 与 `runs/<periodId>.json`。
- 金额/条款变更必须带明确 `effectivePeriod`；生效前历史不变，累计按各期有效版本复算。
- `itemName` 也随 `effectivePeriod` 版本化：改名不改写生效前历史。`occurrencesDone`
  是截至目标期间实际发生的计提次数（跨版本正向推算），`remainingOccurrences` 为当前
  生效版本的未来计划次数；`lastOccurrencePeriod` 是实际已发生的最后一期，
  `nextOccurrencePeriod` 是当前版本的下一期。
- 输出为 `periodic-batch-result.json`、`summary.md`、`details.csv`，科目齐全且无阻断时
  另出 `voucher.json`（`candidate`、未入账、借贷平衡）。
- 字段、批量 JSON 示例、首次/续算/新增/变更/到期命令、输出字段、边界与宿主自检清单
  见 `batch-periodic-accrual.md`；虚构样例见 `periodic-batch-example/`。

## 9. 已知限制

- 单事项快照路径（`run/verify/publish`）不支持事项条款在跨月间变更后的自动承接；
  批量路径通过版本化 `effectivePeriod` 承接，见 `batch-periodic-accrual.md`。
- 不支持自动反转、红字、辅助核算维度或负金额；发现即阻断。
- 不实现正式记账、关账、审批、差额调整或跨设备唯一性；这些由外部确认流程负责。
- 本地快照只保证文件层面的原子与单发布者，摘要不能证明操作者身份或账簿事实。
