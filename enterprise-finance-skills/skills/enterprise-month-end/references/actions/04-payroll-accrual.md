# EFS-ACT-04 工资计提（payroll-accrual）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-04` |
| 动作键 | `payroll-accrual` |
| 所属模块 | `payroll-accrual` |
| 包内入口 | `scripts/payroll_accrual.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1` + `efs/payroll-accrual-source/v1`、`efs/payroll-confirmation/v1` |
| 能力状态 | **部分实现** |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-04（已验收） |

**已覆盖子集**：外部已确认的部门/费用性质汇总行 → 两笔候选（工资、单位承担社保
公积金），量化、尾差、科目映射、确认绑定、重跑判定。

**未覆盖（无入口、明确排除）**：员工明细、个税、社保/公积金费率与基数计算、
代扣结算、支付、过账、关账、**跨月快照与正式发布**。

## 2 目的与适用条件

**目的**：把一个自然月、一个账套的外部已确认工资汇总，按显式科目映射转为
`wages` 与 `employer` 两条候选凭证，并给出可复算的组件级明细与执行证据。

**适用**：

- 单企业、单账套、单本位币、单自然月；
- 输入是按 `(departmentId, expenseNature)` 归集的**汇总行**，不是员工明细；
- 汇总已由外部（薪酬主管/薪酬系统）确认，并能在确认表中按摘要核对；
- 科目映射（工资/社保/公积金应付款）与当期科目快照一致且可记账。

**不适用**：需要按员工计算个税或社保基数、需要代扣代缴结算、需要支付、
需要跨月累计（YTD）承接、期间已关闭。

## 3 输入契约

### 3.1 公共上下文（必选）

`workspace-binding.json`、`company.json`、`accounting-policy.json`、
`chart-of-accounts.json`、`accounting-period.json`，语义同 `EFS-ACT-01` 第 3.1 节。

### 3.2 模块自有材料

`payroll-source.json`（`efs/payroll-accrual-source/v1`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `sourceSystem` / `sourceId` | 稳定业务批次编号，不得由文件名/时间补造 | 是 | 外部薪酬批次 | 薪酬系统 | — | — |
| `sourceRevision` | 正整数 | 是 | 外部 | 薪酬系统 | — | — |
| `confirmationRef` | `{id, sha256}`，指向确认表条目 | 是 | 外部确认 | 薪酬主管 | — | — |
| `accountMapping.revision` | 正整数 | 是 | 企业配置 | 科目映射 | — | 版本化 |
| `accountMapping.chartId` / `chartRevision` | 须与当期科目快照一致 | 是 | 企业配置 | 科目映射 | — | 当期 |
| `accountMapping.wagePayableCode` | 工资应付款科目 | 是 | 企业配置 | 科目映射 | — | 当期 |
| `accountMapping.socialInsurancePayableCode` | 社保应付款科目 | 是 | 企业配置 | 科目映射 | — | 当期 |
| `accountMapping.housingFundPayableCode` | 公积金应付款科目 | 是 | 企业配置 | 科目映射 | — | 当期 |
| `allocations[]` | 以 `(departmentId, expenseNature)` 为键的集合，解析时排序 | 是 | 外部汇总 | 薪酬系统 | — | 当期 |
| `allocations[].departmentId` / `departmentName` | 部门键 / 显示名（不进指纹） | 是 | 外部汇总 | 人事主数据 | — | — |
| `allocations[].expenseNature` | 费用性质键 | 是 | 外部汇总 | 企业口径 | — | — |
| `allocations[].expenseAccountCode` | 借方费用科目 | 是 | 外部汇总 | 科目映射 | — | 当期 |
| `allocations[].grossWages` | 应发工资，非负金额 | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `allocations[].employerSocialInsurance` | 单位承担社保，非负金额 | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `allocations[].employerHousingFund` | 单位承担公积金，非负金额 | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `allocations[].personalSocialInsurance` | 个人承担社保，非负金额 | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `allocations[].personalHousingFund` | 个人承担公积金，非负金额 | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |

`payroll-evidence.json`：`id → 确认对象`，确认对象须含 `kind=payroll-confirmation`、
`companyId`、`ledgerId`、`businessId`、`periodId`、`sourceSystem`、`sourceId`、
`sourceRevision`、`sourceContentSha256`、`confirmedAt`、`confirmedBy`。

`review.json`、`review-evidence.json`、`history.json`：EFS-01 月末复核与历史。

## 4 处理步骤

1. 严格加载 10 个显式材料文件，核对绑定、身份、币种、期间、政策覆盖与期间 `open`。
2. 解析 `payroll-source`：校验 `allocations` 集合键唯一、非空、排序；校验映射科目与科目快照一致。
3. 校验确认：`confirmationRef.sha256` = 确认对象规范摘要；确认对象与来源同企业/账套/期间/来源/版本，且 `sourceContentSha256` 等于来源内容摘要；`confirmedAt ≤ asOf` 且 `≤ startedAt`。
4. 逐行、逐组件按政策 `scale`/`rounding` 量化：`gross`、`employer-si`、`employer-hf`、`personal-si`、`personal-hf`。
5. 按科目汇总费用：`wages` 借方 = 各费用科目应发工资；`employer` 借方 = 各费用科目（单位社保 + 单位公积金）。
6. 生成候选：`wages` 贷工资应付款；`employer` 贷社保应付款 + 公积金应付款。
7. 装配结果与执行记录，按历史与指纹判定 `new`/`duplicate`/`conflict`/`replace`/`rejected`。
8. 写出单个结果文件（`--output`），或只读复算（`--verify`）。

## 5 规则与判定

- 明细 `detailId = payroll:<component>:<departmentId>:<expenseNature>`，是可公开的
  稳定核对语法：按 `component` 汇总得总额，按 `<departmentId>:<expenseNature>` 汇总得小计。
- 个人承担部分只在 `details` 呈现（`slot` 省略），**不生成候选、不进入费用、
  不进入 `posting` 投影**，因此不重复计成本。
- 零额行不生成分录；整体量化后为零 → `PAYROLL_ZERO_ACCRUAL` 警告，无候选。
- 应付款科目互不相同，且不得与任何费用科目相同。
- 借贷必须精确相等，不设容差。

**阻断码**

| 代码 | 含义 |
|---|---|
| `PAYROLL_SOURCE_UNCONFIRMED` | 未提供确认，或确认引用/摘要不匹配 |
| `PAYROLL_CONFIRMATION_MISMATCH` | 确认内容、身份、版本或时间与来源不一致 |
| `PAYROLL_ACCOUNT_UNMAPPED` | 映射科目不存在、停用或不可直接记账 |
| `PAYROLL_ACCOUNT_CONFLICT` | 应付款科目重复，或费用科目被当作应付款 |
| `PAYROLL_CHART_MISMATCH` | 映射 `chartId`/`chartRevision` 与当期快照不一致 |
| `PAYROLL_PERSONAL_EXCEEDS_GROSS` | 个人承担合计大于应发工资 |
| `PAYROLL_ROW_EMPTY` | 汇总行五个金额全为零 |
| `EFS_PERIOD_CLOSED` | 期间已关闭 |
| `EFS_STRUCT_*` / `EFS_VALUE_*` / `EFS_FILE_MISSING` | 结构、取值、文件错误 |

## 6 输出

`--output <FILE>` 写出**单个** `efs/month-end-result/v1` 结果文件（不写目录、
不写快照、不发布）。`--verify` 只读并打印
`EFS-04 payroll verification: OK` 与
`businessId=... executionId=... status=... decision=... details=... candidates=...`。

| 项 | 值 |
|---|---|
| 明细 | `payroll:<component>:<dept>:<nature>`，`slot` 仅 `wages` / `employer` |
| 候选 | `wages`、`employer` 两张 |
| 证据角色 | `chart`、`company`、`period`、`policy`、`review`、`source`（无 `opening`/`previous`） |
| 退出码 | `0` 成功；`2` 入口/材料错误（`EFS_PAYROLL_FAILED`）；`3` 用法错误 |

## 7 历史、防重与重跑

- 相同来源内容（同 `sourceContentSha256`、同上下文）重跑 → `duplicate`，不重复生成候选。
- 内容变化且无撤回/替代授权 → `conflict`，`blocked`。
- 已入账后内容变化 → `conflict`，`blocked`；相同内容 → `duplicate`。
- 撤回 + 替代授权且新指纹与授权一致 → `replace`。
- 历史 `materials.source` 由本模块自己的解析器读取（`payroll_history.py`），不用 EFS-01 固定样例来源。

## 8 不支持范围与未来接入

不支持：个税、社保/公积金费率与基数、员工明细、代扣结算、支付、过账/关账、
跨月快照与累计承接、审批、正式发布。

未来接入：若需跨月累计，需新增模块自有承接对象与快照语义（缺口 G1），并重新
独立验收；不得把"上月结果文件"当作前序快照。

## 9 自检

```sh
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/payroll_accrual.py \
    --input dist/2.0.0/enterprise-month-end/references/payroll-accrual-example \
    --verify dist/2.0.0/enterprise-month-end/references/payroll-accrual-example/result.json
```
