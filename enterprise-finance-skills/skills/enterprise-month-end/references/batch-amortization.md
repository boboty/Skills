# 无形资产与长期待摊费用摊销主路径：账套记忆、批量摊销与建议凭证

本文件是宿主（人 / LLM / Agent）使用**批量摊销**的默认入口文档：首次导入、新增/变更、
每月摊销与建议凭证，只读本文件即可完成；不需要阅读 `scripts/*.py` 源码，也不需要在
宿主侧计算任何内部标识、摘要或期间编号。

字段与语义以批量入口实现为准（`efs/amortization-basis/v1`）；旧版单对象
`run / verify / publish` 属于底层兼容能力，**普通月度批量摊销不要使用**，见
第 12 节。

## 1. 两条主命令与默认路径

```sh
# 记住 / 增补 / 变更账套摊销依据（init / add / update / show）
python3 -I -B -S <skill>/scripts/amortization_cli.py basis \
    --action init|add|update|show --state <state_root> \
    [--input <basis_or_delta.json>] [--company <id> --ledger <id>] [--out <out_dir>]

# 月度批量摊销 + 建议凭证（读已保存依据，或 --input 一次完成）
python3 -I -B -S <skill>/scripts/amortization_cli.py amortize \
    --period <YYYY-MM> --out <out_dir> \
    [--state <state_root> --company <id> --ledger <id>] \
    [--input <batch.json>] [--save-basis]
```

- **首次导入（唯一主路径，恰好 1 次业务调用）**：
  `amortize --period 2026-11 --input batch.json --save-basis --state <state_root> --out <out_dir>`。
  它同时保存该账套依据、计算当月摊销、输出建议凭证。**不要先 `basis init`**，也不要把
  首次导入拆成“basis + amortize”两步。
- **次月及以后（1 次调用，无重传）**：
  `amortize --period 2026-12 --state ... --company ... --ledger ... --out ...`
  直接读取该账套已保存的 `basis.json`，不再要求用户重传清单。
- **已存账套的新增 / 变更**：`basis --action add|update --state ... --input delta.json`。
- **只建档不计算 / 分步排错（次级，不是首次主路径）**：`basis --action init` 仅保存依据。
- **一次性无状态试算**：`amortize --period ... --input batch.json --out ...`，不传
  `--state`，不保存依据、不产生跨月记忆。
- `--save-basis` 必须与 `--state` 同用；`--state` 必须显式给出。
- `amortize --input` 按**首次导入口径**解析：输入必须是一份完整批量文档（含 `policy`
  与完整事项行），不是 `add/update` 增量；`--save-basis` 只用于首次记住，之后变更请用
  `basis --action add/update`。
- **不另复算、不核摘要**：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要；不读 `scripts/*.py` 源码。
- 退出码：`0` 表示已产出结果（含 `partial_blocked` / `blocked` / `accounts_incomplete`，
  结果文件即交付物）；`2` 表示输入/状态校验失败，未产出结果。

## 2. 一份批量 JSON（同一份用于 basis 与 amortize --input）

```json
{
  "schemaVersion": "efs/amortization-basis/v1",
  "companyId": "demo-05",
  "ledgerId": "ledger-005",
  "currency": "CNY",
  "periodId": "2026-11",
  "policy": {
    "scale": 2,
    "rounding": "HALF_UP",
    "amortizationMethod": "STRAIGHT_LINE",
    "startRule": "MONTH_AFTER_IN_SERVICE",
    "endRule": "MATURITY_MONTH",
    "usageAccounts": [
      {"usage": "admin", "expenseAccountCode": "6602", "accumulatedAmortizationCode": "1703"},
      {"usage": "operations", "expenseAccountCode": "6601", "accumulatedAmortizationCode": "1702"}
    ]
  },
  "accounts": [
    {"code": "1702", "name": "累计摊销"},
    {"code": "1703", "name": "长期待摊费用"},
    {"code": "6601", "name": "管理费用—无形资产摊销"},
    {"code": "6602", "name": "管理费用—长期待摊摊销"}
  ],
  "items": [
    {
      "objectId": "I-001",
      "objectName": "虚构软件著作权",
      "category": "INTANGIBLE_ASSET",
      "usage": "operations",
      "originalAmount": "36000.00",
      "residualValue": "0.00",
      "termMonths": 36,
      "inServicePeriod": "2026-01",
      "baselineCumulativeAmortization": "9000.00",
      "baselineSource": "book_confirmed"
    },
    {
      "objectId": "D-001",
      "objectName": "虚构装修费",
      "category": "LONG_TERM_DEFERRED_EXPENSE",
      "usage": "admin",
      "originalAmount": "12000.00",
      "residualValue": "0.00",
      "termMonths": 24,
      "inServicePeriod": "2026-06",
      "baselineCumulativeAmortization": "2000.00",
      "baselineSource": "book_confirmed"
    }
  ]
}
```

- 事项明细是**数组**：1 项即长度为 1 的数组；多项仍是**一份** JSON。
- 首次输入**保留原始工作簿形态**：宿主按原表行提取为 `items[]`，不要求用户按模板重写；
  公共信息（企业、账套、币种、政策、科目映射）只写一次。
- 同一份 JSON 结构同时用于 `basis init/add/update` 与 `amortize --input`。
- `init` 必须提供 `policy`；`add/update` 可不提供，若提供必须与已存政策完全一致。

## 3. 字段

### 3.1 文档级

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 是 | 固定 `efs/amortization-basis/v1` |
| `companyId` / `ledgerId` | 是 | 单段标识，逐字比较；与 `--company/--ledger` 同时出现时必须一致 |
| `currency` | 是 | 三位大写币种 |
| `periodId` | 是 | **资料所属月份**（原表/报表月，`YYYY-MM`）。标准摊销表直接填目标计算月 |
| `effectivePeriod` | init 可省；add/update 必填 | **批次级依据生效期**（`YYYY-MM`）：该批依据从哪个月起参与计算。init 省略时 = `periodId`（显式 `null` 也拒绝）；必须晚于 `baselinePeriod`。`add/update` 缺失或显式为 `null` 一律拒绝，不会回落 `periodId`；**不接受事项行级 `effectivePeriod`** |
| `policy` | init 必填 | 公共摊销政策，见 3.2；公共政策只能由 `init` 建立，`add/update` 不得修改 |
| `accounts` | 否 | 可选常用科目目录 `[{"code": "...", "name": "..."}]`；程序按 `code` 升序去重保存，并**按 `effectivePeriod` 版本化**（`basis.json` 内部保存 `accountRevisions`，历史月份只用当时已生效的目录）。它**只是目录/展示参考，不是白名单**：凭证金额仍按事项/用途映射生成；使用到的科目未列入当期目录时输出 `EFS_AMORTIZATION_ACCOUNT_NOT_IN_CHART` 提示，不阻断、不改科目 |
| `items` | 是 | 事项行数组，至少 1 项 |

### 3.2 公共政策 `policy`

| 字段 | 必填 | 说明 |
|---|---|---|
| `scale` | 是 | 金额小数位（整数）；金额字符串超过精度直接报错，不静默舍入 |
| `rounding` | 是 | `HALF_UP` 或 `HALF_EVEN` |
| `amortizationMethod` | 是 | 仅 `STRAIGHT_LINE`（直线法） |
| `startRule` | 是 | `MONTH_AFTER_IN_SERVICE`（投用次月起摊）或 `IN_SERVICE_MONTH`（投用当月起摊） |
| `endRule` | 是 | `MATURITY_MONTH`（到期当月为最后一期）或 `MONTH_BEFORE_MATURITY`（到期前月为最后一期） |
| `usageAccounts` | 否 | `usage` → 费用/累计摊销（或长期待摊）科目映射数组；映射项可只给一侧或都不给，缺失侧按“未映射”处理。缺映射且事项未覆盖科目时，仍计算明细但凭证状态为 `accounts_incomplete` |

`usageAccounts[]` 每项为
`{"usage": "...", "expenseAccountCode": "...", "accumulatedAmortizationCode": "..."}`；
只有 `usage` 必填，两个科目字段都可省略（只缺一侧也可），缺失侧视为未映射；
`usage` 唯一，程序按 `usage` 升序保存。`endRule` 的到期月由程序按
`起月 + termMonths − 1` 推算，`MONTH_BEFORE_MATURITY` 时到期月为最后一期的次月，
**不要求宿主再提供到期日**。

### 3.3 事项行

| 字段 | 必填 | 说明 |
|---|---|---|
| `objectId` | 是 | 稳定唯一键；同账套内唯一 |
| `objectName` | 否 | 仅显示，但**按生效期版本化**：未来生效期的改名只影响该期及以后，历史月份输出保持不变；改名本身也算一次依据变更（同样走 `add/update` 的冲突/生效期规则） |
| `category` | init/add 是；update 可省 | `INTANGIBLE_ASSET`（无形资产）或 `LONG_TERM_DEFERRED_EXPENSE`（长期待摊费用） |
| `usage` | init/add 是；update 可省 | 用途键，对应 `policy.usageAccounts[].usage` |
| `originalAmount` | init/add 是；update 可省 | 原值金额字符串，小数位 ≤ `scale` |
| `residualValue` | init/add 是；update 可省 | 残值金额（可为 `0.00`），必须小于原值 |
| `termMonths` | init/add 是；update 可省 | 摊销期限（自然月数，正整数） |
| `inServicePeriod` | 与 `inServiceDate` 二选一 | 投用期间 `YYYY-MM` |
| `inServiceDate` | 同上 | 投用日期 `YYYY-MM-DD`，取所在月；日不影响月度摊销 |
| `expenseAccountCode` | 否 | 覆盖政策映射的费用借方科目 |
| `accumulatedAmortizationCode` | 否 | 覆盖政策映射的累计摊销/待摊贷方科目 |
| `baselinePeriod` | 否 | **基准期**（`YYYY-MM`），`baselineCumulativeAmortization` 为该月**期末**累计；默认 = `effectivePeriod` 的上一个月；必须早于 `effectivePeriod` |
| `baselineCumulativeAmortization` | init/add 是；update 可省 | 基准期末累计摊销（账面数，原样承接，不强制等于理论累计） |
| `baselineSource` | 累计非零或基准期已有摊销月时必填 | `book_confirmed`（外部账面核对确认）、`user_provided` 或 `initial_zero`（仅零累计且基准期尚无摊销月）；零期初且零摊销月时省略视为 `initial_zero` |

互斥约束：`inServicePeriod` / `inServiceDate` 只能给一个。程序把投用日期归一为月份，
把基准期期末已摊销月数由日程自动推导，**不要求宿主提供已摊销月数**。

## 4. 资料期、基准期与生效期

| 名称 | 字段 | 含义 |
|---|---|---|
| 资料期 | `periodId` | 原表/报表所属月份。标准摊销表直接填目标计算月 |
| 基准期 | `baselinePeriod` | 已确认账面累计所属的**期末**月份；默认 = `effectivePeriod` 的上一个月 |
| 生效期 | `effectivePeriod` | 该批依据从哪个月起参与计算。缺省（仅 init）= `periodId`；`add/update` 必填且不得为 `null`；必须晚于 `baselinePeriod`。生效期是**文档级**字段，不写在事项行 |
| 实际采用的生效期 | 结果明细 `effectivePeriod` | 对目标期间 `P`，程序取该事项 `effectivePeriod ≤ P` 的最新版本 |

- 计算任意期间 `P` 时，每项事项从其**生效版本**的 `baselinePeriod` +
  `baselineCumulativeAmortization` 正向推算到 `P-1` 再算 `P`。
- 期初累计**原样承接**；与标准日程理论累计的差额通过 `priorScheduleDelta` 披露
  （非阻断），不并入本期摊销。
- 起月只看 `inServicePeriod` / `inServiceDate` 与 `startRule`。若原表只有购买/入账
  日期而没有投用日期，**先向用户确认购买期是否即投用期**，不得猜测。

## 5. add / update 与历史不静默变

- **init**：新建账套依据。已存在时仅允许完全一致的重放（幂等 `unchanged`），否则报错
  并列出差异事项，改用 `add/update`。
- **add**：`objectId` 不得已存在。必须给全 `category`、`usage`、`originalAmount`、
  `residualValue`、`termMonths`、投用期与 `baselineCumulativeAmortization`；
  `effectivePeriod` 必填。相同事实重放幂等（**按完整事实比较，包含 `objectName`**；与任一已存版本一致即视为重放，包括被后续 update 取代的历史原始版本）；同 id 事实冲突则阻断并列出冲突字段（仅改名也会列出 `objectName`）。
  生效期之前的目标月份**不参与计提**，并在结果 `notEffectiveObjectIds[]` 与
  `summary.md` 中明确列出。纯 `add` 重放只校验事实，**不会采用请求里的 `accounts` 目录**
  覆盖当前目录，也不要求改写依据；只有真实新增事项时才采用该次请求的目录。
- **update**：`objectId` 必须已存在，`effectivePeriod` 必填。
  - 等于该事项最新版本生效期 → **原地替换该版本**（显式修订）；被替换的原版本保存在
    `supersededRevisions` 中，使原始 `add` 重放仍可识别为幂等，同时“仅改名”的新事实仍会
    冲突并列出 `objectName`。大于 → 追加新版本；早于最新版本生效期 → 报错。
  - `basis --action show` 展示每个事项当前生效的最新版本；历史目标期仍取当时生效的版本，
    输出不被后续修订改写。
  - 任意目标期间 `P` 只使用 `effectivePeriod ≤ P` 的最新版本，因此
    `P < effectivePeriod` 的历史计算依据与结果不变。
  - 同生效期且省略基线字段 → **保留该版本已确认的基线**（`baselinePeriod`、
    `baselineCumulativeAmortization`、`baselineSource` 均不变），仅修改名称/科目等，
    不会回退到上期旧版本推算；以免仅改名抹掉已确认账面期初。
  - 更晚生效且省略基线字段 → 程序把旧版本在 `effectivePeriod-1` 的已算累计**自动承接**
    为新版本期初（来源记为 `projected`），保证生效期期初等于上一月旧结果。
  - 给出新确认基线时，必须同时给 `baselineCumulativeAmortization`，可指定
    `baselinePeriod` 与 `baselineSource`（须早于 `effectivePeriod`）。
  - 未带 `effectivePeriod`、显式 `null` 或早于最新版本生效期：拒绝，不静默改写历史。
  - 金额/期限等字段**显式 `null` 与缺键不同**：缺键表示“沿用当前值”，显式 `null` 不符合
    金额字符串等契约，整份请求拒绝且不落盘。

## 6. 记住业务事实（独立持久状态与跨会话定位）

```text
<state_root>/<state_component(companyId)>/<state_component(ledgerId)>/generic-amortization/
├── basis.json              # 政策、科目映射、账户目录版本、事项版本数组（唯一真相源）
├── blocked-history.json    # 阻断曾实际生效的月份（持久，不受 runs 增删影响）
└── runs/<periodId>.json    # 月度结果查询存档，恒为未入账，绝不作下期累加底数
```

- 目录名是程序生成的无碰撞编码，**宿主不得自行拼接或依赖字面目录名**：普通全小写 ID 原样保留
  （兼容旧根）；含大写字母或恰为 `.` / `..` 的 ID 编码为
  `~<小写>--<大小写掩码十六进制>`（`~` 不是合法 ID 字符，故不会与字面 ID 冲突，且可解码还原）。
  这样 `ledger-005`/`LEDGER-005`、`("." ,"ledger-dot")`/`("ledger-dot","." )` 等逐字合法但
  大小写或路径特殊身份都能在大小写不敏感文件系统上共存；文件内仍逐字比较
  `companyId`/`ledgerId`，跨账套读取会因身份不符被拒绝。
- **旧字面路径升级兼容**：新版优先读取编码目录；若编码目录尚无依据，会检查旧版字面
  `<companyId>/<ledgerId>/generic-amortization` 目录，且仅当其中 `basis.json` 的
  `companyId`/`ledgerId` 与请求**逐字相同**时才使用（避免大小写别名误读别的账套）。
  旧路径依据只读续算、不被新编码覆盖。
- **新身份与旧字面目录重名（大小写不敏感文件系统）**：若新身份的字面路径已被另一个身份
  的旧依据占用（例如旧 r2 的 `LEDGER-005` 物理占住 `ledger-005`），新身份改用全转义目录
  `~<lower>--<mask>`（公司、账套两段都转义）；旧字面依据保持原样可读，新身份在其编码
  目录新建，二者同根共存。
- `basis.json` 内部以 `accountRevisions: [{effectivePeriod, accounts}]` 保存目录版本；`accounts`
  字段保留最新目录供展示。历史月份的计算与提示使用当期已生效目录，未来提交的目录不回写历史警告。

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
- 计算任意期间 `P` 时，每项事项都从其生效版本的 `baselinePeriod` +
  `baselineCumulativeAmortization` 正向推算到 `P-1` 再算 `P`；`runs/` 只读。因此
  **重算同月 100% 幂等、绝不重复累加**。
- 每项事项标注 `openingBasis`：`book_confirmed`（`P` 恰为 `baselinePeriod+1` 且来源为
  `book_confirmed`）或 `projected`（跨月推算或用户提供口径）；`projected` 会在结果中
  提示“非外部财务系统最新过账余额”。基准来源另见 `baselineSource`，两者分开披露。
- **更新外部账面基线**：导入新的外部账面累计后，用 `basis --action update` 给出新的
  `baselinePeriod` + `baselineCumulativeAmortization` + `baselineSource`，并把
  `effectivePeriod` 设为新基线之后的生效月；此后按新基线计算，历史结果不改写。

## 7. 输出（实际文件与状态，勿杜撰字段）

`amortize --out` 写出：

| 文件 | 内容 |
|---|---|
| `amortization-batch-result.json` | 明细、汇总、建议凭证、阻断/未生效/待补科目；`schemaVersion=efs/amortization-batch-result/v1`，`moduleVersion=1.1.0`，`posted=false` |
| `summary.md` | 财务可直接阅读核对的月度摘要 |
| `details.csv` | 逐事项明细（便于表格核对） |
| `voucher.json` | **仅当**科目齐全、无阻断，且任一非零事项的费用科目与累计摊销/待摊科目不相同（无借贷同科目冲突）时输出 1 张 `efs/voucher/v1` 借贷平衡候选凭证：按 `(费用科目, 累计摊销/待摊科目)` **科目对逐对生成一借一贷**，同一科目对的多事项金额合并，不同科目对即使同侧科目相同也不合并；无候选时该文件不生成/被移除 |

结果对象主要字段：

| 字段 | 说明 |
|---|---|
| `status` | `computed` \| `partial_blocked` \| `blocked` |
| `voucherStatus` | `candidate` \| `accounts_incomplete` \| `no_amortization` \| `blocked` |
| `posted` | 恒 `false`（未入账） |
| `basisDigest` | 本期实际采用的依据摘要（程序生成） |
| `details[]` | 逐事项明细（含 `category`、`effectivePeriod`、`baselinePeriod`、`baselineSource`、`openingBasis`、`openingCumulative`、`theoreticalOpeningCumulative`、`priorScheduleDelta`、`monthlyAmortization`、`periodAmortization`、`tailTopUp`、`closingCumulative`、`netCarryingAmount`、`status` 等） |
| `blockedItems[]` / `notEffectiveObjectIds[]` | 阻断事项与尚未生效事项 |
| `totals` | 本期摊销、期末累计、账面价值与各状态数量；阻断时覆盖金额排除阻断项 |
| `candidateVouchers[]` | 建议凭证数组（`candidate` 时 1 张，否则为空） |
| `voucherTrace[]` / `voucherGroups[]` | 凭证的逐事项追溯与按 `(费用科目, 累计摊销/待摊科目)` 科目对聚合；`voucher.json` 的分录也按同一科目对逐对生成 |
| `missingAccounts[]` | 缺科目事项与缺失科目 |
| `priorScheduleDeltas[]` | 非零历史期初差的逐事项汇总 |
| `warnings[]` | 推算期初、阻断、未生效等提示 |

- 建议凭证 `status="candidate"`，摘要为专业中文（如 `2026-11 摊销计提`）；
  **绝不**自动标记已入账，正式过账由外部财务系统完成。
- 存在阻断项时 `status=partial_blocked`（全阻断 `blocked`），汇总覆盖金额排除阻断项、
  列出未覆盖事项，且 `candidateVouchers=[]`（无局部凭证开关）。
- 科目缺失（含用途映射只缺费用或只缺累计摊销一侧、或两侧都缺）时 `status=computed`、
  `voucherStatus=accounts_incomplete`，先完成摊销计算并提示待补科目；补齐后重算即出一致凭证。
- 存在非零事项且其费用科目与累计摊销/待摊科目逐字相同时（无论来自用途映射还是对象
  级科目覆盖），视为借贷科目冲突：`status=computed`、`voucherStatus=accounts_incomplete`，
  `candidateVouchers`、`voucherTrace`、`voucherGroups` 为空并移除 `voucher.json`；
  `warnings` 以 `EFS_AMORTIZATION_ACCOUNT_CONFLICT` 逐对象提示相同科目并建议修正映射
  后重算。明细、期初期末、汇总与覆盖数照常保留，冲突对象不计入 `blockedItems`。
  不同对象共用同一侧科目合法，科目为空走待补科目逻辑，零额行不触发冲突。
- 本期无应摊销金额时 `voucherStatus=no_amortization`；到期后各月金额为 `0.00`，
  不生成零额分录。历史账面累计提前等于可摊销基数时，当期按正常月额可补到基数即正常
  计算，之后月份为 `0.00`；首次计算一个已到期月份时，程序会从基准期正向推完剩余月份
  （含末期尾差）再给出到期结果。已到期但确认账面累计仍低于基数的，按原样承接并披露
  `priorScheduleDelta`（差额），不无依据拒绝。
- 最后一期用“可摊销基数 − 已累计”补齐尾差，`tailTopUp` 单独披露，累计恰好等于
  原值 − 残值。若舍入后的月额累计会超过基数，或已确认期初高于理论累计但低于基数，程序在
  首次会超额的期间按“基数 − 已累计”封顶（`cappedToBase=true`、`tailTopUp` 可为负），
  之后各期为 `0.00`，不阻断、不超额。

### 7.1 历史期初差（`priorScheduleDelta`）

| 字段 | 含义 |
|---|---|
| `details[].openingCumulative` | 本期实际采用的期初累计（历史账面数，原样承接） |
| `details[].theoreticalOpeningCumulative` | 按标准日程推算的理论期初累计 |
| `details[].priorScheduleDelta` | 前两者之差（历史账面口径差）；非零时为提示项 |
| `details[].diagnostics[]` | 非阻断提示；期初差非零时为 `EFS_AMORTIZATION_PRIOR_SCHEDULE_DIFF`（warning） |

宿主在答复中应**同时披露**期初差与本期金额（直接引用程序输出），并说明期初差属历史
披露口径、未篡改期初、未塞进本期摊销。**不自行复算金额、不核对摘要**。

## 8. 最小可运行流程

以下命令的路径均为虚构示例；实际使用时把 `<skill>`、`<state_root>`、`<out_dir>`
换成本机路径。

### 8.1 首次导入（唯一主路径，1 次调用）

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py amortize \
    --period 2026-11 --input batch.json --save-basis \
    --state <state_root> --out <out_dir>
# EFS-R05 amortize: period=2026-11 status=computed voucher=candidate objects=2 total=1500.00
```

这一次调用完成：记住该账套依据、计算 `2026-11` 摊销、输出建议凭证。
下月同账套**不重传 `--input`（不重新上传清单）**；完整参数仍需
`--state --company --ledger --period --out`。

### 8.2 次月续算（1 次调用）

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py amortize \
    --period 2026-12 --state <state_root> \
    --company demo-05 --ledger ledger-005 --out <out_dir>
# EFS-R05 amortize: period=2026-12 status=computed voucher=candidate objects=2 total=1500.00
```

### 8.3 新增事项（add）

```json
{
  "schemaVersion": "efs/amortization-basis/v1",
  "companyId": "demo-05",
  "ledgerId": "ledger-005",
  "currency": "CNY",
  "periodId": "2027-01",
  "effectivePeriod": "2027-01",
  "items": [
    {
      "objectId": "N-001",
      "objectName": "虚构新软件",
      "category": "INTANGIBLE_ASSET",
      "usage": "operations",
      "originalAmount": "12000.00",
      "residualValue": "0.00",
      "termMonths": 12,
      "inServicePeriod": "2026-12",
      "baselinePeriod": "2026-12",
      "baselineCumulativeAmortization": "0.00",
      "baselineSource": "initial_zero"
    }
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py basis \
    --action add --state <state_root> --input add.json
# EFS-R05 basis add: company=demo-05 ledger=ledger-005 objects=3 written
```

该事项 `2026-12` 当月不参与计提（结果 `notEffectiveObjectIds` 会列出），`2027-01`
起自动进入明细/汇总/凭证。

### 8.4 变更（update：新确认基线或新条款）

```json
{
  "schemaVersion": "efs/amortization-basis/v1",
  "companyId": "demo-05",
  "ledgerId": "ledger-005",
  "currency": "CNY",
  "periodId": "2027-01",
  "effectivePeriod": "2027-01",
  "items": [
    {"objectId": "I-001", "originalAmount": "72000.00"}
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py basis \
    --action update --state <state_root> --input update.json
```

程序把 `2026-12` 的旧口径已算累计自动承接为 `2027-01` 期初（`openingBasis=projected`），
`2027-01` 起按新原值计算；`2026-11`/`2026-12` 结果不变。

只想登记新的外部账面累计时，在 update 中给基线三件套：

把上面 update 文档 `items` 换成下面这一行（`effectivePeriod` 仍在**文档级**，不要写进
事项行）：

```json
{"objectId": "I-001", "baselinePeriod": "2026-12",
 "baselineCumulativeAmortization": "11001.00", "baselineSource": "book_confirmed"}
```

此时 `2027-01` 的 `openingBasis=book_confirmed`，`priorScheduleDelta` 披露历史差。

### 8.5 查看已记依据（show）

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py basis \
    --action show --state <state_root> --company demo-05 --ledger ledger-005
# EFS-R05 basis show: company=demo-05 ledger=ledger-005 objects=3
#   D-001 虚构装修费 effective=2026-11 baseline=2026-10 months=4 source=book_confirmed accounts=complete
#   I-001 虚构软件著作权 effective=2027-01 baseline=2026-12 months=11 source=book_confirmed accounts=complete
#   N-001 虚构新软件 effective=2027-01 baseline=2026-12 months=0 source=initial_zero accounts=complete
```

`show` 对每个事项只展示**最后一条（最新）版本**；历史目标期仍按各自当时生效的版本计算，
不会被 show 或后续修订改写。若尚未执行 §8.4 的生效变更，`I-001` 会显示
`effective=2026-11 baseline=2026-10 months=9`；执行后显示上例的 `2027-01 / 2026-12 / 11`。

## 9. 建议凭证口径

- 一张候选凭证，按 `(费用科目, 累计摊销/待摊科目)` **科目对**逐对生成一借一贷；同一
  科目对的多事项金额合并，不同科目对不合并同侧科目。借贷精确平衡，金额与
  `details[].periodAmortization` 合计一致，且与 `voucherGroups[]` 逐组对应。
- 无金额为零的分录；无应摊销金额时不生成凭证。
- 建议凭证摘要如 `2026-11 摊销计提`；`status="candidate"`、`posted=false`，正式入账由
  外部财务系统完成。

## 10. 宿主硬约束

- 直接按**原始工作簿**提取事实，构造**一份**批量 JSON，**一次**调用完成计算与建议凭证；
  不拆成逐事项多次调用，不要求用户按模板重写原表。
- **首次清单只发 1 次** `amortize --input ... --save-basis --state ...`；不先 `basis init`。
- **次月只发 1 次** `amortize --state ... --company ... --ledger ... --period ... --out ...`，
  不重传 `--input`；已存账套的
  新增/变更用 `basis --action add|update`。
- 直接引用程序输出；**不另写脚本复算金额、不 `shasum`/`sha256sum`/`hashlib` 核对摘要**。
- 只使用本文件记录的字段；内部标识、摘要、基准月数由程序生成，宿主**不读源码、不手算**。
- 不伪造 `review.json`、`history.json`、确认书等治理材料；普通月度批量摊销不进入审计
  治理流，也不需要这些文件。
- 不猜投用期、原值、残值、累计、摊销期限与方法；缺失时向用户确认。空白**不等于**零。
- 事项行内**语义性/取值**不一致（如残值不低于原值、可摊销基数 ≤ 0、月摊销额量化为 0、
  承接累计超过可摊销基数、`termMonths` 非正、同文档内同 `objectId` 但事实冲突）只阻断
  对应行：其他合法事项照常输出，`status=partial_blocked`、列出 `blockedItems[]` 且不产出
  残缺凭证；同 objectId 冲突时涉及该 id 的行都不纳入计算。
- **契约错误优先于行级业务冲突**：处理任何行级业务降级（重复 id、非正期限等）之前，先对
  **全部行**校验字段契约：null、所有字段类型（含 `objectName` 字符串、`usage`/科目标识、
  `termMonths` 整数）、`category` 枚举、金额字符串/词法/政策精度、`inServicePeriod` 与
  `inServiceDate` 二选一、`baselineSource` 枚举、`baselinePeriod` 格式等；任一行违反即整份
  拒绝且不落盘。业务冲突不能“跳过”或掩盖契约错误。
- **基线条件必填**：`baselinePeriod` 必须早于 `effectivePeriod`；若基准期按起算规则已有
  摊销月，即使累计为 `0.00` 也必须提供合法 `baselineSource`，且不得为 `initial_zero`
  （`initial_zero` 只适用于零累计且零摊销月）；非零累计必须有合法来源。上述检查在重复
  id/非正期限判定之前执行。首次导入带行级阻断时，
  合法行与 `blockedRows` 阻断事实会一起持久化；此后**仅 `--state` 的同月重算仍保持
  `partial_blocked`/`blocked`、不生成残缺凭证，也不会把归档覆盖成 computed**。被阻断行
  需修正后以 `basis --action add` 补入。补录的 `effectivePeriod` 同时是“解除阻断”的起点：
  `blockedRows[].clearedFrom` 记录该生效期；目标期早于它时历史阻断与归档保持不变，目标期
  达到或晚于它才按修正后事项计算。补录生效期不晚于阻断所在期时，程序依据
  `blocked-history.json`（阻断实际生效过的月份，持久保存）判断：若更早月份曾实际报告过
  该阻断，必须保留到补录生效期为止，重算那些月份仍为 `partial_blocked`/`blocked`、
  不生成部分凭证、归档字节/mtime 不变；只有从未实际报告过该阻断的更早月份才可以按修正后
  事项计算。该判断**不依赖** `runs/` 查询归档是否存在，删除/移动 `runs/` 不改变补录后的
  历史授权。升级或首次建立 `blocked-history.json` 时，程序会在锁内先扫描既有 `runs/`
  把报告过的历史阻断合并进来，并写入 `"complete": true`；**complete 后不再把 `runs/`
  作为历史授权/金额底数**，但幂等比较仍会读取**目标月份自身**的普通 run 档。旧月份档必须
  是普通文件，且其 `status`/`totals.blockedCount` 必须与 `blockedItems` 一致
  （`partial_blocked`/`blocked` 必须有非空阻断数组；`computed` 必须为空数组），缺字段或
  矛盾均受控拒绝。
  尚未 complete 的旧格式历史会做一次可识别迁移；合法月份名的旧档不可读/坏 JSON/结构非法
  必须受控失败（exit 2）保留现状，不能当作“从未阻断”。历史文件损坏/版本/形状/非普通文件
  同样受控失败。合法但尚未 complete 的旧空 history 仍会扫描旧档；complete 后仅在幂等
  比较时读取目标月自身 run。`applied` 是**单调权威历史**：既有键/期间不得删除或改写，
  新 run 的阻断集合只要求包含于新 history（同月旧阻断可保留）；跨期删除已归档阻断会被
  拒绝并保留 pending。恢复时 intent 已持久化，先完整暂存 run/history 并 fsync，再事务替换。
  失败语义按实际落盘点区分：
  1. **首次 intent 尚未持久化**：暂存/打开失败或 replace 前失败时没有 pending、无当期
     run/out、无暂存文件。失败边界**不回滚已完成的前置步骤**：本次 `amortize --input
     --save-basis` 在提交前已写入的 `basis.json` 会保留；旧档迁移若已成功新建/更新
     `blocked-history.json` 也会保留（只清理迁移自身未提交的暂存）。撤错后用原命令重试
     可继续。若 intent replace 已发生但其目录 fsync 失败，见第 2 点（会有 pending）。
  2. **intent 已 replace、目标目录 fsync 失败**：会留下 `status=pending` 的 marker；本次无
     当期 run/out，原业务文件（包括前置依据/旧档迁移结果）不变。下次操作会识别并完成该
     事务，或撤错后重试成功清除。
  3. **intent 已持久化后的暂存/替换/目录 fsync 失败且回滚成功**：受控 exit2，回滚已替换的
     run/history，保留 pending 供重试；若回滚本身失败，写 `rollback-failed` 标记，后续
     fail-closed。只有本次实际需要的替换（run 与/或 history）及目录 fsync 全部成功才清除
     intent。
  4. **两文件已提交、仅清除 intent 的目录 fsync 单点失败**：run/history 已提交，marker 重建为
     pending，exit2；下次重试可成功清除，不产生撕裂。
  旧档迁移的 history 写入发生在读取既有 basis 之后、run 计算之前：其暂存/替换/目录 fsync
  失败受控 exit2，清理未提交暂存，不写 run/out，原 history 不变。
- 真实资料只允许在**授权环境**处理；真实资料不得进入 Git、公开包或公共夹具。

## 11. 边界与已知限制

- 仅直线法（`STRAIGHT_LINE`）；不支持双倍余额递减、年数总和、减值、税会差异、外币折算。
- 旧版 `efs/amortization-basis/v1` 依据即使缺少后加的 `accountRevisions` /
  `blockedRows` / `supersededRevisions` 仍可读取和续算（缺失字段按旧 `accounts`/空阻断/
  空归档推导）；新写入始终包含这些可选字段。
- 不支持提前终止/处置；如需提前结束，请以新的确认基线承接剩余账面价值（或另行处理），
  程序不自动冲销。
- 不自动入账、不正式记账、不关账、不申报；`posted` 恒为 `false`。
- 一个 state 根内按 `companyId/ledgerId` 严格隔离；跨账套不会互相覆盖。
- `basis.json` 版本号随批量模块升级；升级后仍可读取同结构旧依据（读取时严格校验）。
- 本模块不导入固定资产折旧计算；折旧与摊销是独立的专业模块，仅共用公共层。

## 12. 与旧单对象入口的关系

旧版 `run / verify / publish`（材料目录 + 快照存储）仍保留且行为不变，用于单对象、
带审计治理材料的严格流程；**普通批量摊销不要使用**。批量入口不读取 `review` /
`history` / 确认书，也不需要宿主构造任何治理材料。两者共用同一套直线法计算核。
