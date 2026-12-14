# 月末专业动作目录（EFS-A01）

本目录是企业月末处理的**动作级契约目录**：把"月末可以做哪些专业动作"拆成可独立
识别、独立执行、独立核验的动作单元，并为每个动作给出输入、处理、输出与阻断契约。

本目录是**文档资源**，不引入新的可执行能力，也不改变包内五个入口的行为。所有
能力状态都以当前安装包 `enterprise-month-end`（Skill 版本 `2.1.0`）的**实际源码、
入口、内部契约与输出结构**为准；本目录不把计划能力写成既有能力。

> 版本说明：本目录在 `2.0.0` 发布之后新增，与 `references/intake/`、
> `references/delivery/` 一同随 `2.1.0` 安装包发布；已发布的 `2.0.0` 制品
> 不重打，故不含本目录。如需与已发布 `2.0.0` 制品逐字节比对，应在基线
> `04e0f03` 的干净工作树中构建。本目录自身不改变 `scripts/` 任何入口。

## 1. 动作索引

| ID | 动作 | 契约文件 | 模块 / 入口 | 能力状态 |
|---|---|---|---|---|
| EFS-ACT-01 | 固定资产折旧 | `01-fixed-asset-depreciation.md` | `fixed-asset-depreciation` / `scripts/enterprise_month_end.py` | 已实现 |
| EFS-ACT-02 | 无形资产摊销 | `02-intangible-amortization.md` | `generic-amortization` / `scripts/amortization_cli.py` | 部分实现 |
| EFS-ACT-03 | 长期待摊费用摊销 | `03-long-term-deferred-expense-amortization.md` | `generic-amortization` / `scripts/amortization_cli.py` | 部分实现 |
| EFS-ACT-04 | 工资计提 | `04-payroll-accrual.md` | `payroll-accrual` / `scripts/payroll_accrual.py` | 部分实现 |
| EFS-ACT-05 | 社保公积金计提 | `05-social-insurance-housing-fund.md` | `payroll-accrual` / `scripts/payroll_accrual.py` | 部分实现 |
| EFS-ACT-06 | 周期性费用计提 | `06-periodic-expense-accrual.md` | `periodic-expense-accrual` / `scripts/periodic_accrual.py` | 已实现 |
| EFS-ACT-07 | 损益结转 | `07-profit-close.md` | `profit-close` / `scripts/profit_close.py` | 已实现 |
| EFS-ACT-08 | 销售成本 | `08-cost-of-sales.md` | 无（外部成本/存货系统） | 仅定义未实现 |
| EFS-ACT-09 | 增值税期末结转 | `09-vat-period-end-transfer.md` | 无（外部税务系统 / `enterprise-tax`） | 仅定义未实现 |
| EFS-ACT-10 | 税金及附加 | `10-taxes-and-surcharges.md` | 无（外部税务系统） | 仅定义未实现 |
| EFS-ACT-11 | 所得税 | `11-income-tax.md` | 无（外部税务系统） | 仅定义未实现 |
| EFS-ACT-12 | 差额调整 / 凭证更正 | `12-difference-adjustment-voucher-correction.md` | 共享机制（快照更正/替代）+ 契约边界 | 部分实现 |
| EFS-ACT-13 | 月末账务检查 | `13-month-end-accounting-check.md` | 无（EFS-07 阶段） | 仅定义未实现 |
| EFS-ACT-14 | 月末处理任务编排 | `14-month-end-orchestration.md` | 无（EFS-08 阶段） | 仅定义未实现 |

外部职责（不属于 14 个动作，只说明边界）：生产领料、制造费用分配、生产成本、
往来核销、正式结账，见 `external-boundaries.md`。

## 2. 能力状态定义

| 状态 | 含义 | 判定依据 |
|---|---|---|
| 已实现 | 当前包内有可执行入口，声明范围内的输入可产出候选结果与证据 | 入口存在、样例可复算、测试覆盖 |
| 部分实现 | 有可执行入口，但只覆盖声明范围内的一个子集；子集外明确阻断 | 入口存在，另有明确的不支持分支 |
| 仅定义未实现 | 只有契约与边界，包内**没有**可执行能力 | 无入口、无模块版本、无候选 |
| 应调外部系统 | 事实本身由外部权威系统产生，Skill 只能消费或校验其结果 | 无计算引擎，输入为外部确认材料 |

"仅定义未实现" 不等于"半成品"：它表示当前**没有**任何可执行路径，调用时不应
期待候选凭证或证据。任何计划能力都必须先进入实现与独立验收，才可改为其他状态。

## 3. 分层与本目录的位置

```text
宿主层（人 / LLM / Agent）      自然语言、模板、追问、确认
        ↓ 只读材料、显式参数
适配层（工程外）                外部字段/日期/单位/来源编号/科目映射
        ↓ UTF-8 JSON，严格契约
契约层（references/contracts/ + 模块自有对象）
        ↓
计算层（五个专业引擎 + 共享月末装配/快照）
        ↓
输出层（MonthEndResult / Voucher / ExecutionRecord / 模块专业证据）
```

- 本目录属于**契约层的说明面**：它解释契约，不新增 Schema。
- 柔性只存在于宿主层与适配层；进入契约层后一切刚性（见
  子工程 `docs/EFS-A01-architecture-rulings.md`（不随包安装）的 ADR-A01-01）。
- 计算层不调用模型、不联网、不读取未显式传入的文件。

## 4. 每个动作的通用契约

### 4.1 结果载体

所有动作若产生候选，统一落在 `efs/month-end-result/v1`：

| 字段 | 作用 |
|---|---|
| `details` | 计算明细行：`detailId`、`rawAmount`、`amount`、`roundingDelta`、可选 `slot` |
| `candidateVouchers` | 候选凭证数组，`status` 恒为 `candidate` |
| `issues` | `code` / `severity`（`warning` / `blocking`）/ `path` / `message` |
| `executionRecord` | 单次执行记录，结果状态唯一来源 |

候选凭证 `slot` 是稳定用途标识，`voucherId = executionId + "/" + slot`。不得按
数组位置分配 slot。

### 4.2 证据角色

`executionRecord.evidence` 按 `role` 升序、每角色唯一，必有
`chart`、`company`、`period`、`policy`、`review`、`source`；需要前序时增加
`opening` 或 `previous`（互斥）。

- `inputSha256` 覆盖除 `company` 与 `review` 外的证据；
- `outputSha256` 覆盖 `[details, candidateVouchers, issues]`；
- 显示名（如资产名、对象名、部门名）不进入计算指纹。

### 4.3 状态与决策

`status`：`success` / `warning` / `blocked`（计算执行结果）。
`decision`：`new` / `duplicate` / `conflict` / `replace` / `rejected`（重跑判定）。

- `blocked` 必须没有候选凭证；`conflict`/`rejected` 不生成候选、不得全额重发；
- `duplicate` 不产生新明细或候选，只保留一条指向
  `/executionRecord/previousExecutionId` 的复核警告（原为 warning 时）。

### 4.4 金额与尾差

金额只从十进制字符串构造 `Decimal`，最终小数位严格等于会计政策 `scale`；舍入
仅 `HALF_UP` / `HALF_EVEN`。`roundingDelta = amount − rawAmount` 只报告，不默认
塞给末行、不生成补平科目；缺少外部归属规则且需按总额分配时阻断。

### 4.5 跨月承接与发布（按动作而不同）

- 有快照的动作（01、02、03、06）：状态按
  `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json`
  定位；只有原子改名后的完整文件是前序；发布必须由**显式外部确认**触发。
- 无快照的动作（04、05、07）：每月独立执行，不做跨月累计承接；重跑防重仍走
  同一套 `businessId` + `inputSha256` 判定。

**更正范围（易误报，单独说明）**：已发布快照的授权更正/替代只有折旧
（`enterprise_month_end.py`）与摊销（`amortization_cli.py`）的 `publish` 提供
`--correction-authorization` / `--correct-current-version` /
`--correct-current-sha256`；周期计提（`periodic_accrual.py`）的 `publish` 没有
这些参数，`store.publish` 也不传 `correction`，已发布版本遇不同内容只会得到
`EFS_SNAPSHOT_CONFLICT`。历史层的撤回/候选替代（判定为 `replace`）则是五个入口
共有的，与快照更正不是同一件事；已入账后的内容变化一律阻断，且没有差额引擎。

### 4.6 输入模板只是参考

`references/input-templates/`、各 `example/` 与本文档中的 JSON 片段是**格式示例**，
不构成契约：字段以运行时的严格解析与 `references/contracts/`、模块自有对象说明为准。
任何示例都不含真实企业资料。

## 5. 使用顺序建议

1. 先确认动作的**能力状态**：`仅定义未实现` 的动作没有入口，不要尝试调用。
2. 按动作契约收集必要材料；缺项集中提问（ADR-A01-06），不要逐项猜测补零。
3. 用 `verify` 复算已记录结果；只有外部显式确认才能 `publish` 快照。
4. 候选凭证不是记账凭证：`status=candidate` 恒不变，正式过账由外部完成。
