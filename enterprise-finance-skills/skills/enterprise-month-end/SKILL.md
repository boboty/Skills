---
name: enterprise-month-end
description: 企业月末处理技能包（EFS-02 折旧 / EFS-03 摊销 / EFS-04 工资及社保公积金 / EFS-05 周期费用计提 / EFS-06 损益结转，五个独立入口）。五个模块共用同一产品主路径：首次一次批量调用（--input --save-basis）记住可复用业务事实并计算、输出建议凭证，后续 --state 续算，basis add/update（带生效期）维护依据；输出恒为未入账候选（posted=false）。宿主按原始工作簿提取一份批量 JSON，不读源码、不手算哈希/内部 ID、不伪造治理材料；真实资料仅限授权环境，不得进入 Git、公开包或公共夹具。
---

# 企业月末处理 Skill（enterprise-month-end）

本包把五个已分别验收的专业模块装入同一目录，形成**独立安装的业务 Skill**，但始终
**保持五个独立入口**：固定资产折旧、无形资产/长期待摊费用摊销、工资及社保公积金计提、
周期费用计提、损益结转各自运行。程序**不做**跨模块编排、自动过账、自动关账或自动检查；
结果交付层（`references/delivery/`）只消费入口真实输出，不重算、不导入、不登账。

## 1. 五个模块与统一产品主路径

五个模块字段**不完全同构**（各有专业口径），但产品使用理念一致：

> **记住可复用业务事实 → 执行专业规则 → 交付本轮业务结果。**

```text
原始工作簿（整张清单 / 汇总表 / 余额表 / 中文表格 / 自然语言清单）
  → 宿主识别企业、账套、期间、政策与科目，提取事实
  → 构造 1 份批量 JSON（公共信息只写一次；多条业务行放在同一数组；1 行即长度 1 的数组）
  → 首次：1 次调用 <入口> <verb> --period P --input batch.json --save-basis --state <s> --out <o>
        （记住依据 + 计算本期 + 输出明细/汇总/建议凭证，一次完成）
  → 次月及以后：1 次调用（不重传 `--input`；完整参数按 §4 示例，含 `--state`/`--period`/账套/
        `--out`：折旧/摊销/周期；工资：默认 --input 本期工资表，或显式声明沿用上月；损益：必须
        --input 本期余额表）
  → 依据维护：折旧/摊销/周期 basis --action add|update；工资/损益 basis --action update
        （带生效期）
  → 按程序实际结果交付：明细、汇总、建议凭证（posted=false、未入账）、差异与异常
```

| 模块 | 主入口脚本 | 首次（1 次业务调用） | 次月续算 | 依据维护 | 字段文档（按需加载） |
|---|---|---|---|---|---|
| EFS-02 固定资产折旧 | `scripts/enterprise_month_end.py` | `depreciate --input --save-basis` | `depreciate --state` | `basis add/update` | `references/batch-basis-and-depreciation.md` |
| EFS-03 无形资产/长期待摊摊销 | `scripts/amortization_cli.py` | `amortize --input --save-basis` | `amortize --state` | `basis add/update` | `references/batch-amortization.md` |
| EFS-04 工资及社保公积金计提 | `scripts/payroll_accrual.py` | `accrue --input --save-basis` | `accrue --state --input 本期工资表` | `basis update` | `references/batch-payroll-accrual.md` |
| EFS-05 周期费用计提 | `scripts/periodic_accrual.py` | `accrue --input --save-basis` | `accrue --state` | `basis add/update` | `references/batch-periodic-accrual.md` |
| EFS-06 损益结转 | `scripts/profit_close.py` | `close --input --save-basis` | `close --state --input 本期余额表` | `basis update` | `references/batch-profit-close.md` |

- 五个模块的 `<verb>` 依次为 `depreciate` / `amortize` / `accrue` / `accrue` / `close`。
- **工资与损益结转的本期金额依据**：工资默认每月提供本期工资表（默认**不会**把上月金额当本月
  事实）；**仅在用户显式声明沿用上月且无变化时**才可读取上月已登记金额、不传 `--input`
  （`--reuse-previous-standard`，见字段文档）；损益结转每月必须提供本期余额表。
  折旧、摊销、周期计提在依据不变时不重传清单（账套参数见 §4 的按模块规则）。
- 五个模块的批量 JSON、状态目录与输出文件**互相独立**，按 `<state>/<company>/<ledger>/<module>/`
  隔离；同一账套下五个专业动作互不读取对方状态。
- 各模块专属字段、生效期与口径只在其字段文档中定义；本文件只给统一主路径。

## 2. 统一产品原则（五模块一致）

1. **首次一次调用**：首次导入只发一条 `<入口> <verb> --period P --input batch.json --save-basis
   --state <s> --out <o>`，同时记住依据、计算本期、输出建议凭证。**不要先 `basis init` 再算**，
   也不要按业务行拆成多次调用。
2. **一份批量 JSON**：整张清单/汇总表/余额表就是**一份** JSON；公共信息（企业、账套、币种、
   政策、科目）只写一次。1 项业务也是长度 1 的数组。业务行按原表行提取，不要求用户按模板重写。
3. **次月续算**：同一 `--state` + `--company` + `--ledger` 时，续算只需再给 `--period` 与
   `--out`（不重传 `--input`）；
   折旧/摊销/周期计提按已存依据续算；工资**默认每月提供本期工资表**，**仅在用户显式声明沿用
   上月且无变化时**可不传 `--input`（`--reuse-previous-standard`，见字段文档）；损益结转每月
   必须提供本期余额表。
4. **依据变更带生效期**：折旧/摊销/周期的**新增**用 `basis --action add`，五模块的**变更**统一
   用 `basis --action update`（工资、损益只支持 `init|update|show`，**没有 `add`**），必须给出
   `effectivePeriod`；生效期之前的历史结果与依据不被改写，任意目标期间只用已生效的最新版本。
5. **不读源码**：宿主只使用本文件与各模块字段文档记录的字段；**不阅读 `scripts/*.py` 源码**。
6. **不手算、不核摘要**：内部标识（`assetId` 例外，它是业务主键）、`businessId`、`executionId`、
   `voucherId`、`digest`、`contentSha256` 等由程序生成；**不要**用 `shasum` / `sha256sum` /
   `hashlib` 计算或核对任何摘要，也不要另写脚本复算金额。
7. **不伪造治理材料**：普通月度批量不进入审计治理流，**不需要**伪造 `review.json`、
   `history.json`、`opening-confirmation.json` 等；这些只属于底层单对象兼容链路。
8. **输出恒为未入账**：每个模块的结果顶层 `posted=false`，建议凭证 `status="candidate"`；
   **绝不**自动标记已入账、绝不生成正式凭证号，正式过账由外部财务系统完成。
9. **真实资料边界**：真实企业资料只允许在授权环境处理，**禁止**进入 Git、公开包或公共夹具；
   包内示例与测试数据全部为虚构/脱敏。
10. **不猜、不补零**：缺失政策、科目、金额或期间时集中追问；空白**不等于**零；多个模块
    在必需金额缺失时直接拒绝整份输入，而不是静默补零。

## 3. 固定资产折旧（EFS-02）

### 3.1 默认主路径

```text
原始工作簿 → 构造 1 份批量 JSON（资产数组；原表“本月折旧”填入 externalCurrentDepreciation）
  → 1 次 depreciate --input batch.json --save-basis
    （记住依据 + 算当月折旧 + 建议凭证 + 外部复核，一次完成）
  → 按程序实际结果交付：明细、汇总、建议凭证、差异与异常
```

- **首次清单只走这一条路径、恰好 1 次业务调用**：
  `depreciate --period <YYYY-MM> --input batch.json --save-basis --state <state_root> --out <out_dir>`。
- **不要先 `basis init`，不要拆成“basis + depreciate”两步**：外部复核只随当次 `--input`
  输入比较，拆两步会丢掉当次 `externalComparison`。
- **不另复算、不核摘要**：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要。
- **一次一份批量 JSON、一次调用**：不要把多项资产拆成多次单资产调用。
- **次月及以后**：同一 `--state` + `--company` + `--ledger` 执行
  `depreciate --period <下月> --state ... --company ... --ledger ... --out ...`（不重传
  `--input`）；**已存账套的新增/变更**仍用
  `basis --action add|update`。
- **只建档不计算 / 分步排错**才用 `basis --action init`；这是次级用法，不是首次主路径。
- **只用文档字段**：内部标识、`businessId`、`contentSha256`、`startMonth` 等由程序生成；
  宿主**不读 `scripts/*.py` 源码、不手算任何内部字段或哈希**。
- **不伪造治理输入**：普通月度批量折旧不进入审计治理流，不需要伪造 `review.json`、
  `history.json`、`opening-confirmation.json`；这些只属于底层单资产链路。
- **已提供不再问，空白不等于零**；**不猜**：购买期与投用期、原值、残值、累计、折旧方法
  一律不猜，缺失即标注并追问。

### 3.2 最小可运行示例

`depreciate --input` 与 `basis` 使用同一份 `efs/asset-basis/v1` 批量 JSON；首次导入
（`init` / `--save-basis`）必须含 `schemaVersion`、`companyId`、`ledgerId`、`currency`、
`periodId`、`policy`、`assets`。

```json
{
  "schemaVersion": "efs/asset-basis/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-11",
  "policy": {
    "scale": 2,
    "rounding": "HALF_UP",
    "depreciationMethod": "STRAIGHT_LINE",
    "startRule": "MONTH_AFTER_IN_SERVICE",
    "endRule": "DISPOSAL_MONTH"
  },
  "assets": [
    {
      "assetId": "000018",
      "assetName": "办公电脑",
      "originalCost": "12000.00",
      "inServicePeriod": "2026-03",
      "usefulLifeMonths": 36,
      "residualRate": "5",
      "expenseAccountCode": "560207",
      "accumulatedDepreciationCode": "160201",
      "monthsDepreciated": 8,
      "monthsBasis": "CLOSING",
      "monthsPeriod": "2026-11",
      "baselineCumulativeDepreciation": "2216.69",
      "baselineSource": "book_confirmed",
      "externalCurrentDepreciation": "316.66"
    }
  ]
}
```

```sh
# ① 首次导入（唯一主路径，1 次调用）：记住依据 + 算当月折旧 + 建议凭证 + 外部复核
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period 2026-11 --input batch.json --save-basis \
    --state <state_root> --out <out_dir>

# ② 次月及以后（1 次调用，不重传清单）：同一 state + company + ledger
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period 2026-12 --state <state_root> \
    --company demo-01 --ledger ledger-001 --out <out_dir>

# ③ 已存账套新增（add）/ 变更（update）资产：仍走 basis
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action add|update --state <state_root> --input delta.json

# ④ 可选：只建档不计算（次级用法，不是首次主路径）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action init --state <state_root> --input batch.json

# ⑤ 可选：分步排错——建好档后再按已存依据计算（会丢当次外部复核，首次导入不要这样拆）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period 2026-11 --state <state_root> \
    --company demo-01 --ledger ledger-001 --out <out_dir>
```

- `periodId` 是**资料所属月份**；`effectivePeriod` 是**依据生效期**（init 省略 = `periodId`，
  add/update 必填）。
- `depreciate --input` 按首次导入口径解析，必须是含 `policy` 的完整批量文档（不是 add/update
  增量）；`--save-basis` 只用于首次记住。
- 只做一次性无状态试算可不传 `--state`：`depreciate --period ... --input batch.json --out ...`。
- `residualRate` 是**百分数**：5% 写 `5` 或 `"5"`，不是 `0.05`。
- `monthsDepreciated` + `monthsBasis`/`monthsPeriod` 声明已计提期限；`baselineMonthsDepreciated`
  只是程序写入 `basis.json` 的内部持久字段，**不是宿主输入**。
- `externalCurrentDepreciation` 是原表“本月折旧”，**只随当次 `--input` 输入比较**，不写入
  `basis.json`；`depreciate --state` 不读外部列，日常次月不带外部复核。
- **历史期初差**在结果 JSON `depreciation-batch-result.json` 的 `details[]`
  （`priorScheduleDelta` / `theoreticalOpeningCumulative` / `diagnostics`），`summary.md`
  的差异表只列**本期**差；答复时同时披露两者。

**首次清单宿主自检**：

- [ ] 1 份批量 JSON，所有资产在同一 `assets[]`，公共信息只写一次。
- [ ] 首次恰好 1 次 `depreciate --input ... --save-basis --state ...`。
- [ ] 未先 `basis init`、未读 `scripts/*.py`、未手算或核对摘要。
- [ ] 输出含明细、汇总、建议凭证（科目齐全时 `candidate`、`posted=false`）；带外部值时含
  `externalComparison`。
- [ ] 同时披露历史期初差（结果 JSON）与本期外部差。

### 3.3 主路径字段与七项业务口径

完整字段表、示例与“资料期/基准期/生效期”说明见
[`references/batch-basis-and-depreciation.md`](references/batch-basis-and-depreciation.md)。

| 字段 | 作用 |
|---|---|
| `schemaVersion` | 固定 `efs/asset-basis/v1` |
| `companyId` / `ledgerId` / `currency` | 账套身份与币种，按企业与账套严格隔离 |
| `periodId` | 资料所属月份（原表/报表月） |
| `effectivePeriod` | 依据生效期；init 可省（= `periodId`），add/update 必填 |
| `policy` | `scale`、`rounding`、`depreciationMethod=STRAIGHT_LINE`、`startRule`、`endRule`；仅 init 建立 |
| `accounts[]` | 可选科目表（`code`、`name`） |
| `assets[]` | 资产行数组；1 项资产也是数组 |
| `assetId` / `originalCost` / `usefulLifeMonths` | 唯一标识、原值、折旧总月数 |
| `inServicePeriod` 或 `inServiceDate` | 投用期间/日期（起提依据） |
| `residualValue` 或 `residualRate` | 互斥；率为**百分数**，程序推导残值金额 |
| `expenseAccountCode` / `accumulatedDepreciationCode` | 费用/累计折旧科目；可缺省 |
| `disposalPeriod` / `disposalDate` | 处置期间/日期，互斥；按 `endRule` 止提 |
| `monthsDepreciated` | 已计提期限（宿主字段） |
| `monthsBasis` | `CLOSING` / `OPENING`；省略时程序按日程自动判定 |
| `monthsPeriod` | 已计提期限所属月份，默认 = `periodId` |
| `baselinePeriod` / `baselineCumulativeDepreciation` / `baselineSource` | 已确认基准期与历史账面期初 |
| `externalCurrentDepreciation` | 外部本月折旧，仅对账复核，不参与计算 |

七项口径（完整说明见主路径文档 §3～§4）：

1. **期初累计 vs 期末累计折旧**：期初为期间开始前已提累计，期末 = 期初 + 本期；历史账面期初
   原样承接，不修改、不把历史差塞进本期。
2. **已计提期限截止时点**：用 `monthsDepreciated` + `monthsBasis`（+ `monthsPeriod`）声明是
   期初（`OPENING`）还是期末（`CLOSING`，含当月）；省略时程序按日程自动判定，显式给错会报错。
3. **购买期间 vs 投用期间**：起提只看投用期间/日期与 `startRule`；原表无投用期时，向用户确认
   “本表购买期是否就是投用期”，确认后才映射，**不得自行假定**。
4. **本月折旧**：外部已发生金额（`externalCurrentDepreciation`）只用于复核；程序待计算金额是
   `periodDepreciation`，两者分开。
5. **残值率 vs 残值金额**：二者互斥；率按百分数（5% = `5`）；残值参与折旧基数。
6. **资产状态**：在用 / 已提足 / 处置由期间、累计与处置日期推导；已提足本期 `0.00`。
7. **费用科目 vs 累计折旧科目**：借费用、贷累计折旧；科目缺失先算折旧、提示待补，补齐后再出
   一致的建议凭证。

原表“已计提期限”**宿主无需人工减一**：把原表数字填 `monthsDepreciated`（期末口径可写
`monthsBasis=CLOSING`），程序按折旧日程换算并校验，不自洽即拒绝该批输入。

### 3.4 轻量业务记忆（独立持久状态与跨会话定位）

```text
<state_root>/<companyId>/<ledgerId>/fixed-asset-depreciation/
├── basis.json              # 账套政策、科目与资产计算依据（唯一真相源）
└── runs/<periodId>.json    # 月度结果留存，仅供查询，绝不作下月累加底数
```

- **状态根必须显式给出，且在 Skill 安装目录之外**（程序会拒绝安装目录内的 `--state`）；优先
  使用 workspace 内已授权目录或用户指定目录，**不得自行新建未经授权的外部状态位置**。
- **跨会话定位**：同一 workspace 的新会话复用**同一个** `--state` + `--company` + `--ledger`；
  把该持久路径记录在 workspace 授权配置/说明中。
- **独立持久状态**：按企业与账套严格目录隔离；安装包升级时**保留**该状态目录，不要删除或重建。
- **绝不重复累加**：计算期间 `P` 时，每项资产始终从生效版本的 `baselinePeriod` +
  `baselineCumulativeDepreciation` 正向推算到 `P-1` 再算 `P`；重算同月 100% 幂等。
- **更新外部账面基线**：用 `basis --action update` 给出新 `monthsDepreciated` +
  `baselineCumulativeDepreciation` + `baselinePeriod`（须早于 `effectivePeriod`），此后按新基线
  计算，历史结果不改写。
- `basis` 的 `add` 按 `assetId` 判重：事实完全一致幂等，冲突则阻断并列出字段；`update` 登记
  处置或经确认的参数变化；`show` 只读查看摘要。

### 3.5 既有折旧验收场景（S1～S8）保持有效

`tests/test_baseline_depreciation.py` 的 S1～S8 场景（首次导入并计算当月、次月新会话续算、
新增资产与冲突 ID 阻断、起提月与末期尾差、重算不推进累计、金额平衡且未入账、账套严格隔离、
部分失败阻断凭证与缺科目先算后补）仍是本模块的验收基线，全部保持通过；本轮只统一文档与
联合测试，不改变这些场景的计算口径与底层兼容入口。

### 3.6 输出与“未入账”边界

| 输出 | 说明 |
|---|---|
| `depreciation-batch-result.json` | 明细、汇总、建议凭证、外部复核、阻断项；`posted=false` |
| `summary.md` | 财务可直接核对的月度摘要 |
| `details.csv` | 逐资产明细（便于表格核对） |
| `voucher.json` | **仅当**科目齐全且无阻断时输出 1 张 `efs/voucher/v1` 候选凭证；否则不生成 |

- 结果 `status`：`computed` / `partial_blocked` / `blocked`；`voucherStatus`：
  `candidate` / `accounts_incomplete` / `no_depreciation` / `blocked`。
- 建议凭证 `status="candidate"`，摘要为专业中文业务语言，逐资产追溯见 `voucherTrace`，按科目
  对聚合见 `voucherGroups`；**绝不**自动标记已入账。
- 存在阻断项时 `status=partial_blocked`（全阻断 `blocked`），覆盖金额排除阻断项并列出未覆盖
  资产，且 `candidateVouchers=[]`（不生成任何批次建议凭证）。
- 科目缺失时 `status=computed`、`voucherStatus=accounts_incomplete`；本月无折旧则
  `no_depreciation`。
- 外部复核只对当次 `--input` 输入生效；`depreciate --state` 不读外部列。
- `basis --out` 可选输出：`init/add/update` 写 `basis-update-result.json`，`show` 写
  `basis-summary.json`。

## 4. 其余四个模块主路径速览

通用调用形态（`<entry>` 与 `<verb>` 见 §1 表格）。**实参与支持的 basis 动作按模块分组**，
不要把一个模块的形态直接套到另一个模块：

```sh
# 首次（五模块相同）：1 次调用记住依据 + 计算 + 建议凭证
python3 -I -B -S <skill>/scripts/<entry> <verb> \
    --period <YYYY-MM> --input batch.json --save-basis \
    --state <state_root> --out <out_dir>

# 折旧 / 摊销 / 周期计提：次月不重传 --input（完整参数见下方示例）
python3 -I -B -S <skill>/scripts/<entry> <verb> \
    --period <下一月> --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>

# 工资：次月默认带本期工资表（--input 必需）
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <下一月> --input <本期工资表>.json --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>
# 工资：仅在用户显式声明沿用上月且无变化时，可省略 --input 读取已登记金额
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <下一月> --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir> \
    --reuse-previous-standard --reuse-declaration "本月沿用上月标准且无变化"

# 损益结转：次月必须带本期余额表（--input 必需）
python3 -I -B -S <skill>/scripts/profit_close.py close \
    --period <下一月> --input <本期余额表>.json --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>

# 依据维护：折旧 / 摊销 / 周期 basis 支持 init|add|update|show
python3 -I -B -S <skill>/scripts/<entry> basis \
    --action init|add|update|show --state <state_root> \
    [--input delta.json] [--company <id> --ledger <id>]
# 工资 / 损益 basis 只支持 init|update|show（没有 `add`，新依据用 update 维护）
python3 -I -B -S <skill>/scripts/<entry> basis \
    --action init|update|show --state <state_root> \
    [--input change.json] [--company <id> --ledger <id>]
```

> **账套参数规则按模块与情形**（不存在“单账套一律可省略”的通用规则）：
> - 命令带含 `companyId`/`ledgerId` 的 `--input` 时（首次导入、`basis init/add/update`、本期
>   工资表/余额表），`--company/--ledger` 可省略，程序从输入读取身份。
> - **无 `--input` 时**：**折旧、摊销**必须显式 `--company/--ledger`（单账套也不自动定位；
>   `basis show` 同）；**周期费用**本模块仅一个已登记账套时可自动定位、本模块有多个已登记
>   账套时必须显式；**工资**本模块仅一个已登记账套时无表沿用可自动定位、本模块有多个已登记
>   账套时必须显式；**损益** `basis show` 必须显式账套（`close` 带本期余额表时可省略）。
> - 示例仍统一显式带 `--company/--ledger` 以兼容多账套。`init/show` 不要求 `effectivePeriod`；
>   `add/update` 必须带，`init` 的缺省生效期来源以各模块 `batch-*.md` 为准。工资显式沿用读取
>   的是**上月已登记工资金额**，不是自动复用。

### 4.1 EFS-03 无形资产/长期待摊费用摊销

- 首次：`amortize --period 2026-11 --input batch.json --save-basis --state ... --out ...`。
- 次月：`amortize --period 2026-12 --state ... --company ... --ledger ... --out ...`（不重传
  `--input`）。
- 新增/变更：`basis --action add|update --input delta.json`（`effectivePeriod` 必填）。
- 具体字段见 [`references/batch-amortization.md`](references/batch-amortization.md)。

### 4.2 EFS-04 工资及社保公积金计提

- 首次：`accrue --period 2026-12 --input payroll.json --save-basis --state ... --out ...`。
- 次月：有新工资表时 `accrue --period 2027-01 --input payroll-2027-01.json --state ... --out ...`；
  没有新表必须显式声明沿用上月（`--reuse-previous-standard` 等，见字段文档）。本模块仅一个
  已登记账套时无表沿用可自动定位；本模块有多个已登记账套且无法从 `--input` 或上下文确定账套时
  （尤其无表沿用）必须给 `--company/--ledger`；本期输入含 `companyId`/`ledgerId` 时可省略。
- 政策/科目映射/部门归属变更：`basis --action update --input change.json`（带生效期）。
- **工资金额不会自动复用**：默认每月必须有本期工资表；仅在用户显式声明沿用上月且无变化时，
  才可读取上月已登记金额（`--reuse-previous-standard`），不是无声明自动沿用。公积金确实不
  存在时用 `housingFundApplicable: false` 声明，而不是填零。
- 具体字段见 [`references/batch-payroll-accrual.md`](references/batch-payroll-accrual.md)。

### 4.3 EFS-05 周期费用计提

- 首次：`accrue --period 2026-01 --input batch.json --save-basis --state ... --out ...`。
- 次月：`accrue --period 2026-02 --state ... --out ...`（不重传 `--input`）；本模块仅一个已登记
  账套时可自动定位，本模块有多个已登记账套时必须显式 `--company/--ledger`。
- 新增/变更：`basis --action add|update --input delta.json`（`effectivePeriod` 必填）。
- 只计算 `ACCRUAL`；付款、摊销、`AUTO_NEXT_PERIOD` 自动冲销明确拒绝。
- 具体字段见 [`references/batch-periodic-accrual.md`](references/batch-periodic-accrual.md)。

### 4.4 EFS-06 损益结转

- 首次：`close --period 2026-12 --input tb.json --save-basis --state ... --out ...`。
- 次月：`close --period 2027-01 --state ... --company ... --ledger ... --input 本期余额表.json --out ...`
  （分类与本年利润科目复用已保存依据，**本期余额表仍必须提供**；余额表含身份，
  `--company/--ledger` 可省略；`basis show` 无输入时必须显式账套）。
- 分类映射变更：`basis --action update --input change.json`（带生效期，且须在对应生效月份首次
  结转之前执行）。
- 具体字段见 [`references/batch-profit-close.md`](references/batch-profit-close.md)。

## 5. 建议凭证口径（五模块统一）

- 每个模块的批量结果顶层 `posted=false`；建议凭证 `status="candidate"`。
- **独立凭证文件的契约按模块区分**：
  - **折旧、摊销、周期计提**：独立 `voucher.json` 使用冻结 `efs/voucher/v1` 候选凭证，**不含
    `posted` 字段**；未入账由结果顶层 `posted=false` 与凭证 `status="candidate"` 表达。
  - **工资**：`voucher.json` / `vouchers.json` 使用模块批量契约 `efs/payroll-batch-voucher/v1`
    （显式带 `posted=false`）；需要公共 v1 对象时读取同目录的 `voucher-v1.json` /
    `vouchers-v1.json`（冻结 `efs/voucher/v1`，无 `posted`）。
  - **损益结转**：单张 `voucher.json` 或多张 `vouchers.json` **均**使用模块批量契约
    `efs/profit-close-batch-voucher/v1`（显式带 `posted=false`），**不是**冻结
    `efs/voucher/v1`；**不要**交给只接受冻结 v1 的解析器（会因 `/voucher/posted` 报
    `EFS_STRUCT_UNKNOWN_FIELD`）。损益结转不提供冻结 v1 导出。
- 存在阻断时 `candidateVouchers=[]` 且不生成残缺批次凭证。
- **科目/分类缺失的处理按模块区分**：折旧、摊销、周期计提在科目缺失时先完成计算、给出
  `accounts_incomplete` 并提示待补，补齐后重算出一致凭证；**损益结转**遇到非零余额但无法
  可靠分类的科目时**阻断**（`status=blocked`、`voucherStatus=classification_incomplete`、
  `candidateVouchers=[]`），不会先出残缺凭证；本期无业务时给出 `no_*` 状态且不生成零额凭证。
- 建议凭证**绝不**自动认定为已入账；程序不登账、不关账、不申报。

## 6. 底层兼容入口（审计级单对象链路）

普通月度批量路径**不需要**以下入口；它们仅为审计级单对象承接、复算与凭显式确认发布而保留，
使用显式材料（`workspace-binding.json`、`company.json`、`accounting-policy.json`、
`chart-of-accounts.json`、`accounting-period.json`、`review.json` / `review-evidence.json` /
`history.json` 以及各模块自有对象），缺一即阻断。

| 模块 | 入口（包内） | 说明 |
|---|---|---|
| EFS-02 固定资产折旧 | `scripts/enterprise_month_end.py` | 默认 `basis` / `depreciate`；底层 `run`/`verify`/`publish` |
| EFS-03 通用摊销 | `scripts/amortization_cli.py` | 批量 `basis`/`amortize`；底层 `run`/`verify`/`publish` |
| EFS-04 工资及单位承担计提 | `scripts/payroll_accrual.py` | 批量 `basis`/`accrue`；底层 `--input/--output/--verify` |
| EFS-05 周期性费用计提 | `scripts/periodic_accrual.py` | 批量 `basis`/`accrue`；底层 `run`/`verify`/`publish` |
| EFS-06 损益结转 | `scripts/profit_close.py` | 批量 `basis`/`close`；底层 `--evaluate`/`--bundle`/`--example` |

```sh
# EFS-02 折旧：试算 / 复算 / 凭显式确认原子发布
python3 -I -B -S <skill>/scripts/enterprise_month_end.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]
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
    --input <dir> --output <result.json> [--execution-id <UUID> --started-at <UTC>]
python3 -I -B -S <skill>/scripts/payroll_accrual.py --input <dir> --verify <result.json>

# EFS-05 周期计提（run / verify / publish）
python3 -I -B -S <skill>/scripts/periodic_accrual.py run \
    --materials <dir> --store <store> --out <out> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# EFS-06 损益结转（目录 / 单文件 bundle / 随包虚构样例）
python3 -I -B -S <skill>/scripts/profit_close.py \
    --evaluate <dir> | --bundle <bundle.json> | --example
```

- 状态按 `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json` 定位；
  只有完整原子改名的版本才当前序，临时文件与残留发布锁不算状态。
- 首次建档/期中接入必须显式提供经确认的期初；找不到前序**不能**解释为零。
- 发布只能由**显式外部确认**触发；更正/替代须显式授权并声明预期版本与摘要。
- 退出码契约：入口/材料错误返回 `2`，标准错误输出 `EFS_VERIFY_FAILED code=...` 与
  `decision=rejected`；业务阻断**不视为**入口错误（`run` 返回 `0`，结果 `status=blocked`）。

## 7. 按需加载

| 需要什么 | 读哪里 |
|---|---|
| **五模块主路径总览（先读）** | 本文件 §1～§5 |
| 固定资产折旧：批量 JSON、字段、七项口径、账套记忆 | `references/batch-basis-and-depreciation.md` |
| 无形资产/长期待摊摊销：批量 JSON、字段、生效期 | `references/batch-amortization.md` |
| 工资及社保公积金：批量 JSON、沿用上月、公积金不适用 | `references/batch-payroll-accrual.md` |
| 周期费用计提：批量 JSON、频率、到期与版本 | `references/batch-periodic-accrual.md` |
| 损益结转：余额表、分类记忆、结转方向 | `references/batch-profit-close.md` |
| 底层/交付层兼容参考（旧 `run` 等产物；**批量输出以各模块 `batch-*.md` 为准**） | `references/delivery/standard-output.md` |
| 结果交付/展示与独立核对（只读，内部机制） | `references/delivery/README.md` 及同目录模板 |
| 非标准资料 → 有效输入、字段字典、追问与构造 | `references/intake/README.md`、`field-dictionary.md` |
| 模块字段与边界（底层链路） | `references/asset-ledger.md`、`amortization/README.md`、`payroll-accrual.md`、`periodic_accrual.md` |
| 14 个专业动作的能力状态（含未实现动作） | `references/actions/README.md` |
| 底层快照、确认与版本替代规则 | `references/month-end-snapshot.md` |
| 公共契约 | `references/contracts/` |

> `references/actions/` 中标注“仅定义未实现”的动作没有可执行入口；`references/intake/`、
> `references/delivery/` 是规范/只读交付参考，不新增可执行能力。
> `references/delivery/standard-output.md` 描述的是 `run` 等底层/交付层兼容链路的产物，
> **不是**新的批量输出表；五模块批量输出、字段与凭证契约以各模块 `batch-*.md` 为准。

## 8. 运行环境与安装目录

- Python **3.9+**，仅标准库；建议以 `python3 -I -B -S` 隔离用户站点包运行。
- 包内自带固定版本 `scripts/efs_core/`，入口只从自身目录加载，不依赖 Git 根、
  `PYTHONPATH`、软链接、联网下载或另一个 Skill。
- **源码目录与安装包不同**：仓库中的 `skills/enterprise-month-end/` 是源码；可安装包由
  `tools/build_package.py` 构建为自包含目录（含 `manifest.json` + `SHA256SUMS`），
  装入宿主时用安装包目录，不要直接指向源码树。
- 开发测试包：`python3 tools/build_package.py build --dev [--output <dir>]`，默认输出到
  git-ignored 的 `build/dev/`，可安全重复覆写；正式 `dist/<version>/` 仍保持不可变，
  不同内容绝不覆盖。目标测试包用 `--version 2.2.0-rc1` 显式构建。`selfcheck --dev`
  同样隔离。

## 9. 版本

- Skill 版本：`2.2.0-rc1`（正式 `2.1.0` 包保持发布不变，不重打）。
- 模块（含批量主路径）版本：
  - `fixed-asset-depreciation` `1.1.0`（含批量 `basis`/`depreciate`）
  - `generic-amortization` `1.1.0`（含批量 `basis`/`amortize`）
  - `payroll-accrual` `1.2.0`（含批量 `basis`/`accrue` 与冻结 v1 导出）
  - `periodic-expense-accrual` `1.1.0`（含批量 `basis`/`accrue`）
  - `profit-close` `1.2.0`（含批量 `basis`/`close`）
- 底层引擎常量与旧回放/样例保持原值（如 `fixed-asset-depreciation` 旧分支 `1.0.0`），
  不因批量模块存在而失效。
- 公共层：`efs_core` `1.0.0`；契约版本：`v1`（冻结）。
- 结果交付层：`1.3.0`（`references/delivery/`，只读；不重算、不导入、不抬升入账）。
- `manifest.json` 保留旧单模块字段与 `modules` 数组，并记录各模块实际批量版本与命令；
  `SHA256SUMS` 给出逐文件摘要。

## 10. 限制

- 材料一致性通过**不等于**业务状态已确认，也不表示已记账；结果顶层 `posted=false`，建议凭证
  `status` 恒为 `candidate`。工资/损益批量候选凭证显式带 `posted=false`；冻结 `efs/voucher/v1`
  凭证（折旧/摊销/周期，以及工资的 `voucher-v1.json`/`vouchers-v1.json` 导出）**不含** `posted`
  字段；损益批量凭证不提供冻结 v1 导出。绝不出现 `posted=true` 或正式凭证号。
- 摘要、ID 与布尔声明不能证明操作者身份或跨设备唯一；外部复核人负责确认账簿事实、
  撤回与授权的真实性。
- 本包不包含真实企业资料；禁止向企业默认政策写入任何内容；不联网、不调用模型 API。
- 本包不做跨模块自动结转、自动过账或自动检查；`references/` 中的规范与示例不新增
  可执行能力，也不改变任何入口行为。
- 五模块字段不完全同构，本文件不强制统一字段；字段细节以各自批量文档为准。
