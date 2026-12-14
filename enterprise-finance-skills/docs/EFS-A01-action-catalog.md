# EFS-A01 动作索引与覆盖矩阵

2026-12-14 · EFS-A01 · 基线 `04e0f03` · 安装包 `enterprise-month-end` `2.0.0`

本文件给出 14 个月末动作的索引、能力状态判定依据、覆盖矩阵与缺口建议。矩阵只用
**实际源码、入口、内部契约与真实输出结构**定位已实现部分，不按计划推断。

动作级 IPO 契约见 `skills/enterprise-month-end/references/actions/`。

## 1. 动作索引

| ID | 动作 | 模块 | 入口（包内） | 模块版本 | 状态 | 标注 |
|---|---|---|---|---|---|---|
| EFS-ACT-01 | 固定资产折旧 | `fixed-asset-depreciation` | `scripts/enterprise_month_end.py` | 1.0.0 | 已实现 | Compute |
| EFS-ACT-02 | 无形资产摊销 | `generic-amortization` | `scripts/amortization_cli.py` | 1.0.0 | 部分实现 | Compute |
| EFS-ACT-03 | 长期待摊费用摊销 | `generic-amortization` | `scripts/amortization_cli.py` | 1.0.0 | 部分实现 | Compute |
| EFS-ACT-04 | 工资计提 | `payroll-accrual` | `scripts/payroll_accrual.py` | 1.0.0 | 部分实现 | Compute |
| EFS-ACT-05 | 社保公积金计提 | `payroll-accrual` | `scripts/payroll_accrual.py` | 1.0.0 | 部分实现 | Compute |
| EFS-ACT-06 | 周期性费用计提 | `periodic-expense-accrual` | `scripts/periodic_accrual.py` | 1.0.0 | 已实现 | Compute |
| EFS-ACT-07 | 损益结转 | `profit-close` | `scripts/profit_close.py` | 1.1.0 | 已实现 | Transform |
| EFS-ACT-08 | 销售成本 | — | — | — | 仅定义未实现 | Native |
| EFS-ACT-09 | 增值税期末结转 | — | — | — | 仅定义未实现 | Native |
| EFS-ACT-10 | 税金及附加 | — | — | — | 仅定义未实现 | Native |
| EFS-ACT-11 | 所得税 | — | — | — | 仅定义未实现 | Native |
| EFS-ACT-12 | 差额调整 / 凭证更正 | 共享机制 | `enterprise_month_end.py`、`amortization_cli.py` 的 `publish --correction-*`（周期计提入口无此参数） | — | 部分实现 | Transform + Verify |
| EFS-ACT-13 | 月末账务检查 | — | — | — | 仅定义未实现 | Verify |
| EFS-ACT-14 | 月末处理任务编排 | — | — | — | 仅定义未实现 | Transform |

## 2. 能力状态判定依据

| 动作 | 判定依据（源码 / 入口 / 契约 / 输出） |
|---|---|
| 01 | `depreciation.py`：`MODULE="fixed-asset-depreciation"`、`MODULE_VERSION="1.0.0"`、`AssetLedger`/`DepreciationPolicy`、`compute`、`build_month_snapshot`；`enterprise_month_end.py` 的 `run/verify/publish`；输出 `depreciation-result.json` + `month-end-result.json` |
| 02 | `amortization.py`：`CATEGORIES=("INTANGIBLE_ASSET","LONG_TERM_DEFERRED_EXPENSE")`、`AmortizationLedger.category`、`E_AMORT_TERMINATION_UNSUPPORTED`；同一入口按 `category` 取值区分两类对象；输出 `amortization-result.json` |
| 03 | 同上，`category=LONG_TERM_DEFERRED_EXPENSE`；`END_RULES=("MATURITY_MONTH","MONTH_BEFORE_MATURITY")`；贷方科目为累计摊销/待摊科目 |
| 04 | `payroll_engine.py`：`MODULE="payroll-accrual"`、`evaluate_payroll`、slot `wages`/`employer`；`payroll_source.py`：`PayrollSource`/`Allocation`/`AccountMapping`；仅汇总行，无员工明细、无费率基数、无个税 |
| 05 | 同模块：`employerSocialInsurance`/`employerHousingFund` 进入 `employer` 候选；`personal-*` 只出现在 `details` 且无 slot；`socialInsurancePayableCode`/`housingFundPayableCode` 为显式映射 |
| 06 | `periodic_accrual_engine.py`：`SUPPORTED_NATURES=("ACCRUAL",)`、`SUPPORTED_REVERSAL_POLICIES=("NONE","MANUAL_ONLY")`、`compute_periodic`、状态 `accrued/not-scheduled/not-started/expired` |
| 07 | `profit_close.py`：`MODULE="profit-close"`、`MODULE_VERSION="1.1.0"`、`ProfitCloseSource`（`materialKind=confirmed-adjusted-trial-balance`、`origin=external`）、`ProfitCloseClassification`、`_compute_close`、`balanceVerification` |
| 08–11 | 无模块、无入口、无版本；`contracts/v1/` 无对应对象；输出中不存在相关 slot 或证据 |
| 12 | 共享机制：`month_end_snapshot.py` 的 `supersedes`/`E_SNAPSHOT_CORRECTION`；`enterprise_month_end.py:303-330` 与 `amortization_cli.py:294-321` 构造并传入 `correction=`（三个 `--correction-*` 参数）；`periodic_accrual.py` 的 `store.publish` **不传** `correction`、`publish` 子命令无这三个参数；差额仅有边界规则（`EFS-01-contracts.md` 5.3），无调整凭证生成 |
| 13–14 | 无模块、无入口；`docs/EFS-01-architecture.md` 第 5 节把它们列为 EFS-07/EFS-08 |

## 3. 覆盖矩阵

图例：`✔` 已实现　`◐` 部分实现　`—` 未实现（无可执行能力）　`◆` 外部系统职责

| 动作 | 输入契约 | 计算引擎 | 候选凭证 | 跨月快照 | 显式确认发布 | 历史防重/替代 | 专业证据 | CLI |
|---|---|---|---|---|---|---|---|---|
| 01 折旧 | ✔ 公共 7 + 台账 + 政策 | ✔ 直线法 | ✔ 1 张 `dep-<usage>` | ✔ | ✔ | ✔ | ✔ `depreciation-result.json` | ✔ |
| 02 无形摊销 | ◐ 台账 `category=INTANGIBLE_ASSET` | ◐ 直线法，无减值 | ✔ 1 张 `amort-<usage>` | ✔ | ✔ | ✔ | ✔ `amortization-result.json` | ✔ |
| 03 长摊 | ◐ `category=LONG_TERM_DEFERRED_EXPENSE` | ◐ 直线法 | ✔ 1 张 `amort-<usage>` | ✔ | ✔ | ✔ | ✔ 同上 | ✔ |
| 04 工资 | ◐ 汇总行，无员工明细 | ◐ 量化/归集，无个税 | ✔ `wages` + `employer` | — 无快照 | — 无发布 | ◐ 走公共判定，无跨月承接 | ◐ 仅 `details` 组件证据 | ✔ |
| 05 社保公积金 | ◐ 单位承担两行 + 映射 | ◐ 无费率/基数计算 | ✔ 并入 `employer` | — | — | ◐ 同上 | ◐ 同上 | ✔ |
| 06 周期费用 | ✔ 事项 + 模块政策 | ✔ 按频率发生 | ✔ 1 张 `accrual` | ✔ | ✔ | ✔ | ✔ `periodic-accrual-result.json` | ✔ |
| 07 损益结转 | ✔ 外部确认余额表 + 分类资源 | ✔ 结转与平衡校验 | ✔ 每科目 1 张（slot=科目编码） | — 无快照 | — 无发布（只出结果） | ◐ 走公共判定，无跨月承接 | ✔ `balanceVerification` | ✔ |
| 08 销售成本 | ◆ 外部成本/存货 | ◆ | — | — | — | — | — | — |
| 09 增值税期末结转 | ◆ 外部税务 | ◆ | — | — | — | — | — | — |
| 10 税金及附加 | ◆ 外部税务 | ◆ | — | — | — | — | — | — |
| 11 所得税 | ◆ 外部税务 | ◆ | — | — | — | — | — | — |
| 12 差额调整/更正 | ◐ 授权 + 预期版本/摘要 | ◐ 仅快照更正 | ◐ 新版本候选，非差额调整凭证 | ◐ 更正机制（仅 01/02/03） | ◐ 仅 01/02/03 | ✔ | ◐ 无差额凭证 | ◐ 仅折旧/摊销入口 |
| 13 月末检查 | — | — | — | — | — | — | — | — |
| 14 任务编排 | — | — | — | — | — | — | — | — |

### 3.1 跨行共同能力（不属于单个动作）

| 能力 | 实现位置 | 覆盖动作 |
|---|---|---|
| 严格 JSON 加载（UTF-8、重复键、非有限数、非整数字面量） | `efs_core/jsonstrict.py` | 全部 |
| 上下文与绑定核对 | `efs_core/contexts.py`、`identity.py` | 全部 |
| 金额词法、量化、尾差 | `efs_core/amounts.py` | 全部 |
| 凭证构造、借贷平衡、科目校验 | `efs_core/voucher.py` | 01–07 |
| 结果装配、issues、状态 | `month_end_result.py` | 01–07 |
| 决策判定 `new/duplicate/conflict/replace/rejected` | `month_end_result.py`（`_analyze`） | 01–07 |
| 快照、确认、原子发布 | `month_end_snapshot.py` | 01、02、03、06 |
| 快照授权更正/替代（`--correction-*`） | `month_end_snapshot.py` + 入口参数 | **01、02、03**（周期计提入口无参数，不可更正） |
| 材料装配 | `month_end_assembly.py` | 01、02、03、06 |

### 3.3 三种"改"的机制（与 §3.1 配套）

| 机制 | 覆盖入口 | 说明 |
|---|---|---|
| 历史层撤回 / 候选替代（`withdrawals`、`replacementRef` → `replace`） | 01–07 | 公共月末契约，五个入口都有；只影响本次执行的判定与候选，不改已发布快照 |
| `publish` 快照授权更正/替代（`supersedes`、预期版本/摘要） | **仅 01、02、03** | 需要 `--correction-*` 三参数；周期计提入口没有，已发布版本遇不同内容只能 `EFS_SNAPSHOT_CONFLICT` |
| 已入账（`posted`）后内容变化 | 01–07（仅判定） | 一律 `conflict` + `blocked`；**无差额引擎**，不计算应计差额、不生成调整凭证 |

### 3.2 输出结构对照

| 动作 | 明细 `detailId` 形态 | 候选 `slot` | 证据角色 | 附加文件 |
|---|---|---|---|---|
| 01 | `d1` 等，单行 | `dep-<usage>` | chart/company/period/policy/review/source(+opening\|previous) | `depreciation-result.json` |
| 02/03 | `d1` 等，单行 | `amort-<usage>` | 同上 | `amortization-result.json` |
| 04/05 | `payroll:<component>:<dept>:<nature>` | `wages`、`employer` | chart/company/period/policy/review/source | 无（结果单文件） |
| 06 | `d1` 等，单行 | `accrual` | chart/company/period/policy/review/source(+opening\|previous) | `periodic-accrual-result.json`、`snapshot-draft.json` |
| 07 | `d-<科目编码>` | 科目编码本身 | chart/company/period/policy/review/source | `balanceVerification`（`efs/profit-close-verification/v2`） |

## 4. 缺口建议

按"影响宿主能否完成一个月末闭环"排序。每项给出缺口、当前表现、建议归属与前置条件。
**本阶段不实施**，仅作为后续立项输入。

| 编号 | 缺口 | 当前表现 | 建议归属 | 前置条件 |
|---|---|---|---|---|
| G1 | 工资/社保公积金无跨月快照承接 | 每月独立计算，无累计（YTD）与预付/预提余额承接 | 新模块对象 + 快照复用 | 需先定累计口径与承接键；不得改动 `month_end_snapshot.py` 语义 |
| G2 | 社保公积金独立动作缺失 | 只有"单位承担并入工资计提"；无申报、缴纳、个人代扣结算 | 外部系统 / 后续阶段 | 需要社保申报数据与个人明细，当前明确排除 |
| G3 | 销售成本无引擎 | 只能由外部成本系统给出 | 外部系统 + 未来 Transform 动作 | 需外部已确认成本结转单 |
| G4 | 增值税期末结转、税金及附加、所得税无引擎 | 无模块、无候选 | 外部税务系统（`enterprise-tax` 边界外） | 需税务侧权威数据；禁止在 Skill 内建税务计算引擎 |
| G5 | 差额调整只有边界规则，无调整凭证 | `posted` 后指纹变化直接 `conflict`；无调整分录生成 | 新动作 + 模块自有对象 | 需外部授权、差额依据、调整期间；不得覆盖原账 |
| G6 | 月末账务检查未实现 | 无跨模块检查、无关账前未决事项汇总 | EFS-07 | 需 01–07 的确认结果或不适用依据 |
| G7 | 任务编排未实现 | 无执行顺序、重算、失败隔离 | EFS-08 | 需 EFS-07 完成 |
| G8 | 辅助核算维度、红字凭证、外币折算、减值、税会差异全缺 | 契约层直接拒绝或阻断 | 契约新版本 + 模块扩展 | 需新 `schemaVersion`；不得就地扩公共对象 |
| G9 | 只有本地单发布者锁，无跨设备唯一性 | 摘要与本地文件不能证明跨设备唯一 | 外部确认流程 | 属产品边界，非缺陷 |
| G10 | 动作目录未接入运行时派发 | 目录是文档；调用者需自行选入口 | 可选：EFS-07 接线 | 需新版本 packager 与入口，超出本任务 |

## 5. 与相邻阶段的边界

- 本文件与 14 个动作契约**不改变** `scripts/` 任何入口、`contracts/v1/`、
  `efs_core/`、`tools/build_package.py`。
- EFS-ACT-13/14 在本阶段只有定义；它们的实现属于 EFS-07/EFS-08，需另行授权。
- A02 / A03 不在本阶段范围，本文件不为它们预留接口或字段。
- 能力状态一旦变化，必须同时更新本文件的判定依据与对应动作文件，并重新独立验收。
