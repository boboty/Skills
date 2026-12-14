# EFS-ACT-05 社保公积金计提（payroll-accrual / employer 承担）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-05` |
| 动作键 | `payroll-accrual`（`employer` 候选 + `personal-*` 明细） |
| 所属模块 | `payroll-accrual` |
| 包内入口 | `scripts/payroll_accrual.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1` + `efs/payroll-accrual-source/v1` |
| 能力状态 | **部分实现** |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-04（已验收，与工资同模块） |

**已覆盖子集**：单位承担的社保、公积金随工资一并计入费用并形成应付款；个人承担
部分以明细呈现（不生成候选）。

**未覆盖（无入口）**：社保/公积金费率与缴费基数计算、申报、缴纳、个人代扣结算、
补缴/退费、跨月累计。

## 2 目的与适用条件

**目的**：把外部已确认的**单位承担**社保与公积金计入当期费用，形成社保应付款与
公积金应付款两条贷方；同时把**个人承担**部分作为明细呈现，供人工核对代扣口径。

**适用**：

- 汇总行已包含 `employerSocialInsurance`、`employerHousingFund`、
  `personalSocialInsurance`、`personalHousingFund` 四个显式金额；
- 映射提供 `socialInsurancePayableCode`、`housingFundPayableCode`；
- 需要"费用化 + 应付款"的月末计提，而不是实际缴纳。

**不适用**：按人员/险种计算费率与基数、生成申报表、实际缴纳、个人代扣的
往来结算（本次明确不生成个人结算候选）。

## 3 输入契约

公共上下文与 `payroll-source.json` / `payroll-evidence.json` 结构同
`EFS-ACT-04` 第 3 节；本动作关注以下字段：

| 字段 | 语义 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `allocations[].employerSocialInsurance` | 单位承担社保 | 是 | 外部汇总 | 社保核定/薪酬系统 | 本位币 | 当期 |
| `allocations[].employerHousingFund` | 单位承担公积金 | 是 | 外部汇总 | 公积金核定/薪酬系统 | 本位币 | 当期 |
| `allocations[].personalSocialInsurance` | 个人承担社保（仅明细） | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `allocations[].personalHousingFund` | 个人承担公积金（仅明细） | 是 | 外部汇总 | 薪酬系统 | 本位币 | 当期 |
| `accountMapping.socialInsurancePayableCode` | 社保应付款科目 | 是 | 企业配置 | 科目映射 | — | 当期 |
| `accountMapping.housingFundPayableCode` | 公积金应付款科目 | 是 | 企业配置 | 科目映射 | — | 当期 |

旧字段 `personalSocialInsurancePayableCode`、`personalHousingFundPayableCode` 为
可选遗留字段：可以出现，但**不参与计算、不生成候选**。

## 4 处理步骤

1. 同 `EFS-ACT-04` 的加载、校验、确认绑定与量化。
2. `employer` 候选借方：按费用科目汇总 `employerSocialInsurance + employerHousingFund`；
   贷方：社保应付款 = Σ 单位社保，公积金应付款 = Σ 单位公积金。
3. `personal-*` 只写入 `details`（`detailId = payroll:personal-si|personal-hf:<dept>:<nature>`，`slot` 省略）。
4. 校验应付款科目不与费用科目冲突、三者互不相同、均存在且可记账。
5. 装配结果并判定决策；不生成个人结算候选，不生成 `posting` 投影。

## 5 规则与判定

- 单位承担进入费用与应付款，借贷精确平衡。
- 个人承担**不进入费用**，因此不重复计成本；只在明细中呈现，供人工核对。
- 个人承担合计 > 应发工资 → `PAYROLL_PERSONAL_EXCEEDS_GROSS`（口径异常，阻断）。
- 社保/公积金应付款科目缺失或不可记账 → `PAYROLL_ACCOUNT_UNMAPPED`。
- 应付款科目重复或与费用科目相同 → `PAYROLL_ACCOUNT_CONFLICT`。

其余阻断码同 `EFS-ACT-04` 第 5 节。

## 6 输出

与 `EFS-ACT-04` 同一个结果文件；`employer` 候选的两条贷方分别为社保应付款与
公积金应付款；`details` 中可见 `employer-si`、`employer-hf`、`personal-si`、
`personal-hf` 四类组件。

## 7 历史、防重与重跑

同 `EFS-ACT-04`：变更任一单位/个人金额都会改变 `sourceContentSha256` 与输入指纹，
需要重新确认与复核；不得在未确认的情况下改动汇总行。

## 8 不支持范围与未来接入

不支持：费率/基数计算、险种拆分、申报与缴纳、个人代扣结算、补缴退费、跨月累计、
辅助核算（部门维度已由 `departmentId` 表达，其他维度不支持）。

未来接入：个人代扣结算需要新的候选 slot 与科目契约（当前遗留字段仅保留兼容，
不产生分录）；不得用 `notRequired` 掩盖应入账金额。

## 9 自检

同 `EFS-ACT-04`（同一入口与样例；样例中含单位与个人承担四类金额）。
