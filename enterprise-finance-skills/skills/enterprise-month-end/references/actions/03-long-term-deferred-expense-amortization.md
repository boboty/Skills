# EFS-ACT-03 长期待摊费用摊销（generic-amortization / LONG_TERM_DEFERRED_EXPENSE）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-03` |
| 动作键 | `generic-amortization` + `category=LONG_TERM_DEFERRED_EXPENSE` |
| 所属模块 | `generic-amortization` |
| 包内入口 | `scripts/amortization_cli.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1` + `efs/amortization-ledger/v1`、`efs/amortization-policy/v1` |
| 能力状态 | **部分实现** |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-03（已验收） |

**已覆盖子集**：单对象、单月、直线法、显式期限与到期、尾期清零、到期停止、
跨期承接、显式科目映射。

**未覆盖（明确阻断）**：提前终止/提前转销、减值、税会差异、辅助核算、红字、
外币、按受益对象分摊到多科目（单一 `usage` 映射）。

## 2 目的与适用条件

**目的**：对单个长期待摊费用对象（如经营租入固定资产改良支出、开办费按期摊销），
按显式政策计算本期摊销额并生成候选凭证。

**适用**：单对象、单账套、单本位币、单自然月；`category=LONG_TERM_DEFERRED_EXPENSE`；
直线法；受益期显式；有经确认期初或紧邻上期前序。

**不适用**：受益对象跨多个部门/科目需拆分（当前 `usage` 只映射一组科目）、
提前终止、减值、摊销年限变更（条款变更即阻断）。

## 3 输入契约

公共上下文同 `EFS-ACT-01` 第 3.1 节。

专业对象与 `EFS-ACT-02` 相同结构，差异在取值与科目语义：

| 字段 | 本动作取值 / 语义 |
|---|---|
| `category` | 必须 `LONG_TERM_DEFERRED_EXPENSE` |
| `originalAmount` | 长期待摊费用初始发生额 |
| `residualValue` | 通常为 `0`，但必须显式给出，不默认 |
| `termMonths` | 受益期月数，正整数 |
| `inServiceDate` | 受益期起始日（非付款日） |
| `maturityDate` | 可选；提供时须与 `termMonths` 自洽 |
| `usageAccounts[].expenseAccountCode` | 借方：按受益对象归集的费用科目 |
| `usageAccounts[].accumulatedAmortizationCode` | 贷方：长期待摊费用科目（或企业设的摊销科目），由政策显式给出，**不按编码推断** |

月末材料同 `EFS-ACT-01` 第 3.3 节。

## 4 处理步骤

与 `EFS-ACT-02` 完全一致（同一引擎、同一入口），仅 `category` 取值与科目映射语义
不同；引擎不因类别改变算法，也不在类别间共享状态。

## 5 规则与判定

- 摊销基数 = `originalAmount − residualValue`，须为正；
- 每月定额按 `scale`/`rounding` 量化；末期补齐使累计恰好等于基数；
- 到期后输出 `no-amortization`，不自动转销、不继续摊销；
- 提前终止 → `EFS_AMORTIZATION_TERMINATION_UNSUPPORTED`；
- 摊销年限或金额条款变化 → `EFS_AMORTIZATION_CHANGE_UNSUPPORTED`（需新的经确认基线）。

阻断码同 `EFS-ACT-02` 第 5 节。

## 6 输出

同 `EFS-ACT-02`：`amortization-result.json` + `month-end-result.json` 等；
明细单行，`slot = amort-<usage>`。

## 7 历史、防重与重跑

同 `EFS-ACT-02`。`businessId` 的 `sourceId = objectId`；类别变化属于来源变化，
会改变输入指纹并触发重新复核，不得在同一对象上静默改类。

## 8 不支持范围与未来接入

不支持：按受益对象拆分到多组科目、提前转销、减值、税会差异、辅助核算、红字、
外币、正式记账/关账/申报。

未来接入：多科目分摊需要新的映射结构与 `schemaVersion`；当前单一 `usage` 映射
不足以表达，遇到即阻断而不是平均分摊。

## 9 自检

同 `EFS-ACT-02`（同一入口与同一共享机制）。
