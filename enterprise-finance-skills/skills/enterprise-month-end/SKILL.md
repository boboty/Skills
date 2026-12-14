---
name: enterprise-month-end
description: 企业月末处理技能包（EFS-02 折旧 / EFS-03 摊销 / EFS-04 工资计提 / EFS-05 周期费用计提 / EFS-06 损益结转，五个独立入口）。当用户要求对单个稳定对象和自然月做月末试算、复算、跨月承接或凭显式确认发布时调用；材料可来自非标准中文资料，由宿主按输入规范提取、映射、追问并构造既有契约输入。程序只生成候选凭证与月末快照，不记账、不关账、不申报、不联网、不自动结转；材料必须显式传入且为虚构数据。
---

# 企业月末处理 Skill（enterprise-month-end）

本包是 `enterprise-finance-skills` 子工程的**独立安装业务 Skill**，把五个已分别验收的
专业模块装入同一目录，但**保持五个独立入口**：折旧、摊销、工资、周期费用计提与损益
结转各自运行，互不自动串联；没有统一工作流、自动过账、自动关账或自动检查。五个模块
共享同一套 `efs_core`、月末装配/快照机制与契约闭包。

结果的**只读展示与交付**由 `references/delivery/`（EFS-A03）提供：它消费五个入口的
真实输出，生成交付包、展示报告与证据索引并可独立核对，但**不重算金额、不导入、不
登账、不审核、不结账**；离线工具**永不**产生“已确认入账”。

所有企业、科目、金额、来源编号和期间都是**虚构样例**。程序不扫描目录、不读取真实
账簿、不推导身份、不连接数据库或 Web、不产生任何正式记账、关账、申报或支付动作。

## 按需加载

| 需要什么 | 读哪里 |
|---|---|
| 14 个专业动作的输入/处理/输出/阻断契约与能力状态 | `references/actions/README.md` 及同目录动作文件 |
| 输入怎么来：非标准资料、字段字典、追问、构造、校验 | `references/intake/README.md` |
| 字段别名、条件必填、类型/单位/精度、允许推导、禁猜与异常 | `references/intake/field-dictionary.md` |
| 七类事实与独立映射（不进入核心 Schema） | `references/intake/provenance.md` |
| 中文参考模板（可选） | `references/intake/templates/` |
| 非标准资料 → 有效输入、缺失/冲突/局部阻断示例 | `references/intake/examples/` |
| 模块字段与边界 | `references/asset-ledger.md`、`references/amortization/README.md`、`references/payroll-accrual.md`、`references/periodic_accrual.md` |
| 五个入口实际写出什么、Schema 版本与交付包结构（EFS-A03 标准输出） | `references/delivery/standard-output.md` |
| 七种展示状态、明细/候选/异常/证据模板与宿主过账证据边界 | `references/delivery/README.md` 及同目录模板 |
| 原始输出 → 交付包/报告/证据索引，以及独立核对与反例回归 | `references/delivery/conversion-and-check.md` |
| 未来目标系统适配边界（未知字段/辅助核算阻断，不宣称可安全导入） | `references/delivery/adapter-interface.md` |
| 公共契约 | `references/contracts/`（子工程源码为 `contracts/v1/`） |

## 模块与独立入口

调用哪个模块由调用者显式选择；包本身不做派发、编排或跨模块结转。

| 模块 | 入口（包内） | 说明 |
|---|---|---|
| EFS-02 固定资产折旧 | `scripts/enterprise_month_end.py` | 单资产、单月直线法折旧与跨月快照 |
| EFS-03 通用摊销 | `scripts/amortization_cli.py` | 无形资产/长期待摊费用直线法摊销 |
| EFS-04 工资及单位承担计提 | `scripts/payroll_accrual.py` | 外部已确认汇总行 → 候选计提 |
| EFS-05 周期性费用计提 | `scripts/periodic_accrual.py` | 单费用事项、单月的计提 |
| EFS-06 损益结转 | `scripts/profit_close.py` | 已确认调整后余额表 → 结转候选 |

EFS-06 只读取外部显式确认的调整后余额表，从不把自己的候选或前序结果当作正式余额。
缺企业会计政策、折旧/摊销政策或用途科目映射时**阻断**，不猜测、不使用默认政策。

## 智能输入（宿主交互）

宿主只做识别、提取、映射、检测、追问与构造；金额、科目、方向、期间由引擎判定。

```text
理解任务 → 识别企业/账套/期间/动作 → 读资料提取 → 语义映射
→ 检测缺失/歧义/冲突/不支持 → 集中追问 → 构造并校验 → 调用真实引擎 → 按实际结果交付
```

- **入口无固定表头、文件名或 Excel 依赖**：资料可以是中文表格、合同摘要、系统导出
  文本或自然语言备注；模板只是可选参考，不是必填集合或运行时格式。
- **区分事实**：用户事实、授权查询、确认政策、推导、推测、缺失、冲突七类；关键事实
  的定位记录在**独立映射**中，不写入核心 Schema、不进入计算指纹、引擎不读取。
- **不猜**：资产购置/投用、原值、残值、累计、折旧/摊销方法一律不猜；工资总额、实发、
  个人与单位承担不混；科目属性不从编码前缀推断。
- **已提供不再问**：标准输入直接采用；空白**不等于**零。
- **只阻断受影响动作**：缺项或冲突不执行相关动作；独立且完整的动作照常执行。
- 完整流程见 `references/intake/intake-flow.md`，实例见 `references/intake/examples/`。

## 运行环境

- Python **3.9+**，仅标准库；建议以 `python3 -I -B -S` 隔离用户站点包运行。
- 包内自带固定版本的 `scripts/efs_core/`，入口只从自身目录加载，不依赖 Git 根、
  `PYTHONPATH`、软链接、联网下载或另一个 Skill。

## 命令

以下命令均以本包目录为基准；`<skill>` 指包内 `enterprise-month-end/`。

```sh
# EFS-02 折旧：试算 / 复算 / 凭显式确认原子发布
python3 -I -B -S <skill>/scripts/enterprise_month_end.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>] \
    [--execution-id <UUID>] [--started-at <UTC时间>]
python3 -I -B -S <skill>/scripts/enterprise_month_end.py verify \
    --materials <dir> --store <store>
python3 -I -B -S <skill>/scripts/enterprise_month_end.py publish \
    --materials <dir> --store <store> --confirmation <期末确认文件> \
    [--confirmation-evidence <外部过账/调整证据表>] [--result <待发布结果>] [--out <dir>]

# EFS-03 摊销（run / verify / publish，与折旧同形参数）
python3 -I -B -S <skill>/scripts/amortization_cli.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# EFS-04 工资（生成或复验一个候选结果）
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <dir> --output <result.json> \
    [--execution-id <UUID> --started-at <UTC>]
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <dir> --verify <result.json>

# EFS-05 周期计提（run / verify / publish）
python3 -I -B -S <skill>/scripts/periodic_accrual.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# EFS-06 损益结转（目录 / 单文件 bundle / 随包虚构样例）
python3 -I -B -S <skill>/scripts/profit_close.py \
    --evaluate <dir> | --bundle <bundle.json> | --example
```

退出码契约：入口/材料错误返回 `2`，标准错误输出稳定的
`EFS_VERIFY_FAILED code=... path=...` 与 `decision=rejected`，不回显被拒绝的原始值。
业务阻断**不视为**入口错误：`run` 仍返回 `0` 并写出 `status=blocked` 的结果与问题列表，
调用方**必须**读取 `status`/`decision`，不能只看退出码。

## 结果交付（只读，EFS-A03）

五个入口的真实输出可由 `references/delivery/` 转为只读交付展示：交付包
（`efs/delivery-pack/v1`）、展示报告与原始文件证据索引，并由独立核对器复核。该层只
搬移字段与推导展示状态，**不重算金额**、**不导入/登账/审核/结账**；离线工具**永不**
产生“已确认入账”，本地确认只作为提交复核的材料。完整说明见
`references/delivery/README.md`，字段与 Schema 见 `standard-output.md`，命令见
`conversion-and-check.md`。

## 材料目录（全部显式，缺一即阻断）

材料全部显式、虚构；缺一即阻断。公共上下文为 `workspace-binding.json`、`company.json`、
`accounting-policy.json`、`chart-of-accounts.json`、`accounting-period.json`、
`review.json` / `review-evidence.json` / `history.json`；各模块另有自有对象（台账、政策、
工资来源与确认、费用事项、已确认余额表等），字段与清单见上表"模块字段与边界"。

- 状态按 `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json`
  定位，只把完整原子改名后的 `vNNNNNN.json` 当作前序；临时文件与遗留发布锁不作状态。
- 首次建档/期中接入必须显式提供经确认的期初；找不到前序**不能**解释为零。连续月份
  必须紧邻且链上摘要一致；跳月、错链、多版本、未确认、中断残留一律阻断并保留证据。
- 发布只能由**显式外部确认**触发：确认须匹配企业、账套、币种、模块、对象、期间、
  内容摘要与结果摘要，`unresolvedMatters` 为空。`posted` 须携带完整正式过账投影并逐项
  核对；`notRequired` 只适用于无候选且确无应入账金额的结果（须有理由）。
- 更正/替代必须显式授权并声明预期当前版本与摘要；金额变化还须调整确认。**仅折旧与
  摊销入口的 `publish` 提供**该能力，周期计提入口不支持；程序不自动冲销、不反结账。
- 同一月重算从同一确认起点重算，不累加；同指纹重跑判 `duplicate`，不重复生成候选。

## 版本

- Skill 版本：`2.1.0`（向后兼容新增：接入 EFS-A03 结果交付/展示参考与 `references/`
  索引；既有 CLI、冻结契约、`efs_core` 与计算不变）
- 结果交付层：`1.3.0`（`references/delivery/`，只读；不重算、不导入、不抬升入账）
- 模块与模块版本：
  - `fixed-asset-depreciation` `1.0.0`（`scripts/enterprise_month_end.py`）
  - `generic-amortization` `1.0.0`（`scripts/amortization_cli.py`）
  - `payroll-accrual` `1.0.0`（`scripts/payroll_accrual.py`）
  - `periodic-expense-accrual` `1.0.0`（`scripts/periodic_accrual.py`）
  - `profit-close` `1.1.0`（`scripts/profit_close.py`）
- 公共层：`efs_core` `1.0.0`；契约版本：`v1`
- `manifest.json` 保留 deprecated 单模块字段与 `modules` 数组；`SHA256SUMS` 给出逐文件摘要。
- 变更：`2.0.0` → `2.1.0` 只新增交付层参考与文档索引，未修改五个入口、`efs_core`、
  公共契约或快照/防重/证据机制；已发布的 `2.0.0` 制品不重打。
- 旧版 `1.0.0` 折旧包保留可单独运行；本联合包使用独立版本 `2.1.0`。

## 包内目录

```text
enterprise-month-end/
├── SKILL.md                 本说明（入口，按需加载）
├── manifest.json            版本、入口与逐文件摘要
├── SHA256SUMS               逐文件 SHA-256
├── scripts/                 五个专业入口与模块、月末组合与快照机制、efs_core 副本
└── references/              契约闭包（contracts/）、动作契约、输入规范、
                             结果交付与展示、模块说明与模板
```

## 限制

- 材料一致性通过**不等于**业务状态已确认，也不表示已记账；候选凭证 `status` 恒为
  `candidate`，绝不出现 `posted` 或正式凭证号。
- 摘要、ID 与布尔声明不能证明操作者身份或跨设备唯一；外部复核人负责确认账簿事实、
  撤回与授权的真实性。
- 本包不包含真实企业资料；禁止向企业默认政策写入任何内容；不联网、不调用模型 API。
- 本包不做跨模块自动结转、自动过账或自动检查；`references/intake/` 是输入规范与示例，
  不新增可执行能力，也不改变任何入口行为。
