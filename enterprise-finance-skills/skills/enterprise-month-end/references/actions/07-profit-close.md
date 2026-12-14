# EFS-ACT-07 损益结转（profit-close）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-07` |
| 动作键 | `profit-close` |
| 所属模块 | `profit-close` |
| 包内入口 | `scripts/profit_close.py` |
| 模块版本 | `1.1.0` |
| 契约版本 | `v1` + `efs/profit-close-source/v2`、`efs/profit-close-classification/v1`、`efs/profit-close-verification/v2` |
| 能力状态 | **已实现** |
| 分类标注 | `Transform` |
| 交付阶段 | EFS-06（已验收） |

**已覆盖子集**：外部已确认的调整后余额表 → 按科目分类结转至本年利润，逐科目生成
候选凭证，并输出结转前后余额变动核对。

**明确阻断**：未确认/非外部余额表、分类缺失、科目不可记账、余额表不平、正常方向
与分类冲突、异常余额未定义处理方式。

## 2 目的与适用条件

**目的**：把一个自然月、一个账套的**已确认调整后余额表**中的损益类科目余额结转到
本年利润科目，生成候选凭证与结转核对证据。

**适用**：

- 有外部确认的调整后试算平衡表（`materialKind=confirmed-adjusted-trial-balance`、
  `origin=external`、`confirmation.confirmed=true` 且 `external=true`）；
- 有与当期科目快照绑定的分类资源（`classificationId`、`chartId`、`chartRevision`、`periodId`）；
- 余额表借贷精确平衡；
- 需要"收入/费用 → 本年利润"的月末结转候选。

**不适用**：未确认余额表、跨期调整、利润分配、所得税计提、以前年度损益调整、
多套账合并。

## 3 输入契约

### 3.1 公共上下文（必选）

`workspace-binding.json`、`company.json`、`accounting-policy.json`、
`chart-of-accounts.json`、`accounting-period.json`，语义同 `EFS-ACT-01` 第 3.1 节。

### 3.2 `source`（`efs/profit-close-source/v2`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `materialKind` | 固定 `confirmed-adjusted-trial-balance` | 是 | 外部 | 外部确认 | — | — |
| `origin` | 固定 `external` | 是 | 外部 | 外部确认 | — | — |
| `sourceSystem` | 固定 `profit-close` | 是 | 外部 | — | — | — |
| `sourceId` | 固定 `profit-close-<periodId>`（期间稳定，重导出不产生新业务键） | 是 | 外部 | — | — | 当期 |
| `export` | `{sourceSystem, sourceId, exportedAt}`，导出批次证据 | 是 | 外部 | 导出系统 | — | — |
| `chartId` / `chartRevision` | 须与当期科目快照一致 | 是 | 外部 | 账套科目表 | — | 当期 |
| `trialBalanceSha256` | 必须等于 `balances` 的规范摘要 | 是 | 外部 | 外部确认 | — | — |
| `confirmation` | `{confirmed, external, confirmedAt, confirmedBy?}` | 是 | 外部 | 外部确认 | — | `confirmedAt ≤ review.asOf` |
| `classificationRef` | `{id, sha256}`，指向分类资源 | 是 | 外部 | 外部确认 | — | — |
| `balances[]` | 按 `accountCode` 升序、唯一；`{accountCode, side, amount}` | 是 | 外部 | 已确认余额表 | 本位币 | 当期 |

### 3.3 `classification`（`efs/profit-close-classification/v1`）

| 字段 | 约束 |
|---|---|
| `classificationId` | 与 `source.classificationRef.id` 一致 |
| `companyId`/`ledgerId`/`chartId`/`chartRevision`/`periodId` | 与当前上下文逐项一致 |
| `profitAccountCode` | 本年利润科目；须在科目表存在、启用、可记账，且不得被分类为损益类 |
| `accounts[]` | 按 `code` 升序唯一；`{code, classification, normalDirection?, abnormalDirection?}` |
| `classification` | `revenue` / `expense` / `balanceSheet` |
| `normalDirection` | `revenue` 须 `credit`，`expense` 须 `debit`；冲突即阻断 |
| `abnormalDirection` | `mirror`（允许按实际余额方向镜像结转，即使与正常方向相反）或 `block`（异常方向即阻断） |

### 3.4 月末材料

`review.json`、`review-evidence.json`、`history.json`。

## 4 处理步骤

1. 加载 `--evaluate DIR`、`--bundle FILE` 或 `--example` 三种显式输入之一。
2. 校验外部确认：`materialKind`、`origin`、`confirmation.confirmed/external`、
   `confirmedAt ≤ review.asOf`、`trialBalanceSha256` 与 `balances` 摘要一致。
3. 校验分类绑定：`classificationId`、分类摘要、企业/账套/科目表/版本/期间逐项一致。
4. 校验余额表借贷精确平衡（输入平衡与候选凭证平衡是两个独立检查）。
5. 对每条余额：
   - `balanceSheet` 科目跳过（不结转）；
   - 其余必须能查科目且在分类中，科目须存在、启用、可记账；
   - 正常方向与分类一致；异常方向按 `mirror`/`block` 处理；
   - 金额按 `scale` 量化，尾差可见。
6. 生成候选：每个损益科目一张凭证，`slot = 科目编码`；
   收入类借记科目、贷记本年利润；费用类贷记科目、借记本年利润。
7. 汇总 `totalDebit`/`totalCredit`、`profitDebit`/`profitCredit`/`profitNetChange`，
   构造 `balanceVerification` 行（结转前方向/金额、结转后余额）。
8. 装配 `month-end-result` 并判定决策；打印结果，`blocked` 时退出码 `4`。

## 5 规则与判定

- 余额表必须**精确平衡**，不设容差；不平衡 → `PROFIT_CLOSE_TRIAL_BALANCE_UNBALANCED`。
- 分类必须覆盖余额表中的每个非 `balanceSheet` 科目；缺失 → `PROFIT_CLOSE_CLASSIFICATION_MISSING`。
- 分类不得引用当期科目表之外的科目 → `PROFIT_CLOSE_CLASSIFICATION_UNKNOWN_ACCOUNT`。
- 本年利润科目不得同时被分类为收入/费用 → `PROFIT_CLOSE_MAPPING_CONFLICT`。
- 异常余额方向必须显式定义；未定义 → `PROFIT_CLOSE_ABNORMAL_DIRECTION_UNDEFINED`；
  定义为 `block` 且确实异常 → `PROFIT_CLOSE_ABNORMAL_BALANCE`。
- 量化产生尾差且未定义处理 → `PROFIT_CLOSE_ROUNDING_REQUIRED`。

**阻断码**

| 代码 | 含义 |
|---|---|
| `PROFIT_CLOSE_SOURCE_KIND` | 素材不是已确认调整后余额表 |
| `PROFIT_CLOSE_SOURCE_NOT_EXTERNAL` | 来源或确认未声明为外部 |
| `PROFIT_CLOSE_SOURCE_IDENTITY` | `sourceSystem`/`sourceId` 不是固定命名 |
| `PROFIT_CLOSE_UNCONFIRMED` | 余额表未确认 |
| `PROFIT_CLOSE_CONFIRMATION_TIME` | 确认时间晚于复核 `asOf` |
| `PROFIT_CLOSE_TRIAL_BALANCE_DIGEST` | 余额表摘要与内容不符 |
| `PROFIT_CLOSE_TRIAL_BALANCE_UNBALANCED` | 输入余额表借贷不平 |
| `PROFIT_CLOSE_CLASSIFICATION_MISMATCH` | 分类引用/摘要不符 |
| `PROFIT_CLOSE_CHART_VERSION_MISMATCH` | 分类或来源不属于当期科目表版本 |
| `PROFIT_CLOSE_CLASSIFICATION_MISSING` | 余额科目无分类 |
| `PROFIT_CLOSE_CLASSIFICATION_UNKNOWN_ACCOUNT` | 分类引用科目表外科目 |
| `PROFIT_CLOSE_MAPPING_CONFLICT` | 正常方向冲突或利润科目被分类为损益 |
| `PROFIT_CLOSE_ABNORMAL_DIRECTION_UNDEFINED` | 异常方向未定义 |
| `PROFIT_CLOSE_ABNORMAL_BALANCE` | 异常余额按 `block` 阻断 |
| `PROFIT_CLOSE_ROUNDING_REQUIRED` | 需要尾差归属但未定义 |
| `PROFIT_CLOSE_ACCOUNT_UNKNOWN` / `_DISABLED` / `_NOT_POSTABLE` | 科目不可用 |
| `PROFIT_CLOSE_PROFIT_ACCOUNT_INVALID` | 利润科目不可用 |

## 6 输出

打印单个 JSON：`{ "monthEndResult": {...}, "balanceVerification": {...} }`。

| 项 | 值 |
|---|---|
| 明细 | `detailId = d-<科目编码>`，`slot = <科目编码>` |
| 候选 | 每个损益科目一张，`voucherId = <executionId>/<科目编码>` |
| 证据角色 | `chart`、`company`、`period`、`policy`、`review`、`source`（无 `opening`/`previous`） |
| 核对 | `efs/profit-close-verification/v2`：`totalDebit/Credit`、`balanced`、`trialBalanceDebit/Credit`、`profitDebit/Credit/NetChange`、逐行 `lines` |
| 退出码 | `0` 成功或 `warning`；`2` 入口/材料错误；`3` 用法错误；`4` 结果 `blocked` |

不改写输入、不写快照、不发布；无 `publish` 子命令。

## 7 历史、防重与重跑

- `businessId` 的 `sourceId` 为期间稳定的 `profit-close-<periodId>`，重复导出不产生新业务键。
- 同指纹重跑 → `duplicate`；指纹变化且已入账 → `conflict`。
- 历史 `materials.source` 由本模块解析器读取（`parse_profit_close_history`）。
- 余额表内容变化必须重新确认；`trialBalanceSha256` 覆盖余额本身，`export` 只进入
  指纹不进入业务身份。

## 8 不支持范围与未来接入

不支持：编制调整分录、利润分配、所得税、以前年度损益调整、跨期结转、多账套合并、
正式记账/关账/申报、自动把其他模块候选当作余额。

未来接入：所得税、税金及附加属于外部/后续动作（EFS-ACT-10/11）；结转后的利润
分配不在月末 Skill 范围。

## 9 自检

```sh
# <skill> 为安装后的 enterprise-month-end 目录
python3 -I -B -S <skill>/scripts/profit_close.py --example
```
