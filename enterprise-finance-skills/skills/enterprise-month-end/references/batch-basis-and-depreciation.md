# 固定资产折旧主路径：账套记忆、批量折旧与建议凭证

本文件是宿主（人 / LLM / Agent）的**默认入口文档**：首次导入、新增/变更资产、每月
批量折旧与建议凭证，只读本文件即可完成；不需要阅读 `scripts/*.py` 源码，也不需要在
宿主侧计算任何内部标识、摘要或期间编号。

本文件的字段与语义以 T2 已交付的批量入口实现为准（`efs/asset-basis/v1`）；旧版单资产
`run / verify / publish` 属于底层兼容能力，**普通月度批量折旧不要使用**，见
`../SKILL.md` 第 6 节。

## 1. 两条主命令与默认路径

```sh
# 记住 / 增补 / 变更账套资产计算依据（init / add / update / show）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action init|add|update|show --state <state_root> \
    [--input <basis_or_delta.json>] [--company <id> --ledger <id>] [--out <out_dir>]

# 月度批量折旧 + 建议凭证（读已保存记忆，或 --input 一次完成）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period <YYYY-MM> --out <out_dir> \
    [--state <state_root> --company <id> --ledger <id>] \
    [--input <batch.json>] [--save-basis]
```

- **首次导入（唯一主路径，恰好 1 次业务调用）**：
  `depreciate --period 2026-11 --input batch.json --save-basis --state <state_root> --out <out_dir>`。
  它同时保存该账套依据、计算当月折旧、输出建议凭证；输入带
  `externalCurrentDepreciation` 时一并输出外部复核。**不要先 `basis init`**，也不要
  把首次导入拆成“basis + depreciate”两步；外部复核只随当次 `--input` 输入比较，
  拆两步会丢掉 `externalComparison`。
- **次月及以后（1 次调用，无重传）**：
  `depreciate --period 2026-12 --state ... --company ... --ledger ... --out ...`
  直接读取该账套已保存的 `basis.json`，不再要求用户重传清单；此模式**不读取外部列**。
- **已存账套的新增 / 变更**：`basis --action add|update --state ... --input delta.json`。
- **只建档不计算 / 分步排错（次级，不是首次主路径）**：`basis --action init` 仅保存
  依据；`basis init` 后再 `depreciate --state` 属排错分步，会丢当次外部复核。
- **一次性无状态试算**：`depreciate --period ... --input batch.json --out ...`，不传
  `--state`，不保存依据、不产生跨月记忆。
- `--save-basis` 必须与 `--state` 同用；`--state` 必须显式给出。
- `depreciate --input` 按**首次导入口径**解析：输入必须是一份完整批量文档（含
  `policy` 与完整资产行），不是 `add/update` 增量；`--save-basis` 只用于首次记住，
  之后变更请用 `basis --action add/update`。
- **不另复算、不核摘要**：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要；不读 `scripts/*.py` 源码。
- 退出码：`0` 表示已产出结果（含 `partial_blocked` / `blocked`，结果文件即交付物）；
  `2` 表示输入/状态校验失败，未产出结果。

## 2. 一份批量 JSON（同一份用于 basis 与 depreciate --input）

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
  "accounts": [
    {"code": "560207", "name": "管理费用—折旧费"},
    {"code": "160201", "name": "累计折旧"}
  ],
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

- 资产明细是**数组**：1 项资产即长度为 1 的数组；5 项资产仍是**一份** JSON。
- 首次输入**保留原始工作簿形态**：宿主直接按原表行提取为 `assets[]`，不要求用户按
  模板重写；公共信息（企业、账套、币种、政策、科目表）只写一次。
- 同一份 JSON 结构同时用于 `basis init/add/update` 与 `depreciate --input`。
- `init` 必须提供 `policy`；`add/update` 可不提供，若提供必须与已存政策完全一致。
- 原表“本月折旧”填 `externalCurrentDepreciation`，用于当次外部复核；它**不写入**
  业务记忆，`depreciate --state` 不会读取。

## 3. 字段

### 3.1 文档级

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 是 | 固定 `efs/asset-basis/v1` |
| `companyId` / `ledgerId` | 是 | 单段标识，逐字比较；与 `--company/--ledger` 同时出现时必须一致 |
| `currency` | 是 | 三位大写币种 |
| `periodId` | 是 | **资料所属月份**（原表/报表月，`YYYY-MM`）。标准资产表直接填目标计算月（如 `2026-11`） |
| `effectivePeriod` | init 可省；add/update 必填 | **依据生效期**（`YYYY-MM`）：该批资产依据从哪个月起参与计算。init 省略时 = `periodId`；必须晚于 `baselinePeriod` |
| `policy` | init 必填 | 公共折旧政策，见 3.2；公共政策只能由 `init` 建立，`add/update` 不得修改 |
| `accounts` | 否 | 可选常用科目表 `[{ "code": "560207", "name": "..." }]`；程序按 `code` 升序去重保存 |
| `assets` | 是 | 资产行数组，至少 1 项 |

### 3.2 公共政策 `policy`

`policy` 子对象为：`scale`（整数）、`rounding`（`HALF_UP`/`HALF_EVEN`）、
`depreciationMethod`（仅 `STRAIGHT_LINE`）、`startRule`、`endRule`；完整示例见 §2。

- `scale`：金额小数位（整数）；金额字符串超过精度直接报错，不静默舍入。
- `rounding`：`HALF_UP` | `HALF_EVEN`。
- `depreciationMethod`：仅 `STRAIGHT_LINE`。
- `startRule`：`MONTH_AFTER_IN_SERVICE`（投用次月起提）| `IN_SERVICE_MONTH`（投用当月起提）。
- `endRule`：`DISPOSAL_MONTH`（处置当月仍提）| `MONTH_BEFORE_DISPOSAL`（处置前月停提）。

### 3.3 资产行

| 字段 | 必填 | 说明 |
|---|---|---|
| `assetId` | 是 | 稳定唯一键；同账套内唯一 |
| `assetName` | 否 | 仅显示；改名不产生新计算版本 |
| `originalCost` | init/add 是；update 可省 | 原值金额字符串，小数位 ≤ `scale` |
| `residualValue` | 与 `residualRate` 二选一 | 残值**金额** |
| `residualRate` | 与 `residualValue` 二选一 | 残值**率，按百分数**给：年/总残值率 5% 写 `5` 或 `"5"`（**不是** `0.05`）；程序按 `量化(原值×率/100)` 推导残值金额，率须 < 100 |
| `usefulLifeMonths` | init/add 是 | 折旧期数（正整数） |
| `inServicePeriod` | 与 `inServiceDate` 二选一 | 投用期间 `YYYY-MM` |
| `inServiceDate` | 同上 | 投用日期 `YYYY-MM-DD`，取所在月；日不影响月度折旧 |
| `disposalPeriod` / `disposalDate` | 否 | 处置期间/日期，二者互斥；`null` 表示无处置 |
| `monthsDepreciated` | init/add 是；update 见 §5 | **已计提期限**（整数），口径由 `monthsBasis`/`monthsPeriod` 说明 |
| `monthsBasis` | 否 | `"CLOSING"`（期末口径，含 `monthsPeriod` 当月折旧）\| `"OPENING"`（期初口径，不含当月）。**省略时程序按折旧日程自动判定**；显式给出时校验，不一致即报错 |
| `monthsPeriod` | 否 | `monthsDepreciated` 所属月份，默认 = 文档 `periodId` |
| `baselinePeriod` | 否 | **基准期**（`YYYY-MM`），`baselineCumulativeDepreciation` 为该月**期末**累计；默认 = `effectivePeriod` 的上一个月；必须早于 `effectivePeriod` |
| `baselineCumulativeDepreciation` | init/add 是；update 见 §5 | 基准期末累计折旧（账面数，原样承接，不强制等于理论累计） |
| `baselineSource` | 非零期初必填 | `book_confirmed`（外部账面核对确认）\| `user_provided` \| `initial_zero`（新购零期初）；省略且期初为 0/0 时视为 `initial_zero` |
| `expenseAccountCode` | 否 | 折旧费用借方科目；缺失仍算折旧，凭证状态 `accounts_incomplete` |
| `accumulatedDepreciationCode` | 否 | 累计折旧贷方科目 |
| `externalCurrentDepreciation` | 否 | 外部系统本月折旧，**仅对当次 `--input` 输入**做复核差异对照；不写入业务记忆，`depreciate --state` 不读取 |

互斥约束：`residualValue`/`residualRate`、`inServicePeriod`/`inServiceDate`、
`disposalPeriod`/`disposalDate` 各只能给一个。

> `baselineMonthsDepreciated` **不是宿主输入字段**：它是程序把 `monthsDepreciated`
> 按 `monthsBasis`/`monthsPeriod` 归一后写入 `basis.json` 的持久字段（基准期期末已计提
> 月数）。宿主只提供 `monthsDepreciated` + `monthsBasis` + `monthsPeriod`。

## 4. 资料期、基准期与生效期

| 名称 | 字段 | 含义 |
|---|---|---|
| 资料期 | `periodId` | 原表/报表所属月份。标准资产表直接填目标计算月（如 `2026-11`） |
| 基准期 | `baselinePeriod` | 已确认账面累计所属的**期末**月份（如 `2026-10` 期末 = `2026-11` 期初）；默认 = `effectivePeriod` 的上一个月 |
| 生效期 | `effectivePeriod` | 该批依据**从哪个月起**参与计算。缺省（仅 init）= `periodId`；`add/update` 必填；必须晚于 `baselinePeriod` |
| 月数口径期 | `monthsPeriod` | `monthsDepreciated` 数字所属月份，默认 = `periodId` |
| 实际采用的生效期 | 结果明细 `effectivePeriod` | 对目标期间 `P`，程序取该资产 `effectivePeriod ≤ P` 的最新版本；该版本的生效期即明细里的 `effectivePeriod` |

- `monthsBasis=CLOSING`：`monthsDepreciated` 是 `monthsPeriod` 期末已计提月数（含当月）；
  `OPENING`：是期初月数（不含当月）。省略时程序按折旧日程自动判定；显式给错会报错并
  给出期望值与两种口径的候选值。
- 程序把 `monthsDepreciated` 统一换算成 `baselinePeriod` 期末口径并校验；换算不一致
  即拒绝该批输入，**不猜测、不静默改数**。

### 4.1 原表“已计提期限”怎么填

标准资产表的常见形态（原表给“已计提期限（月）”“期初累计折旧”）：

1. `periodId` = 目标计算月（如 `2026-11`）。
2. `monthsDepreciated` = 原表“已计提期限（月）”（期末口径），`monthsBasis` 可写
   `"CLOSING"`；省略时程序自动判定。
3. `baselineCumulativeDepreciation` = 原表“期初累计折旧”（= 上一月 `2026-10` 期末）。
4. `baselinePeriod` 省略即 `2026-10`；`baselineSource` 按来源写 `book_confirmed` /
   `user_provided`。
5. **宿主无需人工“减一”**：程序按日程换算，“有本月折旧才减一、已提足不减”由程序
   自然得出（已提足资产当月折旧为 `0.00`，月数按可用期限封顶）。
6. 基准期初累计**原样承接**；与理论累计的差额通过 `priorScheduleDelta` 披露（非阻断）。

### 4.2 购买期与投用期

起提只看 `inServicePeriod` / `inServiceDate` 与 `startRule`。若原表只有“购买/入账
日期”而没有“投用日期”：

- **不要**自行假定购买期就是投用期；
- 向用户确认：“**本表的购买期间是否就是投用期间？**”；
- 只有用户明确确认后才把购买期间映射为 `inServicePeriod`；否则按缺失处理并追问，
  不得猜测，也不得改走旧入口 `run`。

## 5. add / update 与历史不静默变

- **init**：新建账套依据。已存在时仅允许完全一致的重放（幂等 `unchanged`），否则报错
  并列出差异资产，改用 `add/update`。
- **add**：`assetId` 不得已存在。必须给全 `originalCost`、`usefulLifeMonths`、
  `monthsDepreciated`、`baselineCumulativeDepreciation` 与投用期/残值；相同事实重放
  幂等，同 id 事实冲突则阻断并列出冲突字段。`effectivePeriod` 必填。
- **update**：`assetId` 必须已存在，`effectivePeriod` 必填。
  - 等于该资产最新版本生效期 → **原地替换**该版本（显式修订）；大于 → **追加新版本**；
    早于 → 报错。
  - 目标月 `P` 的当月条款由 `effectivePeriod ≤ P` 的最新版本确定；但计算 `P` 的期初须按
    该目标版本所属的连续同基线段回算：从段首版 `baselinePeriod` 次月起逐月进行，每个历史
    月份使用该月时点生效的版本条款（段首版生效月之前的内部月份仍按段首版条款），不得把
    `P` 的最新版本条款套用到全部回算月份。独立查询历史月份（目标期就是该月）返回该月当期
    版本自身的计算结果，原结果不变，不追溯改写。
  - 省略 `monthsDepreciated` 与 `baselineCumulativeDepreciation` → 沿用上一版本基准
    （适合仅补科目、改处置）；给出其一即视为“新确认基线”，两者必须同时给出，并可指定
    新 `baselinePeriod`（须早于 `effectivePeriod`）。
  - 沿用上一版本基准时，新版本只在生效月起切换条款，并从旧版本上月期末的月数与累计
    继续计算；不按新月额乘历史月数，也不追溯改写生效前月份的历史结果。
  - 参数变化与沿用基准不自洽时拒绝，并提示提供新的确认基线，不静默改写历史；承接后若
    超过新应折旧额或月数不符，沿用现有逐项阻断，不截平、不补造基线。

## 6. 记住业务事实（独立持久状态与跨会话定位）

```text
<state_root>/<companyId>/<ledgerId>/fixed-asset-depreciation/
├── basis.json              # 政策、科目、资产版本数组（唯一真相源）
└── runs/<periodId>.json    # 月度结果查询存档，恒为未入账，绝不作下期累加底数
```

- **状态根必须显式给出，且位于 Skill 安装目录之外**（程序会拒绝安装目录内的
  `--state`）。路径先 `realpath` 归一（解析符号链接与 `..`），同一目录的不同写法落到
  同一存储；文件内再次校验 `companyId`/`ledgerId`，跨账套绝对隔离。
- **跨会话定位**：同一 workspace 的新会话要复用**同一个** `--state`、`--company`、
  `--ledger`；把该持久路径记录在 workspace 的授权配置/说明中，或由用户明确指定。
  只要三者一致，新会话就无需重传清单。
- **不得写入安装目录**，也**不得自行新建未经授权的外部状态位置**；状态根应使用
  workspace 内已授权目录或用户指定目录。
- 写入采用同目录临时文件 + `fsync` + 原子替换，`fcntl` 排他锁串行化读改写；内容相同的
  重放不重写文件。
- 计算任意期间 `P` 时按生效期分段：`P` 的当月条款取 `effectivePeriod ≤ P` 的最新版本；
  其期初按该目标版本的基准四元组（`baselinePeriod` + `baselineCumulativeDepreciation` +
  月数 + 来源）为组，**从该版本向前只取连续相同基线的版本，遇到不同基线即停**；不得跨过
  中间的不同基线去选更早的同基线版本（同一四元组在中间基线之后重现时，从最后一段连续
  基线起算）。从连续段首版的 `baselinePeriod` 次月起逐月回算：每个历史月份使用该月时点
  生效的版本条款（早于段首版生效月的内部月份按段首版条款，且不作为对外交付结果），段内
  后续版本只在其生效月才切换；把上一月的 `closingMonthsDepreciated`、`closingCumulative`
  原样作为下一月期初，直至 `P-1`，再按 `P` 的当月条款计算 `P`。独立查询历史月份（目标期
  就是该月）返回该月当期版本自身的计算结果，原结果不变，不追溯改写。
- `runs/` 是结果查询归档，**不参与回算**：计算期初从不读取 `runs/` 作为事实；CLI 重算
  目标月时仍按现有规则写入/覆盖该月归档（见第 7 节）。回算本身同月重算幂等、绝不重复
  累加。
- 若新版本给出通过原校验的不同确认基线，则从该基线重新起算（仅紧邻该基线的下一月标
  `book_confirmed`，其后标 `projected`），不强制跨越该基线连续。
- 每项资产标注 `openingBasis`：`book_confirmed`（`P` 恰为 `baselinePeriod+1` 且来源为
  `book_confirmed`）或 `projected`（跨月推算或用户提供口径）；`projected` 会在汇总中
  提示“非外部财务系统最新过账余额”。
- **更新外部账面基线**：导入新的外部账面累计后，用 `basis --action update` 给出新的
  `monthsDepreciated` + `baselineCumulativeDepreciation` + `baselinePeriod`，并把
  `effectivePeriod` 设为新基线之后的生效月；此后按新基线计算，历史结果不改写。

## 7. 输出（实际文件与状态，勿杜撰字段）

`depreciate --out` 写出：

| 文件 | 内容 |
|---|---|
| `depreciation-batch-result.json` | 明细、汇总、建议凭证、外部复核、阻断项；`schemaVersion=efs/depreciation-batch-result/v1`，`moduleVersion=1.1.0`，`posted=false` |
| `summary.md` | 财务可直接阅读核对的月度摘要 |
| `details.csv` | 逐资产明细（便于表格核对） |
| `voucher.json` | **仅当**科目齐全、无阻断，且任一非零明细的费用科目与累计折旧科目不相同（无借贷同科目冲突）时输出 1 张按 `(费用科目, 累计折旧科目)` 聚合的 `efs/voucher/v1` 借贷平衡候选凭证；无候选时该文件不生成/被移除 |

结果对象主要字段：

| 字段 | 说明 |
|---|---|
| `status` | `computed` \| `partial_blocked` \| `blocked` |
| `voucherStatus` | `candidate` \| `accounts_incomplete` \| `no_depreciation` \| `blocked` |
| `posted` | 恒 `false`（未入账） |
| `basisDigest` | 本期实际采用的依据摘要（程序生成） |
| `details[]` | 逐资产明细（含 `effectivePeriod`、`baselinePeriod`、`baselineSource`、`openingBasis`、`openingCumulative`、`monthlyDepreciation`、`periodDepreciation`、`closingCumulative`、`netBookValue`、`status` 等） |
| `blockedAssets[]` / `notEffectiveAssetIds[]` | 阻断资产与尚未生效资产 |
| `totals` | 本月计提、期末累计、净值与各状态数量 |
| `candidateVouchers[]` | 建议凭证数组（`candidate` 时 1 张，否则为空） |
| `voucherTrace[]` / `voucherGroups[]` | 凭证的逐资产追溯与按科目对聚合 |
| `missingAccounts[]` | 缺科目资产与缺失科目 |
| `externalComparison` | 外部本月折旧逐项与汇总差异 |
| `warnings[]` | 推算期初、阻断、未生效等提示 |

- 建议凭证 `status="candidate"`，摘要为专业中文（如 `2026-11 固定资产折旧计提`）；
  **绝不**自动标记已入账，正式过账由外部财务系统完成。
- 存在阻断项时 `status=partial_blocked`（全阻断 `blocked`），汇总覆盖金额排除阻断项、
  列出未覆盖资产，且 `candidateVouchers=[]`（无局部凭证开关）。
- 科目缺失时 `status=computed`、`voucherStatus=accounts_incomplete`，先完成折旧计算
  并提示待补科目；补齐后重算即出一致凭证。
- 存在非零明细且其费用科目与累计折旧科目逐字相同时，视为借贷科目冲突：
  `status=computed`、`voucherStatus=accounts_incomplete`，`candidateVouchers`、
  `voucherTrace`、`voucherGroups` 为空并移除 `voucher.json`；`warnings` 以
  `EFS_ASSET_ACCOUNT_CONFLICT` 逐资产提示相同科目并建议修正映射后重算。明细、期初
  期末、汇总与覆盖数照常保留，冲突资产不计入 `blockedAssets`。不同资产共用同一侧
  科目合法，科目为空走待补科目逻辑，零额行不触发冲突。
- 本月无应计提折旧时 `voucherStatus=no_depreciation`。

### 7.1 历史期初差（`priorScheduleDelta`）与答复披露

逐资产的历史期初差不在 `summary.md` 的差异表里，而在原始结果
`depreciation-batch-result.json` 的 `details[]` 中：

| 字段 | 含义 |
|---|---|
| `details[].openingCumulative` | 本期实际采用的期初累计（历史账面数，原样承接） |
| `details[].theoreticalOpeningCumulative` | 按标准日程推算的理论期初累计 |
| `details[].priorScheduleDelta` | 前两者之差（历史账面口径差） |
| `details[].diagnostics[]` | 非阻断提示；期初差非零时为 `EFS_ASSET_PRIOR_SCHEDULE_DIFF`（warning） |

`summary.md` 的“外部折旧复核”只列**本期**与外部值的差异。宿主在答复中应**同时披露
期初差与本期差**（直接引用 `details[].priorScheduleDelta` 与
`externalComparison.difference` 的程序输出），并说明期初差属历史披露口径、未篡改
期初、未塞进本期折旧。**不自行复算金额、不核对摘要**。

外部复核只对**当次**输入生效：`externalCurrentDepreciation` 不会写进 `basis.json`，
从 `--state` 重算不会带外部块；需要核对某月外部本月值时，应在该次输入中提供
`externalCurrentDepreciation`（完整批量 `--input`）。`runs/<periodId>.json` 会被
重算覆盖，外部块不作为跨月依据。

`basis --out`（可选）：

| 命令 | 输出文件 |
|---|---|
| `basis --action init/add/update --out <dir>` | `basis-update-result.json`（`schemaVersion=efs/asset-basis-summary/v1`、`action`、账套、`assetCount`、`changed`） |
| `basis --action show --out <dir>` | `basis-summary.json`（账套、政策、科目、`assetCount`、逐资产最新版本摘要，含 `baselineMonthsDepreciated`、`accountsComplete`） |

## 8. 最小可运行流程

以下示例均已在真实批量入口上从无关 cwd 运行通过（企业/账套为虚构）。

### 8.1 首次导入（唯一主路径，1 次调用）

把 §2 的 JSON 保存为 `batch.json` 后：

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period 2026-11 --input batch.json --save-basis \
    --state <state_root> --out <out_dir>
# EFS-02 depreciate: period=2026-11 status=computed voucher=candidate assets=1 total=316.67
```

这一次调用完成：记住该账套依据、计算 `2026-11` 折旧、输出建议凭证；输入带
`externalCurrentDepreciation` 时，结果 JSON 与 `summary.md` 同时给出外部复核。
下月同账套**不重传 `--input`（不重新上传清单）**；完整参数仍需
`--state --company --ledger --period --out`。

### 8.2 只建档不计算（`basis init`，次级用法）

只想先保存依据、暂不计算时：

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action init --state <state_root> --input batch.json
# EFS-02 basis init: company=demo-01 ledger=ledger-001 assets=1 written
```

`basis init` 只保存依据；它不是首次主路径（首次导入请用 8.1 的 1 次调用）。

### 8.3 分步排错（会丢当次外部复核）

已建档后，按已存依据计算（仅排错用）：

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py depreciate \
    --period 2026-11 --state <state_root> \
    --company demo-01 --ledger ledger-001 --out <out_dir>
# EFS-02 depreciate: period=2026-11 status=computed voucher=candidate assets=1 total=316.67
```

`depreciate --state` 不读外部列；需要当次外部复核时，应在该次输入中提供
`externalCurrentDepreciation`（见 8.1）。

### 8.4 新增资产（add）

```json
{
  "schemaVersion": "efs/asset-basis/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-12",
  "effectivePeriod": "2026-12",
  "assets": [
    {
      "assetId": "000019",
      "assetName": "打印机",
      "originalCost": "3600.00",
      "inServicePeriod": "2026-12",
      "usefulLifeMonths": 36,
      "residualRate": "5",
      "expenseAccountCode": "560207",
      "accumulatedDepreciationCode": "160201",
      "monthsDepreciated": 0,
      "monthsBasis": "CLOSING",
      "monthsPeriod": "2026-12",
      "baselineCumulativeDepreciation": "0.00",
      "baselineSource": "initial_zero"
    }
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action add --state <state_root> --input add.json
```

该资产购于 `2026-12`，按 `MONTH_AFTER_IN_SERVICE` 自 `2027-01` 起提：`2026-12` 当月
折旧 `0.00`，`2027-01` 自动纳入并计提。

### 8.5 变更：新确认基线（update）

```json
{
  "schemaVersion": "efs/asset-basis/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-12",
  "effectivePeriod": "2027-01",
  "assets": [
    {
      "assetId": "000018",
      "monthsDepreciated": 9,
      "monthsBasis": "CLOSING",
      "monthsPeriod": "2026-12",
      "baselinePeriod": "2026-12",
      "baselineCumulativeDepreciation": "2860.00",
      "baselineSource": "book_confirmed"
    }
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action update --state <state_root> --input update-baseline.json
```

计算 `2027-01` 时该资产 `openingBasis=book_confirmed`、期初 `2860.00`，`2027-02` 起
自动转为 `projected`。历史月份（`2026-11`/`2026-12`）结果不受影响。

处置也走 update（不需重新给基线）：

```json
{"schemaVersion":"efs/asset-basis/v1","companyId":"demo-01","ledgerId":"ledger-001",
 "currency":"CNY","periodId":"2027-02","effectivePeriod":"2027-02",
 "assets":[{"assetId":"000018","disposalPeriod":"2027-02"}]}
```

按 `DISPOSAL_MONTH`，`2027-02` 仍计提，`2027-03` 起停止。

### 8.6 查看已记依据（show）

输出形如（以 init+add 后、执行 update 前为例；`months` 为最新版本的基准期期末已计提
月数，值随最新版本变化）：

```sh
python3 -I -B -S <skill>/scripts/enterprise_month_end.py basis \
    --action show --state <state_root> --company demo-01 --ledger ledger-001
# EFS-02 basis show: company=demo-01 ledger=ledger-001 assets=2
#   000018 办公电脑 effective=2026-11 baseline=2026-10 months=7 source=book_confirmed accounts=complete
```

## 9. 宿主硬约束

- 直接按**原始工作簿**提取事实，构造**一份**批量 JSON，**一次**调用完成计算与建议凭证；
  不拆成逐资产多次调用，不要求用户按模板重写原表。
- **首次清单只发 1 次** `depreciate --input ... --save-basis --state ...`；不先
  `basis init`、不拆成两次调用（拆两步会丢当次 `externalComparison`）。
- **次月只发 1 次** `depreciate --state ... --company ... --ledger ... --period ... --out ...`，
  不重传 `--input`；已存账套的
  新增/变更用 `basis --action add|update`。
- 直接引用程序输出；**不另写脚本复算金额、不 `shasum`/`sha256sum`/`hashlib` 核对摘要**。
- 只使用本文件与 `../SKILL.md` 记录的字段；内部标识、`businessId`、`contentSha256`、
  `startMonth` 等由程序生成，宿主**不读源码、不手算**。
- 不伪造 `review.json`、`history.json`、`opening-confirmation.json` 等治理材料；普通
  月度批量折旧不进入审计治理流，也不需要这些文件。
- 不猜购买期/投用期、原值、残值、累计、折旧方法；缺投用期时按 §4.2 向用户确认。
- 已提供的事实直接采用，空白**不等于**零；只有确实缺失的公共政策或关键金额才集中追问。
- 真实资料只允许在**授权环境**处理；真实资料不得进入 Git、公开包或公共夹具。
