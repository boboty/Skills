---
name: enterprise-month-end
description: 企业月末处理技能包（EFS-02 折旧 / EFS-03 摊销 / EFS-04 工资计提 / EFS-05 周期费用计提 / EFS-06 损益结转，五个独立入口）。固定资产默认走“首次导入一次 depreciate --input --save-basis（记住依据+算折旧+建议凭证+外部复核）、次月一次 depreciate --state、新增/变更用 basis”的批量路径；宿主按原始工作簿提取一份批量 JSON，不拆单、不先 basis init、不读源码、不手算或核对内部字段/摘要。程序只生成候选凭证与月末快照，绝不自动标记已入账；真实资料仅限授权环境使用，且不得进入 Git、公开包或公共夹具。
---

# 企业月末处理 Skill（enterprise-month-end）

本包是把五个已分别验收的专业模块装入同一目录的**独立安装业务 Skill**，但始终
**保持五个独立入口**：折旧、摊销、工资、周期费用计提与损益结转各自运行，没有统一
工作流、自动过账、自动关账或自动检查。结果只读交付由 `references/delivery/`（EFS-A03）
提供：它消费入口真实输出，**不重算金额、不导入、不登账、不结账**。

- **默认产品路径（固定资产）**：首次导入 → 1 次 `depreciate --input --save-basis`
  （记住依据 + 算折旧 + 建议凭证 + 外部复核）；次月 → 1 次 `depreciate --state`；
  新增/变更 → `basis --action add|update`。详见
  [`references/batch-basis-and-depreciation.md`](references/batch-basis-and-depreciation.md)。
- **旧版单资产 `run / verify / publish`** 属底层兼容能力，签名与退出码保持不变，
  普通月度批量折旧**不需要**它。
- 数据边界：程序不扫描目录、不联网、不连接数据库或财务系统；授权环境可处理真实
  资料，但真实资料**禁止进入 Git、公开包与公共夹具**。输出恒为**未入账**建议凭证，
  正式过账由外部财务系统完成。

## 1. 宿主怎么做（默认工作流）

```text
原始工作簿（Excel/系统导出/中文表格/自然语言清单）
  → 宿主识别企业/账套/期间/政策，提取事实
  → 构造 1 份批量 JSON（1 项资产即长度 1 的数组；原表“本月折旧”填入
    externalCurrentDepreciation，供当次外部复核）
  → 1 次调用 depreciate --input batch.json --save-basis
    （记住依据 + 算当月折旧 + 建议凭证 + 外部复核，一次完成）
  → 按程序实际结果交付：明细、汇总、建议凭证、差异与异常
```

- **首次清单只走这一条路径、恰好 1 次业务调用**：
  `depreciate --period <YYYY-MM> --input batch.json --save-basis --state <state_root> --out <out_dir>`。
  它同时保存该账套依据、计算当月折旧、输出建议凭证；输入带
  `externalCurrentDepreciation` 时一并输出外部复核。
- **不要先 `basis init`，不要拆成“basis + depreciate”两步**：外部复核只随当次
  `--input` 输入比较，拆两步会丢掉当次 `externalComparison`。
- **不另复算、不核摘要**：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要。
- **一次一份批量 JSON、一次调用**：不要把 5 项资产拆成 5 次单资产调用，也不要要求
  用户按模板重写原表。
- **次月及以后**：同一 `--state` + `--company` + `--ledger` 只需
  `depreciate --period <下月> --state ...`，不重传清单；**已存账套的新增/变更**仍用
  `basis --action add|update`。
- **只建档不计算 / 分步排错**才用 `basis --action init`；这是次级用法，不是首次主路径。
- **只用文档字段**：内部标识、`businessId`、`contentSha256`、`startMonth` 等由程序
  生成；宿主**不读 `scripts/*.py` 源码、不手算任何内部字段或哈希**。
- **不伪造治理输入**：普通月度批量折旧不进入审计治理流，不需要伪造 `review.json`、
  `history.json`、`opening-confirmation.json`；这些只属于底层单资产链路。
- **已提供不再问，空白不等于零**：只有确实缺失的公共政策或关键金额才集中追问。
- **不猜**：购买期与投用期、原值、残值、累计、折旧方法一律不猜；缺失即标注并追问。

## 2. 最小可运行示例

`depreciate --input` 与 `basis` 使用同一份 `efs/asset-basis/v1` 批量 JSON；首次导入
（`init` / `--save-basis`）必须含 `schemaVersion`、`companyId`、`ledgerId`、
`currency`、`periodId`、`policy`、`assets`。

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

- `periodId` 是**资料所属月份**（标准表直接填目标计算月）；`effectivePeriod` 是
  **依据生效期**（init 省略 = `periodId`，add/update 必填）。
- `depreciate --input` 按首次导入口径解析，必须是含 `policy` 的完整批量文档（不是
  add/update 增量）；`--save-basis` 只用于首次记住。
- 只做一次性无状态试算可不传 `--state`：`depreciate --period ... --input batch.json
  --out ...`，不保存依据、不产生跨月记忆。
- `residualRate` 是**百分数**：5% 写 `5` 或 `"5"`，不是 `0.05`。
- 资产行用 `monthsDepreciated` + `monthsBasis`/`monthsPeriod`；`baselineMonthsDepreciated`
  只是程序写入 `basis.json` 的内部持久字段，**不是宿主输入**。
- `externalCurrentDepreciation` 是原表“本月折旧”，**只随当次 `--input` 输入比较**：
  结果显示在 `depreciation-batch-result.json` 的 `externalComparison`，不写入
  `basis.json`；`depreciate --state` 不读取外部列，所以日常次月不带外部复核。
- **历史期初差**在结果 JSON `depreciation-batch-result.json` 的 `details[]`
  （`priorScheduleDelta` / `theoreticalOpeningCumulative` / `diagnostics`），
  `summary.md` 的差异表只列**本期**差；答复时同时披露两者，并说明期初差属历史账面
  口径、未篡改期初、未塞进本期折旧。

**首次清单宿主自检**（逐条确认后再交付）：

- [ ] 1 份批量 JSON，所有资产在同一 `assets[]`，公共信息只写一次。
- [ ] 首次恰好 1 次 `depreciate --input ... --save-basis --state ...`。
- [ ] 未先 `basis init`、未读 `scripts/*.py`、未手算或核对摘要。
- [ ] 输出含明细、汇总、建议凭证（科目齐全时 `candidate`、`posted=false`）；
  输入带外部值时含 `externalComparison`。
- [ ] 同时披露历史期初差（结果 JSON）与本期外部差。

## 3. 主路径字段与七项业务口径

完整字段表、示例与“资料期/基准期/生效期”说明见
[`references/batch-basis-and-depreciation.md`](references/batch-basis-and-depreciation.md)。
要点：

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

1. **期初累计 vs 期末累计折旧**：期初为期间开始前已提累计，期末 = 期初 + 本期；历史
   账面期初原样承接，不修改、不把历史差塞进本期。
2. **已计提期限截止时点**：用 `monthsDepreciated` + `monthsBasis`（+ `monthsPeriod`）
   声明是期初（`OPENING`）还是期末（`CLOSING`，含当月）；省略时程序按日程自动判定，
   显式给错会报错。
3. **购买期间 vs 投用期间**：起提只看投用期间/日期与 `startRule`；原表无投用期时，
   向用户确认“本表购买期是否就是投用期”，确认后才映射，**不得自行假定**。
4. **本月折旧**：外部已发生金额（`externalCurrentDepreciation`）只用于复核；程序待计算
   金额是 `periodDepreciation`，两者分开。
5. **残值率 vs 残值金额**：二者互斥；率按百分数（5% = `5`）；残值参与折旧基数。
6. **资产状态**：在用 / 已提足 / 处置由期间、累计与处置日期推导；已提足本期 `0.00`。
7. **费用科目 vs 累计折旧科目**：借费用、贷累计折旧；科目缺失先算折旧、提示待补，
   补齐后再出一致的建议凭证。

原表“已计提期限”**宿主无需人工减一**：把原表数字填 `monthsDepreciated`（期末口径
可写 `monthsBasis=CLOSING`），程序按折旧日程换算并校验（“有本月折旧才减一、已提足
不减”由程序自然得出），不自洽即拒绝该批输入。

## 4. 轻量业务记忆（独立持久状态与跨会话定位）

```text
<state_root>/<companyId>/<ledgerId>/fixed-asset-depreciation/
├── basis.json              # 账套政策、科目与资产计算依据（唯一真相源）
└── runs/<periodId>.json    # 月度结果留存，仅供查询，绝不作下月累加底数
```

- **状态根必须显式给出，且在 Skill 安装目录之外**（程序会拒绝安装目录内的 `--state`）；
  优先使用 workspace 内已授权目录或用户指定目录，**不得自行新建未经授权的外部状态位置**。
- **跨会话定位**：同一 workspace 的新会话复用**同一个** `--state` + `--company` +
  `--ledger`；把该持久路径记录在 workspace 授权配置/说明中。三者一致即无需重传清单。
- **独立持久状态**：按企业与账套严格目录隔离；安装包升级时**保留**该状态目录，不要
  删除或重建，否则跨会话记忆丢失。
- **绝不重复累加**：计算期间 `P` 时，每项资产始终从生效版本的 `baselinePeriod` +
  `baselineCumulativeDepreciation` 正向推算到 `P-1` 再算 `P`；重算同月 100% 幂等。
- **推算累计 vs 账面累计**：`openingBasis=book_confirmed`（期初即外部账面确认）或
  `projected`（跨月推算/用户提供口径）；`projected` 会提示非最新过账余额。
- **更新外部账面基线**：用 `basis --action update` 给出新 `monthsDepreciated` +
  `baselineCumulativeDepreciation` + `baselinePeriod`（须早于 `effectivePeriod`），
  此后按新基线计算，历史结果不改写。
- `basis` 的 `add` 按 `assetId` 判重：事实完全一致幂等，冲突则阻断并列出字段；
  `update` 登记处置或经确认的参数变化；`show` 只读查看摘要。

## 5. 输出与“未入账”边界

| 输出 | 说明 |
|---|---|
| `depreciation-batch-result.json` | 明细、汇总、建议凭证、外部复核、阻断项；`posted=false` |
| `summary.md` | 财务可直接核对的月度摘要 |
| `details.csv` | 逐资产明细（便于表格核对） |
| `voucher.json` | **仅当**科目齐全且无阻断时输出 1 张 `efs/voucher/v1` 候选凭证；否则不生成 |

- 结果 `status`：`computed` / `partial_blocked` / `blocked`；`voucherStatus`：
  `candidate` / `accounts_incomplete` / `no_depreciation` / `blocked`。
- 建议凭证 `status="candidate"`，摘要为专业中文业务语言（如 `2026-11 固定资产折旧
  计提`），逐资产追溯见 `voucherTrace`，按科目对聚合见 `voucherGroups`；**绝不**自动
  标记已入账，正式过账由外部系统完成。
- 存在阻断项时 `status=partial_blocked`（全阻断 `blocked`），覆盖金额排除阻断项并列出
  未覆盖资产，且 `candidateVouchers=[]`（不生成任何批次建议凭证）。
- 科目缺失时 `status=computed`、`voucherStatus=accounts_incomplete`，先完成折旧计算
  并提示待补科目；补齐后重算即出一致凭证。本月无折旧则 `no_depreciation`。
- 外部复核只对当次 `--input` 输入生效：资产带 `externalCurrentDepreciation` 时在
  `externalComparison` 给出逐项与汇总差异；外部值不写入 `basis.json`，
  `depreciate --state` 不读外部列。
- **历史期初差**：逐资产 `priorScheduleDelta` / `theoreticalOpeningCumulative` /
  `diagnostics` 在 `depreciation-batch-result.json` 的 `details[]` 中；`summary.md` 的
  差异表只列**本期**差。答复时直接引用程序输出，同时披露期初差与本期差，说明期初差
  是历史账面口径差、未篡改期初；不自行复算金额、不核对摘要。
- `basis --out` 可选输出：`init/add/update` 写 `basis-update-result.json`，
  `show` 写 `basis-summary.json`。

## 6. 其他模块与底层兼容入口

调用哪个模块由调用者显式选择；包本身不做派发、编排或跨模块结转。

| 模块 | 入口（包内） | 说明 |
|---|---|---|
| EFS-02 固定资产折旧 | `scripts/enterprise_month_end.py` | 默认 `basis` / `depreciate`；底层 `run`/`verify`/`publish` |
| EFS-03 通用摊销 | `scripts/amortization_cli.py` | 无形资产/长期待摊费用直线法摊销 |
| EFS-04 工资及单位承担计提 | `scripts/payroll_accrual.py` | 外部已确认汇总行 → 候选计提 |
| EFS-05 周期性费用计提 | `scripts/periodic_accrual.py` | 单费用事项、单月的计提 |
| EFS-06 损益结转 | `scripts/profit_close.py` | 已确认调整后余额表 → 结转候选 |

### 6.1 底层单资产链路（`run` / `verify` / `publish`，兼容保留）

仅用于审计级单对象承接、复算与凭显式确认发布；普通月度批量折旧不使用。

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

- 显式材料（`run`/`verify`/`publish`）：`workspace-binding.json`、`company.json`、
  `accounting-policy.json`、`chart-of-accounts.json`、`accounting-period.json`、
  `review.json` / `review-evidence.json` / `history.json`，以及各模块自有对象；缺一即阻断。
- 状态按 `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json`
  定位；只有完整原子改名的版本才当前序，临时文件与残留发布锁不算状态。
- 首次建档/期中接入必须显式提供经确认的期初；找不到前序**不能**解释为零。
- 发布只能由**显式外部确认**触发；更正/替代须显式授权并声明预期版本与摘要（仅折旧与
  摊销入口的 `publish` 提供）。
- 退出码契约：入口/材料错误返回 `2`，标准错误输出 `EFS_VERIFY_FAILED code=...` 与
  `decision=rejected`；业务阻断**不视为**入口错误（`run` 返回 `0`，结果 `status=blocked`），
  调用方必须读取 `status`/`decision`。

## 7. 按需加载

| 需要什么 | 读哪里 |
|---|---|
| **固定资产默认路径：批量 JSON、字段、七项口径、账套记忆** | `references/batch-basis-and-depreciation.md`（主路径，先读） |
| 五个入口实际输出、Schema 版本与交付包结构 | `references/delivery/standard-output.md` |
| 结果交付/展示与独立核对（只读，内部机制） | `references/delivery/README.md` 及同目录模板 |
| 非标准资料 → 有效输入、字段字典、追问与构造 | `references/intake/README.md`、`field-dictionary.md` |
| 模块字段与边界 | `references/asset-ledger.md`、`amortization/README.md`、`payroll-accrual.md`、`periodic_accrual.md` |
| 14 个专业动作的能力状态（含未实现动作） | `references/actions/README.md` |
| 底层快照、确认与版本替代规则 | `references/month-end-snapshot.md` |
| 公共契约 | `references/contracts/` |

> `references/actions/` 中标注“仅定义未实现”的动作没有可执行入口；`references/intake/`、
> `references/delivery/` 是规范/只读交付参考，不新增可执行能力。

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

- Skill 版本：`2.2.0-rc1`（第一批整改测试包；正式 `2.1.0` 包保持发布不变，不重打）。
- 模块与模块版本：
  - `fixed-asset-depreciation` `1.1.0`（含批量 `basis`/`depreciate` 时；不含批量模块的
    旧分支保持 `1.0.0`，旧回放/样例继续有效）
  - `generic-amortization` `1.0.0`、`payroll-accrual` `1.0.0`、
    `periodic-expense-accrual` `1.0.0`、`profit-close` `1.1.0`
- 公共层：`efs_core` `1.0.0`；契约版本：`v1`（冻结）。
- 结果交付层：`1.3.0`（`references/delivery/`，只读；不重算、不导入、不抬升入账）。
- `manifest.json` 保留旧单模块字段与 `modules` 数组，并根据实际可用的批量模块决定是否
  记录 `basis` / `depreciate` 命令；`SHA256SUMS` 给出逐文件摘要。

## 10. 限制

- 材料一致性通过**不等于**业务状态已确认，也不表示已记账；候选凭证 `status` 恒为
  `candidate`，绝不出现 `posted` 或正式凭证号。
- 摘要、ID 与布尔声明不能证明操作者身份或跨设备唯一；外部复核人负责确认账簿事实、
  撤回与授权的真实性。
- 本包不包含真实企业资料；禁止向企业默认政策写入任何内容；不联网、不调用模型 API。
- 本包不做跨模块自动结转、自动过账或自动检查；`references/` 中的规范与示例不新增
  可执行能力，也不改变任何入口行为。
