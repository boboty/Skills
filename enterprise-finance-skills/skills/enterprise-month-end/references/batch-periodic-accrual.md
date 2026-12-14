# 周期费用计提主路径：账套记忆、批量计提与建议凭证

本文件是宿主（人 / LLM / Agent）处理**周期性费用计提**的默认入口文档：首次导入、
新增/变更事项、每月批量计提与建议凭证，只读本文件即可完成；不需要阅读
`scripts/*.py` 源码，也不需要在宿主侧计算任何内部标识、摘要或期间编号。

本文件以 EFS-07 批量入口实现为准（`efs/periodic-accrual-basis/v1`）。旧版单事项
`run / verify / publish` 属于底层兼容能力，普通月度批量计提**不要使用**，见
`periodic_accrual.md`。

## 1. 两条主命令与默认路径

```sh
# 记住 / 增补 / 变更账套的周期费用依据（init / add / update / show）
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action init|add|update|show --state <state_root> \
    [--input <basis_or_delta.json>] [--company <id> --ledger <id>] [--out <out_dir>]

# 月度批量计提 + 建议凭证（读已保存记忆，或 --input 一次完成）
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period <YYYY-MM> --out <out_dir> \
    [--state <state_root>] [--company <id> --ledger <id>] \
    [--input <batch.json>] [--save-basis]
```

- **首次导入（唯一主路径，恰好 1 次业务调用）**：
  `accrue --period 2026-01 --input batch.json --save-basis --state <state_root> --out <out_dir>`。
  它同时保存该账套依据、计算当月各事项费用、输出建议凭证。
  **不要先 `basis init`**，也不要把首次导入拆成“basis + accrue”两步。
- **次月及以后（1 次调用，无重传）**：
  `accrue --period 2026-02 --state <state_root> --out <out_dir>`。
  **本模块仅一个已登记账套时**，`--company/--ledger` 可省略（程序自动定位）；**本模块有多个
  已登记账套时**必须再次给出 `--company --ledger`（其他模块或未登记账套不影响）。
- **已存账套的新增 / 变更**：`basis --action add|update --state ... --input delta.json`。
- **只建档不计算 / 分步排错（次级，不是首次主路径）**：`basis --action init` 仅保存依据。
- **一次性无状态试算**：`accrue --period ... --input batch.json --out ...`，不传
  `--state`，不保存依据、不产生跨月记忆。
- `--save-basis` 必须与 `--state` 同用；`--state` 必须显式给出。
- `accrue --input` 按**首次导入口径**解析：输入必须是完整批量文档（含 `policy` 与完整
  事项行），不是 `add/update` 增量；`--save-basis` 只用于首次记住，之后变更请用
  `basis --action add/update`。
- **不另复算、不核摘要**：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要；不读 `scripts/*.py` 源码。
- 退出码：`0` 表示已产出结果（含 `partial_blocked` / `blocked`，结果文件即交付物）；
  `2` 表示输入/状态校验失败，未产出结果。

## 2. 一份批量 JSON（同一份用于 basis 与 accrue --input）

```json
{
  "schemaVersion": "efs/periodic-accrual-basis/v1",
  "companyId": "demo-acme",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-01",
  "policy": {"scale": 2, "rounding": "HALF_UP"},
  "accounts": [
    {"code": "6602", "name": "管理费用"},
    {"code": "2241", "name": "其他应付款"}
  ],
  "items": [
    {
      "itemId": "rent-001",
      "itemName": "办公租金",
      "expenseScope": "虚构办公场地月度租金",
      "nature": "ACCRUAL",
      "startPeriod": "2026-01",
      "endPeriod": "2026-12",
      "frequency": "MONTHLY",
      "amountPerOccurrence": "1200.00",
      "expenseAccountCode": "6602",
      "accrualAccountCode": "2241",
      "reversalPolicy": "NONE"
    },
    {
      "itemId": "ins-001",
      "itemName": "保险费",
      "expenseScope": "虚构季度保险费",
      "nature": "ACCRUAL",
      "startPeriod": "2026-01",
      "endPeriod": "2026-12",
      "frequency": "QUARTERLY",
      "amountPerOccurrence": "900.00",
      "expenseAccountCode": "6602",
      "accrualAccountCode": "2241",
      "reversalPolicy": "MANUAL_ONLY"
    }
  ]
}
```

- 费用事项是**数组**：1 项即长度为 1 的数组；5 项仍是**一份** JSON。
- 公共信息（企业、账套、币种、政策、科目表）只写一次。
- 同一份 JSON 结构同时用于 `basis init/add/update` 与 `accrue --input`。
- `init` 必须提供 `policy`；`add/update` 可不提供，若提供必须与已存政策完全一致。
- 旧样例 `periodic_accrual-example/` 仍可用于单事项 `run/verify/publish`；
  批量示例见 `periodic-batch-example/`。

## 3. 字段

### 3.1 文档级

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 是 | 固定 `efs/periodic-accrual-basis/v1` |
| `companyId` / `ledgerId` | 是 | 单段标识，逐字比较；与 `--company/--ledger` 同时出现时必须一致 |
| `currency` | 是 | 三位大写币种 |
| `periodId` | 是 | **资料所属月份**（`YYYY-MM`） |
| `effectivePeriod` | add/update 必填（文档级或事项行级至少一处）；init 可省 | **依据生效期**（`YYYY-MM`）：该批事项依据从哪个月起参与计算。init 省略时，每个事项默认 = 其 `startPeriod` |
| `policy` | init 必填 | 公共政策 `{scale, rounding}`；只能由 init 建立，add/update 不得修改 |
| `accounts` | 否 | 可选常用科目表 `[{ "code": "6602", "name": "..." }]`；按 `code` 升序去重保存 |
| `items` | 是 | 费用事项数组，至少 1 项 |

### 3.2 公共政策 `policy`

- `scale`：金额小数位（整数，≥0）。金额字符串超过精度不会被静默截断，而是在计算时
  按 `scale` 与 `rounding` 量化，并在明细中披露 `rawAmount` 与 `roundingDelta`。
- `rounding`：`HALF_UP` | `HALF_EVEN`。

### 3.3 费用事项行

| 字段 | 必填 | 说明 |
|---|---|---|
| `itemId` | 是 | 稳定唯一键；同账套内唯一 |
| `itemName` | 否 | 显示名称，随版本生效；改名须 `update` 带 `effectivePeriod`，生效前历史期间保留旧名称（不改变金额） |
| `version` | 否 | 可选的来源/业务版本标签（非空字符串，如 `2026-01-v1`）；写入依据时保存为 `sourceVersion`，参与事实身份/幂等/冲突比较，但不参与金额计算；省略时沿用上一版本或为空 |
| `expenseScope` | 是（update 可省） | 显式费用范围（虚构用途描述） |
| `nature` | 是（update 可省） | 仅 `ACCRUAL`；`PAYMENT`、`AMORTIZATION` 明确阻断 |
| `startPeriod` / `endPeriod` | 是（update 可省） | 显式起止期间，闭区间 `YYYY-MM`；`endPeriod` 不得早于 `startPeriod` |
| `frequency` | 是（update 可省） | `MONTHLY` / `QUARTERLY` / `SEMIANNUAL` / `ANNUAL` |
| `amountPerOccurrence` | 是（update 可省） | 每次发生额，十进制字符串，须为正 |
| `expenseAccountCode` | 否 | 借方费用科目；缺失仍计算，凭证状态 `accounts_incomplete` |
| `accrualAccountCode` | 否 | 贷方计提负债科目；不得与费用科目相同（相同即阻断该事项） |
| `reversalPolicy` | 否 | `NONE`（默认）| `MANUAL_ONLY`；`AUTO_NEXT_PERIOD` 明确阻断，模块从不自动冲销 |
| `effectivePeriod` | 行级可选 | 覆盖文档级生效期（`add/update` 的逐事项生效期） |

互斥/拒绝：金额非正、缺失金额/期间/频率、`endPeriod < startPeriod`、`PAYMENT`/
`AMORTIZATION`、`AUTO_NEXT_PERIOD`、重复 `itemId` 均拒绝整份输入，不猜测、不静默补零。

## 4. 资料期、生效期与累计口径

| 名称 | 字段 | 含义 |
|---|---|---|
| 资料期 | `periodId` | 原表/报表所属月份 |
| 生效期 | `effectivePeriod` | 该批事项依据从哪个月起参与计算 |
| 事项起止 | `startPeriod` / `endPeriod` | 合同/条款的显式发生区间 |
| 发生期间 | 程序生成 | 从 `startPeriod` 起按频率步进到 `endPeriod` |
| 目标期间 | `--period` | 本次计算的自然月；可任意指定（含跨年、历史月份） |

- **init**：首个版本“描述事项的完整历史”，累计从 `startPeriod` 起按日程正向推算；
  `effectivePeriod` 省略时等于 `startPeriod`；即使显式给出晚于 `startPeriod` 的生效期，
  首个版本仍用于该事项从 `startPeriod` 起的历史推算，并在 `startPeriod` 另存一个历史
  版本。因此首次导入一个已开始数月的事项会得到截至当月的正确累计，不会把历史当成零；
  之后对生效期的同生效期修订只改生效期版本，`startPeriod` 到生效期之前的历史金额与累计
  不变。
- **add**：新事项从 `effectivePeriod` 起参与计提，**不回补**生效期之前的月份；在
  生效期之前计算时该事项列入 `notEffectiveItemIds` 并给出提示。
- **update**：`effectivePeriod` 必填（文档级或事项行级）。等于该事项最新版本生效期 →
  在同一生效期追加一个“后写生效”的修订（当前期起按新版本，旧事实保留用于原始 `add`
  重放识别）；晚于 → 追加新版本；早于 → 拒绝。任意目标期间 `P` 只使用
  `effectivePeriod ≤ P` 的最新版本，因此生效期之前的历史依据与重算结果不变。
  只有“与当前生效版本完全相同”的指令才是幂等重放；同一生效期显式改回某个更早版本的
  金额/条款是新的有效修订，会写入并生效（例如 1200 → 1500 → 再改回 1200）。
- **同生效期修订不得创造历史**：把 `startPeriod` 改早时，该修订生效期之前的月份保持
  原有结果（不因新日程追补），但该约束只保护生效期之前；生效期之后按下述新日程计算。
- **生效期起按新日程**：目标月 `P` 采用最新生效修订后，若该修订把 `startPeriod` 提前
  到生效期之后，则从 `P` 所在的有效日程正常计提；只保护生效期之前的历史月份，不会用
  首版 `startPeriod` 把此后月份继续截断。累计/次数按各期实际有效版本正向推算。
- **累计**按“各期实际有效版本”逐月求和：金额变更后，`cumulativeAccrued` 等于变更前
  各次发生额与变更后各次发生额之和，而不是“最新单次金额 × 次数”。
- `occurrencesDone` 是截至目标期间**实际发生**的计提次数（跨各有效版本正向推算，
  不会被新频率反推）；`remainingOccurrences` 是当前生效版本在目标期间之后的计划发生
  次数；`totalOccurrences = occurrencesDone + remainingOccurrences`。
  `accruedOccurrences` 与 `occurrencesDone` 同值，保留用于核对。
- `lastOccurrencePeriod` 是**实际已发生**的最后一期（跨版本）；`nextOccurrencePeriod`
  是当前生效版本在目标期间之后的下一期。换频率后两者口径不同是预期行为。
- 历史月份若因科目冲突（费用=计提）或金额量化到零而**未实际计提**，不计入
  `cumulativeAccrued` / `occurrencesDone`；明细给出 `excludedOccurrences` 与
  `excludedOccurrencePeriods`，并在 `warnings` 中提示。被阻断月份不因后续修复而被
  追认为已发生。
- 到期（`P > endPeriod`）后当期 `0`、状态 `expired`，累计冻结，绝不自动冲销。
- **状态与生效的关系**：已建档事项在 `startPeriod` 之前为 `not-started`（进入明细、
  当期 `0`）；`basis --action add` 的新事项在 `effectivePeriod` 之前不参与计算，列入
  `notEffectiveItemIds` 并给出提示；非发生月份为 `not-scheduled`；`endPeriod` 之后为
  `expired`。

## 5. add / update 与历史不静默变

- **init**：新建账套依据。已存在时仅允许完全一致的重放（幂等 `unchanged`），否则报错
  并列出新增/变更/移除的事项，改用 `add/update`。
- **add**：`itemId` 不得已存在。必须给全 `expenseScope`、`nature`、起止、频率与
  金额；相同事实重放幂等，同 id 事实冲突则阻断并列出冲突字段（如
  `amountPerOccurrence`），状态保持不变。`effectivePeriod` 必填（文档级或行级）。
- **update**：`itemId` 必须已存在，`effectivePeriod` 必填。
  - 只给需要变更的字段，其余沿用最新版本（如只改金额、只补科目）。
  - 必须提供 `effectivePeriod`（文档级或事项行级至少一处）；早于最新版本生效期、或两处
    都未提供，均拒绝。
  - `itemName` 也是版本化条款：改名须带 `effectivePeriod`，生效前历史期间仍显示旧名称；
    同 id 的 `add` 若只改名称，会作为事实冲突被拒绝并列出 `itemName`。
  - 同生效期修订“后写生效”：不会替换掉旧事实，因此字节相同的原始 `add` 在修订后
    仍重放为 `unchanged`；纯重放也不会把输入的 `accounts` 科目表写回覆盖已更新的科目名。
  - 科目可用 `null` 清空。
  - 变更后的累计按各期有效版本复算，旧版本记录保留在 `basis.json` 中，不被改写。

## 6. 记住业务事实（独立持久状态与跨会话定位）

```text
<state_root>/<companyDir>/<ledgerDir>/periodic-expense-accrual/
├── basis.json              # 政策、科目、按 effectivePeriod 版本化的事项依据（唯一真相源）
└── runs/<periodId>.json    # 月度结果查询存档，恒为未入账，绝不作下期累加底数
```

- `companyDir` / `ledgerDir` 是 identity 的**无碰撞目录编码**：全小写 ID 保持原样
  （旧路径兼容）；含大写字母的 ID 编码为 `~<lowerLenHex>-<lower>-<caseMaskHex>`。
  这样 `demo-acme` 与 `DEMO-ACME` 在大小写不敏感卷上也能各自拥有独立状态，而
  `basis.json` 内仍按字面 `companyId`/`ledgerId` 严格比较。`~` 不是合法 ID 字符，
  两个命名空间不会碰撞。
- 旧路径兼容：全小写状态沿用原路径；在大小写敏感卷上若已存在编码前的**字面**混合
  大小写目录且尚无编码目录，程序会继续沿用该字面目录（编码目录优先）。
- 大小写不敏感卷上，如果小写路径实际被另一个字面身份（如 `DEMO-ACME`）的旧布局占用，
  新小写身份（`demo-acme`）改用强制编码目录（`~<lenHex>-<lower>-0`），旧布局仍可读、
  原文件不被覆盖，两者可共存。
- 已存在的强制编码目录会被直接复用（即使旧字面邻居已移走）：显式/自动续算都定位到实际
  编码路径；重复的首次导入视为同一账套，不新建字面目录。ledger 目录同理。
- 目录选址优先**含有效依据**的路径：空的/仅含无效 `basis.json` 的备用编码目录不会遮蔽
  有效字面依据；同一身份存在多个有效路径时按固定优先级（字面主路径优先，其次编码）稳定
  选择，自动定位按身份去重。
- 选址按**完整 `(companyId, ledgerId)`** 匹配有效依据：同一公司下不同 ledger 位于不同
  字面/编码目录时，各自定位到自己的有效依据，不会因公司层优先级互相遮蔽；首导重放复用
  已有目标账套，不新建第二份。
- `.`、`..` 及其它不能安全作为单段路径的合法 ID 也会被编码（例如 `.` →
  `~1-.-0`），避免路径折叠；字面身份仍以 `basis.json` 内字段为准。
- 自动定位（不传 `--input`、且本模块仅一个已登记账套时，可省略 `--company/--ledger`；完整命令为 `--period --state ... --out`）会读取每个 `basis.json` 并核对其中字面身份；
  只有完整通过依据结构校验的文件才计入账套；非对象/缺字段/结构不合法的相邻依据会被
  跳过，不影响唯一有效账套的定位；显式指定账套时仍会给出可定位的校验错误。
- 自动定位以 `basis.json` 内的**字面身份**为准，不以目录名拼写为准：首导复用了大小写
  不同的空目录时，目录可能以另一拼写出现，但依据仍能被发现；本模块存在多个有效账套时稳定
  返回“需要选择”，不会无提示地返回另一账套。
- 自动定位只计入**可按支持布局寻址**的账套：候选依据必须能通过
  `(companyId, ledgerId)` 解析到同一物理依据；错放在任意层级、无法按身份选中的备份目录
  不计为可选账套（不会因其存在而阻断唯一活动账套的自动续算）。
- 候选依据同时执行与显式入口一致的**完整布局**守卫：逐级拒绝符号链接、越界与安装目录
  路径，并校验预期类型（账套/模块目录、`basis.json` 普通文件、`.basis.lock` 普通文件、
  `runs/` 目录；错类型返回 `EFS_PERIODIC_BATCH_STATE_LAYOUT`）。显式入口、`show` 与
  自动发现采用同一资格规则。
- `--state` 根路径本身及路径中任何**已存在的祖先**必须是目录（state 根已存在时必须为
  目录，不能是普通文件）；否则显式/自动 `accrue` 与 `basis show` 统一返回
  `EFS_PERIODIC_BATCH_STATE_LAYOUT /state`，不会退化为内部错误或“无依据”。
- 自动发现不因**单个月份归档文件**异常而静默排除账套：历史文件的问题只在真正访问该
  月份时由显式入口拒绝；因此仍可执行目标操作的账套会参与“需要选择”的判断，不会把
  现有选择错误地让给另一账套。
- state 根及派生目录除 realpath/前缀检查外，还按目录 inode（`samefile`）与安装目录
  祖先比较，安装目录的大小写别名同样拒绝。
- 旧版依据兼容：早期 `efs/periodic-accrual-basis/v1` 的修订可能没有 `sourceVersion`
  字段，读取时视为空；只读续算/show 不会改写旧文件。
- 旧点号布局兼容：r5 曾把 `ledgerId="."` 写到 `company/periodic-expense-accrual/basis.json`
  （少一层）。当该折叠依据字面身份匹配时，程序在原位只读识别并续算，不新建编码目录；
  新建的点号身份仍使用 `~1-.-0` 编码。
- 折叠依据也参与公司目录的占用检测：旧字面公司目录中的折叠身份会阻止新的大小写不同
  身份写入同一物理目录，新身份改用编码公司目录；旧折叠账套仍可显式读取，两个账套并存时
  自动定位要求显式指定 `--company/--ledger`。

- **状态根必须显式给出，且位于 Skill 安装目录之外**（程序会拒绝安装目录内的
  `--state`）。路径先 `realpath` 归一（解析符号链接与 `..`），同一目录的不同写法落到
  同一存储；文件内再次校验 `companyId`/`ledgerId`，跨账套绝对隔离。
- **跨会话定位**：同一 workspace 的新会话要复用**同一个** `--state`；**不重传 `--input`**，
  给 `--period --state --out` 即可续算（**本模块仅一个已登记账套时**自动定位）；本模块有多个
  已登记账套时，必须再给 `--company --ledger`。
- **不得写入安装目录**；状态根应使用 workspace 内已授权目录或用户指定目录。
- 写入采用同目录临时文件 + `fsync` + 原子替换，`fcntl` 排他锁串行化读改写；内容相同的
  重放不重写文件。
- 任意期间 `P` 都从版本化依据正向推算，`runs/` 只读。因此**重算同月幂等、绝不重复
  累加**；指定历史月份重算不会改变其他月份结果或当前依据。

## 7. 输出（实际文件与状态，勿杜撰字段）

`accrue --out` 写出：

| 文件 | 内容 |
|---|---|
| `periodic-batch-result.json` | 明细、汇总、建议凭证、阻断/未生效项；`schemaVersion=efs/periodic-accrual-batch-result/v1`，`moduleVersion=1.1.0`，`posted=false` |
| `summary.md` | 财务可直接阅读核对的月度摘要 |
| `details.csv` | 逐事项明细（便于表格核对） |
| `voucher.json` | **仅当**科目齐全且无阻断时输出 1 张 `efs/voucher/v1` 借贷平衡候选凭证（`status=candidate`）；借方分录按费用科目合计、贷方分录按计提负债科目合计，`voucherGroups` 才按 `(费用科目, 计提负债科目)` 科目对聚合；无候选时该文件不生成/被移除 |

结果对象主要字段：

| 字段 | 说明 |
|---|---|
| `status` | `computed` \| `partial_blocked` \| `blocked` |
| `voucherStatus` | `candidate` \| `accounts_incomplete` \| `no_accrual` \| `blocked` |
| `posted` | 恒 `false`（未入账） |
| `basisDigest` | 本期实际采用的依据摘要（程序生成，仅采用生效版本） |
| `details[]` | 逐事项明细：`itemId`、`sourceVersion`、`status`、`effectivePeriod`、`occurrencesDone`、`remainingOccurrences`、`periodAccrual`、`cumulativeAccrued`、`rawAmount`、`amount`、`roundingDelta`、`excludedOccurrences`、`excludedOccurrencePeriods`、`expenseAccountCode`、`accrualAccountCode`、`nextOccurrencePeriod` 等 |
| `blockedItems[]` / `notEffectiveItemIds[]` | 阻断事项与尚未生效事项 |
| `totals` | 本期计提合计、累计合计、按费用/计提科目汇总、各状态数量 |
| `candidateVouchers[]` | 建议凭证数组（`candidate` 时 1 张，否则为空） |
| `voucherTrace[]` / `voucherGroups[]` | 凭证的逐事项追溯；`voucherGroups` 按 `(费用科目, 计提负债科目)` 科目对聚合 |
| `missingAccounts[]` | 缺科目事项与缺失科目 |
| `warnings[]` | 阻断、未生效等提示 |

- 建议凭证 `status="candidate"`，摘要为专业中文（如 `2026-01 周期费用计提`）；
  **绝不**自动标记已入账，正式过账由外部财务系统完成。
- 独立 `voucher.json` 恒为未入账候选：公共 `efs/voucher/v1` schema 是冻结契约，不接受
  `posted` 等未知字段，因此该文件**不含** `posted` 字段；未入账由批量结果顶层
  `posted=false` 与凭证 `status=candidate` 共同明确表达，旧入口/旧凭证解析不受影响。
- **派生金额边界**：单笔输入受公共金额词法上限（2048 位有效数字）约束，但两个合法大额
  的合计可能多 1 位（如 2049 位）。批量汇总、明细、`voucherGroups` 仍按精确十进制输出，
  不会把合计再交给输入解析器而中断整批；此时凭证由程序直接构造为同版
  `efs/voucher/v1` 候选并做本地平衡/正额校验（`posted` 仍只在结果顶层）。注意：冻结的
  `efs_core` 运行时不接受超过输入词法上限的金额，外部若用该运行时 `parse_voucher`
  读取这种超大凭证会按其边界拒绝；需要该运行时解析时，应拆分/缩小到其支持范围。
- 存在阻断项时 `status=partial_blocked`（全阻断 `blocked`），汇总覆盖金额排除阻断项，
  且 `candidateVouchers=[]`（无局部凭证开关），不会产出残缺凭证。
- 科目缺失时 `status=computed`、`voucherStatus=accounts_incomplete`，先完成计算并提示
  待补科目；补齐后重算即出一致凭证。
- 本期无应计提费用（未开始、非发生月份、已到期等）时 `voucherStatus=no_accrual`，
  不生成凭证；到期后月份仍可连续查询且保持 0。
- 历史中存在被排除的未实际计提月份时，结果仍按**实际有效**月份计算累计与次数，
  并以 `EFS_PERIODIC_EXCLUDED_OCCURRENCES` 警告披露，避免把阻断月份误当作已完成。

`basis --out`（可选）：

| 命令 | 输出文件 |
|---|---|
| `basis --action init/add/update --out <dir>` | `basis-update-result.json`（`schemaVersion=efs/periodic-accrual-basis-summary/v1`、`action`、账套、`itemCount`、`changed`） |
| `basis --action show --out <dir>` | `basis-summary.json`（账套、政策、科目、`itemCount`、逐事项最新版本摘要，含 `accountsComplete`） |

## 8. 最小可运行流程

以下示例均已在真实批量入口上从无关 cwd 运行通过（企业/账套为虚构）。

### 8.1 首次导入（唯一主路径，1 次调用）

把 §2 的 JSON 保存为 `batch.json` 后：

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-01 --input batch.json --save-basis \
    --state <state_root> --out <out_dir>
# EFS-07 accrue: period=2026-01 status=computed voucher=candidate items=2 total=2100.00
```

这一次调用完成：记住该账套依据、计算 `2026-01` 各事项费用、输出建议凭证。
下月同账套**不重传 `--input`（不重新上传清单）**；给 `--period --state --out`（本模块仅一个
已登记账套时自动定位，多个时必须给 `--company --ledger`）。

### 8.2 次月续算（1 次调用）

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-02 --state <state_root> --out <out_dir>
# EFS-07 accrue: period=2026-02 status=computed voucher=candidate items=2 total=1200.00
```

`2026-02` 不是季度事项的发生月份，其明细 `status=not-scheduled`、当期 `0.00`、
累计仍为 `900.00`。

### 8.3 新增事项（add）

```json
{
  "schemaVersion": "efs/periodic-accrual-basis/v1",
  "companyId": "demo-acme",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-11",
  "effectivePeriod": "2026-12",
  "items": [
    {
      "itemId": "pkg-001",
      "itemName": "包装费",
      "expenseScope": "虚构年度包装费",
      "nature": "ACCRUAL",
      "startPeriod": "2026-12",
      "endPeriod": "2027-06",
      "frequency": "MONTHLY",
      "amountPerOccurrence": "300.00",
      "expenseAccountCode": "6602",
      "accrualAccountCode": "2241"
    }
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action add --state <state_root> --input add.json
```

`2026-11` 计算时该事项列入 `notEffectiveItemIds`（不参与计提）；`2026-12` 起正常计提。
同一份 `add.json` 重放幂等；同 id 不同事实会阻断并列出冲突字段。

### 8.4 变更：金额/条款（update）

```json
{
  "schemaVersion": "efs/periodic-accrual-basis/v1",
  "companyId": "demo-acme",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-03",
  "effectivePeriod": "2026-04",
  "items": [
    {"itemId": "rent-001", "amountPerOccurrence": "1500.00"}
  ]
}
```

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action update --state <state_root> --input update.json
```

`2026-03` 及以前仍按 `1200.00` 计算；`2026-04` 起按 `1500.00`。计算 `2026-05` 时
累计为 `3 × 1200 + 2 × 1500 = 6600.00`。不带 `effectivePeriod` 或早于最新版本生效期
会被拒绝，旧版本记录保留。

### 8.5 查看已记依据（show）

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action show --state <state_root>
# EFS-07 basis show: company=demo-acme ledger=ledger-001 items=2
#   rent-001 办公租金 effective=2026-04 start=2026-01 end=2026-12 MONTHLY amount=1500.00 accounts=complete
```

### 8.6 到期与不适用期间

沿用 §8.1/§8.3 的例子（`rent-001`、`ins-001` 至 `2026-12`，`pkg-001` 至 `2027-06`），
全部到期后仍可连续查询：

```sh
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2027-07 --state <state_root> --out <out_dir>
# EFS-07 accrue: period=2027-07 status=computed voucher=no_accrual items=3 total=0.00
```

该期间三个事项均为 `expired`、当期 `0.00`、累计冻结，`voucherStatus=no_accrual`，
`candidateVouchers=[]` 且不生成 `voucher.json`；状态与计划字段（`remainingOccurrences=0`、
`nextOccurrencePeriod=null`）自洽。

## 9. 边界与已知限制

- 只计算 `ACCRUAL`；付款、摊销是不同业务事实，明确拒绝。
- `AUTO_NEXT_PERIOD` 明确拒绝；模块从不自动冲销、红冲或生成调整凭证。
- 不登账、不关账、不付款、不申报；候选凭证恒为 `candidate`。
- 不推断合同条款、不猜测缺失金额/期间/科目；缺必需金额或期间直接拒绝。
- 不实现合同管理、应付账款、支付系统或跨期特殊费用框架。
- 到期后不自动冲销；历史累计按版本化依据复算，不读取 `runs/` 作为下期底数。
- 真实资料只允许在授权环境处理；真实资料不得进入 Git、公开包或公共夹具。

## 10. 宿主硬约束

- 直接按**原始资料**提取事实，构造**一份**批量 JSON，**一次**调用完成计算与建议凭证；
  不拆成逐事项多次调用。
- **首次清单只发 1 次** `accrue --input ... --save-basis --state ...`；不先
  `basis init`、不拆成两次调用。
- **次月只发 1 次** `accrue --state --company --ledger --period --out`（本模块仅一个已登记
  账套时可省账套参数），不重传 `--input`；已存账套的新增/变更用
  `basis --action add|update`。
- 直接引用程序输出；**不另写脚本复算金额、不 `shasum`/`sha256sum`/`hashlib` 核对摘要**。
- 只使用本文件与 `periodic_accrual.md` 记录的字段；内部标识、`businessId`、
  `basisDigest`、`accruedOccurrences` 等由程序生成，宿主**不读源码、不手算**。
- 不伪造 `review.json`、`history.json`、`opening-confirmation.json` 等治理材料；普通
  月度批量计提不进入审计治理流，也不需要这些文件。
- 不猜合同起止、金额、频率、科目；缺失时向用户确认。
- 已提供的事实直接采用，空白**不等于**零；只有确实缺失的关键金额/期间/政策才集中追问。
