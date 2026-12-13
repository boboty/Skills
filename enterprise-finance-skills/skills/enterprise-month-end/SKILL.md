---
name: enterprise-month-end
description: 企业月末处理技能包（EFS-02 折旧 / EFS-03 摊销 / EFS-04 工资计提 / EFS-05 周期费用计提 / EFS-06 损益结转，五个独立入口）。当用户要求对单个稳定对象和自然月做月末试算、复算、跨月承接或凭显式确认发布时调用；材料必须显式传入且为虚构数据，程序只生成候选凭证与月末快照，不记账、不关账、不申报、不联网、不自动结转。
---

# 企业月末处理 Skill（enterprise-month-end）

本包是 `enterprise-finance-skills` 子工程的**独立安装业务 Skill**，把五个已分别验收的
专业模块装入同一个 `enterprise-month-end/` 目录，但**保持五个独立入口**：折旧、摊销、
工资、周期费用计提与损益结转各自运行，互不自动串联；不存在统一工作流、自动过账、
自动关账或自动检查。五个模块共享同一套 `efs_core`、月末装配/快照机制与契约闭包。

所有企业、科目、金额、来源编号和期间都是**虚构样例**。程序不扫描目录、不读取真实
账簿、不推导身份、不连接数据库或 Web、不产生任何正式记账、关账、申报或支付动作。

## 模块与独立入口

同一安装包内每个模块保留自己的命令入口；调用哪个模块由调用者显式选择，包本身不做
派发、编排或跨模块结转。

| 模块 | 入口（包内） | 说明 |
|---|---|---|
| EFS-02 固定资产折旧 | `scripts/enterprise_month_end.py` | 单资产、单月直线法折旧与跨月快照 |
| EFS-03 通用摊销 | `scripts/amortization_cli.py` | 无形资产/长期待摊费用直线法摊销 |
| EFS-04 工资及单位承担计提 | `scripts/payroll_accrual.py` | 外部已确认汇总行 → 候选计提 |
| EFS-05 周期性费用计提 | `scripts/periodic_accrual.py` | 单费用事项、单月的计提 |
| EFS-06 损益结转 | `scripts/profit_close.py` | 已确认调整后余额表 → 结转候选 |

各模块只依赖公共层与共享月末机制；互相之间不导入对方的专业计算，也不自动把某个
模块的候选结果写入另一个模块的输入或确认。EFS-06 只读取外部显式确认的调整后余额表，
从不把自己的候选或前序结果当作正式余额。

## EFS-02 折旧能力边界

- ✅ 单资产、单月份、单账套、单本位币的直线法折旧；年限平均法；显式起止月规则
  （`MONTH_AFTER_IN_SERVICE` / `IN_SERVICE_MONTH`，`DISPOSAL_MONTH` /
  `MONTH_BEFORE_DISPOSAL`）；尾期补齐且不越过残值；提足停止；处置；期中接入。
- ✅ 跨月快照的版本化读取、前序摘要链、显式确认后的原子发布、版本替代、并发与
  中断防护；同一月重算不累加、历史不重复发候选。
- ❌ 双倍余额递减、年数总和、减值、税会差异、辅助核算维度、红字凭证、外币折算、
  正式记账/过账/关账/申报、通用规则引擎或任务调度。缺企业会计政策、折旧政策或
  用途科目映射时**阻断**，不猜测、不使用默认政策。

## 运行环境

- Python **3.9+**，仅标准库；建议以 `python3 -I -B -S` 隔离用户站点包运行。
- 包内自带固定版本的 `scripts/efs_core/`，入口只从自身目录加载，不依赖 Git 根、
  `PYTHONPATH`、软链接、联网下载或另一个 Skill。

## 命令

以下命令均以本包目录为基准。`<skill>` 指包内 `enterprise-month-end/` 目录。

```sh
# 1. 试算并写出候选结果（不发布）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py run \
    --materials <材料目录> --store <受控状态目录> --out <输出目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>] \
    [--execution-id <UUID>] [--started-at <UTC时间>]

# 2. 复算并核对已记录结果（只读材料与状态）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py verify \
    --materials <材料目录> --store <受控状态目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# 3. 凭显式外部确认原子发布本月快照
python3 -I -B -S <skill>/scripts/enterprise_month_end.py publish \
    --materials <材料目录> --store <受控状态目录> \
    --confirmation <期末确认文件> \
    [--confirmation-evidence <外部过账/调整证据表>] \
    [--result <待发布结果，默认 materials/month-end-result.json>] \
    [--out <输出目录>]

# 4. 显式授权的版本更正/替代（保留旧版本）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py publish \
    --materials <材料目录> --store <受控状态目录> \
    --confirmation <新确认文件> --confirmation-evidence <新证据表> \
    --result <新结果> \
    --correction-authorization <更正授权文件> \
    --correct-current-version <预期当前版本> \
    --correct-current-sha256 <预期当前摘要>
```

退出码契约：入口/材料错误返回 `2`，并在标准错误输出稳定的
`EFS_VERIFY_FAILED code=... path=...` 与 `decision=rejected`，不回显被拒绝的原始值。
业务阻断（如 `blocked` 结果）不视为入口错误：`run` 仍返回 `0` 并写出
`status=blocked` 的结果与问题列表，调用方**必须**读取 `status`/`decision` 而不能只看
退出码。

## 材料目录（全部显式，缺一即阻断）

| 文件 | 说明 |
|---|---|
| `workspace-binding.json` | 外部工作区绑定 `(companyId, ledgerId, currency)` |
| `company.json` / `accounting-policy.json` / `chart-of-accounts.json` / `accounting-period.json` | EFS-01 公共上下文 |
| `asset-ledger.json` | 版本化资产台账（原值、残值、年限、启用日、用途、政策引用） |
| `depreciation-policy.json` | 版本化折旧政策（方法、起止月规则、用途→科目映射） |
| `review.json` / `review-evidence.json` / `history.json` | 月末复核依据、引用表与显式历史 |
| `month-end-result.json` / `execution-record.json` / `voucher.json` / `depreciation-result.json` | `verify` 时与已记录结果逐项核对 |

`run` 首次建档或期中接入必须显式给出 `--opening` 与 `--opening-confirmation`；找不到
前序不能被解释为零。`run` 只写 `--out`，`verify` 不写任何材料，`publish` 只写
`--store`（以及可选的 `--out`）。

## 跨月与确认

- 状态按 `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json`
  定位，只把完整原子改名后的 `vNNNNNN.json` 当作前序；临时文件与遗留发布锁不作为状态。
- 连续月份必须紧邻且链上摘要一致；跳月、错链、旧版失效、歧义多版本、未确认、
  中断残留一律阻断并保留证据。
- 发布只能由**显式外部确认**触发：确认须匹配企业、账套、币种、模块、对象、期间、
  内容摘要与结果摘要，`unresolvedMatters` 为空；确认不改变原执行、候选或复核。
- `posted`：确认须携带完整正式过账投影（确认内 `posting`，或经
  `--confirmation-evidence` 提供同摘要投影），并按原执行 ID、账套、期间、币种与
  `slot`/科目/方向/金额逐项核对；无候选或投影不符一律拒绝。
- `notRequired`：只适用于**没有候选凭证**且确无应入账金额的结果，并须有非空理由；
  有候选的月份不能以 `notRequired` 推进，也不能靠把复核改成 `posted` 重跑 `new` 来
  获得确认。
- 更正/替代必须经 `--correction-authorization` 显式授权，并给出预期当前版本与摘要；
  旧版本文件与身份保留，新版本以 `supersedes` 指向旧版，旧前序的后继随即失效。
  已入账金额发生变化时，还须提供明确的调整确认（`adjustment` 证据）；程序不自动
  冲销、不反关账。期间关闭时阻断发布与更正。
- 同一月重算从同一确认起点重算，不在上次试算余额上累加；同指纹重跑判 `duplicate`，
  不重复生成候选；旧版本被替代后不再作为前序。

## EFS-03～06 独立入口与材料

以下命令同样以本包目录为基准；材料全部显式、虚构，缺政策即阻断，不猜测。

```sh
# EFS-03 通用摊销（run / verify / publish，与 EFS-02 同形参数）
python3 -I -B -S <skill>/scripts/amortization_cli.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# EFS-04 工资计提（生成或复验一个候选结果）
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <dir> --output <result.json> \
    [--execution-id <UUID> --started-at <UTC>]
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <dir> --verify <result.json>

# EFS-05 周期性费用计提（run / verify / publish）
python3 -I -B -S <skill>/scripts/periodic_accrual.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# EFS-06 损益结转（目录 / 单文件 bundle / 随包虚构样例）
python3 -I -B -S <skill>/scripts/profit_close.py \
    --evaluate <dir> | --bundle <bundle.json> | --example
```

各模块的字段、材料清单与边界见 `references/` 下对应说明
（`asset-ledger.md`、`amortization/README.md`、`payroll-accrual.md`、
`periodic_accrual.md`）以及 `references/` 中的虚构样例。

## 版本

- Skill 版本：`2.0.0`
- 模块与模块版本：
  - `fixed-asset-depreciation` `1.0.0`（`scripts/enterprise_month_end.py`）
  - `generic-amortization` `1.0.0`（`scripts/amortization_cli.py`）
  - `payroll-accrual` `1.0.0`（`scripts/payroll_accrual.py`）
  - `periodic-expense-accrual` `1.0.0`（`scripts/periodic_accrual.py`）
  - `profit-close` `1.1.0`（`scripts/profit_close.py`）
- 公共层：`efs_core` `1.0.0`
- 契约版本：`v1`
- `manifest.json` 同时保留 deprecated 单模块字段（折旧）与 `modules` 数组，
  逐项记录五模块版本与入口；`SHA256SUMS` 给出逐文件 SHA-256。
- 旧版 `1.0.0` 折旧包保留可单独运行；本联合包使用独立版本 `2.0.0`，构建不会用
  不同内容覆盖同版本旧包。

## 包内目录

```text
enterprise-month-end/
├── SKILL.md                 本说明
├── manifest.json            版本、入口与逐文件摘要
├── SHA256SUMS               逐文件 SHA-256
├── scripts/                 五个专业入口与模块、月末组合与快照机制、efs_core 副本
└── references/              契约闭包（contracts/）与模块说明、输入模板
```

## 限制

- 材料一致性通过**不等于**业务状态已确认，也不表示已记账。
- 摘要、ID 与布尔声明不能证明操作者身份或跨设备唯一；外部复核人负责确认账簿事实、
  撤回与授权的真实性。
- 本包不包含真实企业资料；禁止向企业默认政策写入任何内容。
- 本包不做跨模块自动结转、自动过账或自动检查；EFS-06 的余额表必须由外部显式确认，
  未经确认的调整不得进入结转。
