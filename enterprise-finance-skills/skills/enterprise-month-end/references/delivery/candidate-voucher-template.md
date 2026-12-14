# 通用候选凭证模板（EFS-A03）

本模板规定“候选凭证”在交付展示中的统一形态。候选凭证**不是**正式凭证：它只有
`status=candidate`，没有正式凭证号，也不代表已过账。

## 1. 单张候选凭证

| 字段 | 说明 | 约束 |
|---|---|---|
| `voucherId` | 稳定标识 | 必须等于 `executionId + "/" + slot` |
| `slot` | 稳定用途标识 | 不得按数组位置分配；同一执行内唯一 |
| `status` | 候选状态 | **恒为 `candidate`**，绝不出现 `posted` |
| `module` / `moduleVersion` | 产生模块 | 与运行头一致 |
| `companyId` / `ledgerId` / `periodId` / `currency` | 身份 | 与全局身份一致 |
| `businessId` / `executionId` | 追溯 | 64-hex / UUID |
| `sourceSystem` / `sourceId` | 来源 | 稳定编号 |
| `summary` | 显示摘要 | 虚构，不参与身份 |
| `entries[]` | 分录 | `accountCode` / `side` / `amount`；借贷精确相等 |

分录约束：

- `side ∈ {debit, credit}`；
- `amount` 是正十进制字符串，小数位等于会计政策 `scale`；
- 科目必须在当期科目表中存在、启用且可记账；
- 借贷合计相等且大于零；
- 空分录、零金额分录、负金额、红字一律不作为正常候选展示。

## 2. 展示形态

```text
候选凭证
  slot=<slot>  voucherId=<executionId>/<slot>  status=candidate
  ------------------------------------------------------------
  side     accountCode     amount
  debit    <code>          <amount>
  credit   <code>          <amount>
  ------------------------------------------------------------
  借贷平衡：<debit total> = <credit total>  来源：<sourceSystem>/<sourceId>
```

多借多贷时逐行展开；同一 `slot` 一张凭证。

### 2.1 示例：折旧（单借单贷）

| side | accountCode | amount |
|---|---|---|
| debit | 5101 | 1900.00 |
| credit | 1602 | 1900.00 |

`slot=dep-production`，`voucherId=<executionId>/dep-production`，`status=candidate`。

### 2.2 示例：工资单位承担（一借多贷）

| side | accountCode | amount |
|---|---|---|
| debit | 5101 | 28800.00 |
| credit | 2202 | 19200.00 |
| credit | 2203 | 9600.00 |

`slot=employer`。借方 28800.00 = 贷方 19200.00 + 9600.00。

### 2.3 示例：损益结转（科目 slot）

| side | accountCode | amount |
|---|---|---|
| credit | 5101 | 150700.00 |
| debit | 4103 | 150700.00 |

`slot=5101`（slot 就是被结转科目编码）。利润科目 `4103` 的对手方向由分类决定，
不得按“借方=费用”想当然。

## 3. 候选台账（一次运行的全部候选）

| slot | 借方合计 | 贷方合计 | 平衡 | 来源 |
|---|---|---|---|---|
| dep-production | 1900.00 | 1900.00 | 是 | asset-ledger/asset-joint-01 |
| amort-operations | 1000.00 | 1000.00 | 是 | amortization-ledger/intangible-joint-01 |
| wages | 120000.00 | 120000.00 | 是 | payroll-fixture/payroll-joint-2026-12-01 |
| employer | 28800.00 | 28800.00 | 是 | payroll-fixture/payroll-joint-2026-12-01 |
| accrual | 1200.00 | 1200.00 | 是 | periodic-accrual-book/expense-item-joint-01 |

> 台账只在一张凭证内部核对借贷；**不**把不同模块的金额相加成“总借方/总贷方”。

## 4. 候选与“正式过账”的关系

| 概念 | 来源 | 展示要求 |
|---|---|---|
| 候选凭证 | 引擎 | `status=candidate`，本模板 |
| 外部过账证据 | 宿主另行取得的授权权威来源 | 只用于宿主组织展示，不使离线工具抬升 |
| 正式凭证号 | 外部过账 | **绝不**由本 Skill 生成；展示时标明“外部证据” |

- 候选 `status` 与引擎输出必须逐字一致；展示层不得改写。
- 离线工具**不校验也不使用**任何本地确认；本地确认（完整/最小/伪造）都不改变
  展示状态。
- 离线交付包最高只到“已生成候选/待复核/阻断/已计算/无需处理”；**不产生**
  “已确认入账”。
- 宿主若另行取得授权权威来源并按 `posting-evidence-template.md` 组织展示，应自行
  将外部对象/凭证号/来源定位、权威状态、身份、时间、范围与候选逐项核对；该核对
  不是本工具的输出。

## 5. 禁止项

- 不显示正式凭证号、`posted`、审批人、过账时间（除非来自外部证据并明确标注）；
- 不把候选金额汇总成“本期应入账总额”并声称是账簿事实；
- 不用红字、负数或“冲销”表达候选；
- 不把个人承担（无 slot 的工资明细）当作候选或费用；
- 不把 `decision=replace` 的新候选直接称为“更正入账”。
