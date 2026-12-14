# 损益结转主路径：账套分类记忆、一次批量结转与建议凭证

本文件是宿主（人 / LLM / Agent）在**损益结转**上的默认入口文档：首次结转、每月续算、
分类映射维护与建议凭证，只读本文件即可完成；不需要阅读 `scripts/*.py` 源码，也不需要在
宿主侧计算任何内部标识、摘要或治理材料。

本文件描述的是 EFS-R08 批量产品路径（`close` / `basis` 子命令）。旧版审计治理路径
（`--evaluate` / `--bundle` / `--example`，逐科目候选凭证）保持完全兼容，普通月度结转
**不要使用**；见 `../SKILL.md` 第 6 节。

## 1. 两条主命令与默认路径

```sh
# 记住 / 变更 / 查看账套分类依据（init / update / show）
python3 -I -B -S <skill>/scripts/profit_close.py basis \
    --action init|update|show --state <state_root> \
    [--input <json>] [--company <id> --ledger <id>] [--out <out_dir>]

# 月度损益结转 + 建议凭证（读取已保存分类，或首次 --input 一次完成）
python3 -I -B -S <skill>/scripts/profit_close.py close \
    --period <YYYY-MM> --out <out_dir> \
    [--state <state_root>] [--company <id> --ledger <id>] \
    [--input <trial-balance.json>] [--save-basis]
```

- **首次结转（唯一主路径，恰好 1 次业务调用）**：
  `close --period 2026-12 --input tb.json --save-basis --state <state_root> --out <out_dir>`。
  这一次调用同时保存该账套的科目分类与本年利润科目、计算本期结转、输出建议凭证。
  **不要先 `basis init`**，也不要把首次导入拆成两步。
- **次月及以后（1 次调用，无重传分类）**：
  `close --period 2027-01 --state ... --company ... --ledger ... --input tb-2027-01.json --out ...`
  直接读取该账套已保存的分类依据；本期余额表仍然必须提供。
- **一次性无状态试算**：`close --period ... --input tb.json --out ...`，不传 `--state`，
  不保存依据、不产生跨月记忆；分类必须写在本期输入里。
- `--save-basis` 必须与 `--state` 同用。
- **没有本期余额表就不计算**：只给 `--state` 和 `--period` 会被拒绝；程序**绝不**用上一期
  余额代替本期余额。
- 退出码：`0` 表示已产出结果文件（含 `status=blocked`，结果文件即交付物）；
  `2` 表示输入/状态校验失败，未产出结果。

> 分类参考 `references/profit_close_classification.json` 已同步到 r2（与批量样例科目一致），
> 旧 `--bundle/--evaluate/--example` 仍可使用原样例。

## 2. 一份批量 JSON

首次结转用同一份 JSON 同时完成“保存分类”和“计算结转”，因此它包含账套身份、期间、
政策、科目（含类别）与余额：

```json
{
  "schemaVersion": "efs/profit-close-batch/v1",
  "companyId": "demo-pc-01",
  "ledgerId": "ledger-pc-001",
  "currency": "CNY",
  "periodId": "2026-12",
  "policy": {"scale": 2, "rounding": "HALF_UP"},
  "profitAccountCode": "4103",
  "accounts": [
    {"code": "1001", "name": "库存现金", "category": "balanceSheet"},
    {"code": "4103", "name": "本年利润", "category": "balanceSheet"},
    {"code": "6001", "name": "主营业务收入", "category": "revenue", "abnormalDirection": "mirror"},
    {"code": "6401", "name": "主营业务成本", "category": "expense", "abnormalDirection": "block"}
  ],
  "balances": [
    {"accountCode": "1001", "side": "debit", "amount": "1000.00"},
    {"accountCode": "4103", "side": "credit", "amount": "300.00"},
    {"accountCode": "6001", "side": "credit", "amount": "1000.00"},
    {"accountCode": "6401", "side": "debit", "amount": "300.00"}
  ]
}
```

- **余额表是数组**：1 个科目即长度为 1 的数组；整张标准余额表仍是一份 JSON。
- **首次输入保留原始工作簿形态**：宿主直接按原表行提取为 `balances[]`；公司、账套、币种、
  政策、本年利润科目只写一次。
- 次月续算只需 `balances[]`（+ 身份/期间）；分类从 `--state` 读取。
- **首次/无状态同样要求覆盖已知损益科目**：`accounts[]` 中明确标为 `revenue`/`expense`
  的科目必须在本期 `balances[]` 出现（本期无发生额就写一行 `0.00`）；整行缺失即结构化阻断，
  不会因为“还没保存依据”而放过。
- 顺序不敏感：`accounts[]` 与 `balances[]` 由程序自动排序归一并去重；重复科目会拒绝。
- 金额是**十进制字符串**，小数位可以少于 `scale`（程序补零）；**小数位多于 `scale`
  （含末尾 0，如 `scale=2` 时的 `1000.000`）一律阻断**，不做静默四舍五入。

示例文件见 `profit-close-batch-example/`：
`trial-balance-2026-12.json`（首次）、`trial-balance-2027-01.json`（次月，仅余额）、
`basis-update-2027-01.json`（分类变更）。

## 3. 字段

### 3.1 文档级

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 是 | 固定 `efs/profit-close-batch/v1` |
| `companyId` / `ledgerId` | 是 | 单段标识；与 `--company/--ledger` 同时出现时必须一致 |
| `currency` | 是 | 三位大写币种 |
| `periodId` | 是 | **本期**所属月份 `YYYY-MM` |
| `policy` | 首次/无状态必填 | `scale`（整数）、`rounding`（`HALF_UP`/`HALF_EVEN`）；已有 state 时可省略，程序使用已保存政策 |
| `profitAccountCode` | 首次必填 | 本年利润科目编码（如 `4103`）；已有 state 时可省略 |
| `accounts` | 首次必填 | 可选科目表（含类别），见 3.2；已有 state 时用于一致性核对，并可为尚未保存的新科目补充**本次**类别（不自动持久化，需 `basis update` 才跨期复用） |
| `balances` | 是 | 本期科目余额表，至少 1 行，见 3.3 |
| `accountsComplete` | 否 | 默认 `true`。明确声明本期余额表**不完整**（可能遗漏损益科目）时写 `false`，程序会阻断并列明疑似遗漏科目；即使不写这一项，**已保存或本次 `accounts[]` 明确分类的收入/费用科目在本期余额表缺行时也会自动阻断** |
| `periodStatus` | 否 | `open`（默认）\| `closed`；`closed` 时阻断 |
| `effectivePeriod` | 否 | 分类依据生效期（仅 `basis` 命令使用）。`close` 只接受**等于本期**的值；给出未来/其他期间会在入口拒绝（与续期 `BASIS_NOT_EFFECTIVE` 一致），避免首次使用未生效依据后重放失败 |

### 3.2 科目 `accounts[]`

| 字段 | 必填 | 说明 |
|---|---|---|
| `code` | 是 | 科目编码 |
| `name` | 否 | 仅显示 |
| `enabled` | 否 | 默认 `true`；`false` 且本期有余额时阻断 |
| `postable` | 否 | 默认 `true`；`false` 且本期有余额时阻断 |
| `category` | 首次必填 | `revenue`（收入）\| `expense`（费用）\| `balanceSheet`（资产负债表科目） |
| `classification` | — | `category` 的别名，二者只能给一个且一致 |
| `normalDirection` | 否 | 正常余额方向；省略时按类别（收入 `credit`、费用 `debit`）；给错即阻断 |
| `abnormalDirection` | 否 | 异常余额处置：`mirror`（镜像结转）\| `block`（阻断）；**省略 = 未定义，异常时阻断** |

- 资产负债表科目（含本年利润科目本身）无需逐项写方向，写 `category=balanceSheet` 即可；
  它们不参与结转，也不必逐项人工分类——可靠类别或已保存映射即可。
- 本年利润科目**必须实际存在于显式 `accounts[]`/科目配置**，且启用、可记账、类别为
  `balanceSheet`。缺失或非法（不存在/停用/不可记账/被标成损益）时拒绝或阻断，**不会**按
  `profitAccountCode` 补造新编码，也不会写依据；**余额行类别不能替代**这一显式配置。
  `basis init/update`、`close --save-basis` 等所有写依据入口都先做同一校验，且依据中记录
  每个科目的来源：只有显式 chart 行（`source=explicit`）可作为本年利润科目，余额行推定
  （`source=balanceRow`）只能作一般分类，不能通过 `basis update` 改映射升格为利润科目。
  旧版本依据缺少 `source` 时视为 `legacy`：**不得**新选为利润科目；但若它原本就是已保存的
  利润科目，则允许继续用于新月份计算，读取/重写时保持原表示不变（不改变依据摘要与归档身份）。
- 科目类别**不按编码前缀猜测**。

### 3.3 余额 `balances[]`

| 字段 | 必填 | 说明 |
|---|---|---|
| `accountCode` | 是 | 科目编码 |
| `side` | 是 | `debit` \| `credit` |
| `amount` | 是 | 十进制金额字符串，非负；小数位**严格 ≤** `policy.scale`（末尾 0 也计入，`1000.000` 在 `scale=2` 下阻断） |
| `category` | 否 | 当科目表未提供时，可在此直接给出可靠类别；与已保存分类或 `accounts[]` 冲突即阻断 |
| `classification` | — | `category` 的别名 |

- 输入余额表**必须借贷精确平衡**，否则阻断。
- 零余额行可以保留；程序不生成零额分录或空凭证。

## 4. 分类识别与业务记忆（必须满足）

分类来源优先级：

1. 已保存分类映射 / 规则（`--state` 下 `basis.json` 中 `effectivePeriod ≤ 本期` 的最新版本）；
2. 输入中可靠的科目类别（`accounts[].category` 或 `balances[].category`）；
3. 本年利润科目映射（只用于确定对方科目，不把其他科目猜成损益）。

规则：

- **不得仅凭科目编码前缀猜测类别。**
- **不得把未分类科目一律认定为非损益科目。** 任何**非零余额**科目若无法可靠确定类别，
  必须列出并阻断，不生成看似完整的结转凭证。
- **已知收入/费用科目在本期余额表缺行时自动阻断**（无需显式 `accountsComplete=false`）：
  - 使用 `--state` 时，**已保存分类 + 本次 `accounts[]` 明确分类 + 余额行可靠分类**中的
    revenue/expense 科目（续期新增的已分类科目同样要检查）；
  - 首次或无状态试算时，**本次 `accounts[]` 中明确标为 revenue/expense 的科目**。
  缺行指整行不存在，`0.00` 的零余额行仍算“已列示”。显式 `accountsComplete=false` 同样阻断。
- **余额行 `category` 与已保存/已确定分类冲突时阻断**（例如已存 `revenue` 的科目在
  `balances[]` 行写成 `balanceSheet`），列出冲突科目，不按旧类别继续结转。
- **非零余额的资产负债表科目**若停用、不可记账或不在已知科目表中，也按异常阻断，
  不能因为“不参与结转”就先跳过检查再出凭证。
- **图表行与余额行的可靠标记合并**：若类别取自 `balances[].category`，`accounts[]` 中同一
  科目行给出的 `enabled`/`postable`/`name` 仍会保留（不会被默认值覆盖），因此显式停用/
  不可记账会照常阻断。
- **阻断不产生部分依据**：首次 `--save-basis` 只有在结果成功（`computed`）时才保存完整的
  `basis.json`；被阻断的尝试不写依据。修正输入后用同一条首次命令重跑即可成功，不会报
  `PROFIT_CLOSE_BASIS_CONFLICT`。
- **未分类零余额 chart 科目**（如仅列示但 `0.00`、无类别）不进入依据映射；首次成功后，
  同一输入的 `--save-basis` 重放保持幂等成功，不会因“该 chart 行不在依据中”而冲突。
- **诊断定位**：阻断项同时给出宿主原始行号（`/document/balances/<原始下标>` 或
  `/document/accounts/<原始下标>`）和科目代码（`blockingIssues[].accountCode`，摘要中亦
  显示），即使 `balances[]`/`accounts[]` 乱序也不会指向别的科目。
- 全部科目都无法分类时，输出**结构化阻断结果**（`status=blocked`、
  `voucherStatus=classification_incomplete`、`unclassifiedAccounts[]` 列科目名单、
  `candidateVouchers=[]`），而不是只在入口报一个通用错误。
- 分类依据可持久化，但**余额绝不复用**：`basis.json` 只保存科目、类别、方向和本年利润
  科目映射，不保存任何上期余额；每期结转都要求本期余额表。
- 分类/规则变更必须带明确生效期（`basis --action update --input ...`，`effectivePeriod`
  必填）；生效期之前的历史结果与依据不被改写。同一生效期在已有归档结果后不可**改写内容**；
  但**完全相同的重放是幂等的**（成功且 `unchanged`）。

## 5. 结转方向与金额

- 收入类正常贷方余额：**借记收入科目、贷记本年利润**。
- 费用类正常借方余额：**借记本年利润、贷记费用科目**。
- 金额按 `policy.scale` 精确；逐科目明细、汇总、凭证金额与借贷合计必须一致。
- 金额小数位严格不超过 `policy.scale`（含末尾 0）；高 `scale`（如 30）使用与
  `efs_core` 一致的精确 Decimal 上下文计算与汇总，不会因进程默认精度产生精度错误。
  收入/费用两侧同时带有效末位时，`profitNetChange` 按精确差计算（例如两脚各加 `1e-30`
  会精确抵消，不会残留 `1e-30`）。
- 异常方向按 `abnormalDirection`：`mirror` 镜像结转（并在 `warnings` 披露）、
  `block` 阻断；未定义处置一律阻断。
- 只允许 `revenue` / `expense` 科目参与结转；`balanceSheet` 科目（含本年利润科目本身）
  排除。
- 计算核与旧审计路径共用同一实现（`profit_close.compute_closing`），不存在第二套算法。

## 6. 凭证合理汇总

- 不再默认每个损益科目一张凭证。批量路径按方向/类别汇总：
  **收入类最多 1 张、费用类最多 1 张**，每张凭证包含该类别各损益科目的明细分录与本年利润
  对方分录，借贷精确平衡。
- 某类别本期无发生额则不生成该类别凭证；不生成零额分录或空凭证。
- 批量建议凭证使用**批量契约** `efs/profit-close-batch-voucher/v1`（**不是**
  `efs/voucher/v1`）。字段：`schemaVersion`、`status="candidate"`、`posted=false`、
  `companyId`、`ledgerId`、`periodId`、`date`、`currency`、`module`、`sourceSystem`、
  `sourceId`、`businessId`、`executionId`、`slot`、`voucherId`、`summary`、`entries`
  （每项 `accountCode`/`side`/`amount`，借贷精确平衡）。结果 `candidateVouchers[]` 与独立
  `voucher(s).json` 都是该批量对象；**不要**把它直接交给只接受冻结 `efs/voucher/v1` 的
  旧消费者/解析器。旧 `--evaluate/--bundle/--example` 仍输出冻结 v1 逐科目凭证。
- 程序不执行正式结账、不过账、不修改余额。
- 旧 `--evaluate/--bundle/--example` 路径仍按原行为输出**逐科目**候选凭证，保持兼容。

## 7. 输出（实际文件与字段）

`close --out <dir>` 写出：

| 文件 | 内容 |
|---|---|
| `profit-close-batch-result.json` | 明细、汇总、建议凭证、阻断项、分类披露 |
| `summary.md` | 财务可直接阅读核对的中文摘要 |
| `details.csv` | 逐科目明细（表格核对） |
| `voucher.json` | **仅当**恰好 1 张候选凭证时输出该批量凭证对象（`schemaVersion=efs/profit-close-batch-voucher/v1`，含 `posted=false`） |
| `vouchers.json` | 当有 2 张候选凭证时输出批量凭证数组（内容与 `candidateVouchers` 一致，每张含 `posted=false`） |

阻断时 `candidateVouchers=[]`，且不写 `voucher.json` / `vouchers.json`（旧的会被移除）。

### 7.1 输出路径归属与旧文件

- 一个 `--out` 目录只属于一个 `(companyId, ledgerId, periodId, currency)` 四元组。若目录中
  已有**其他账套、期间或币种**的结果，程序拒绝（`PROFIT_CLOSE_OUTPUT_OWNERSHIP`，退出 2），
  **不覆盖**别人的文件；请为每个账套/期间/币种使用独立的 `--out`。只有四元组全部相同才允许
  重跑覆盖（结果确定、幂等）；同账套同期间但币种不同（**异币种**，如 CNY→USD）同样拒绝。
- **旧归属标记例外**：旧版 owner 可能没有 `currency` 字段。程序仅在这些情况下继续：
  owner 所在目录尚无任何产物（可重新认领）；或存在**同币种且身份完整**的已有 result 可验证。
  若 owner 缺币种、无 result 可验证、目录内却已有结果/凭证/摘要等产物，则拒绝，绝不把缺失
  币种当作通配。
- **并发/原子占位**：目录归属不只看已有结果。程序在目录内用原子方式创建
  `.profit-close-output-owner.json` 归属标记（硬链接或独占创建），只有占位成功者继续；
  两个账套/期间并发指向同一新目录时，失败者在写盘前即被拒绝，不会互相覆盖。该标记文件是
  内部元数据，宿主无需读取；不要删除或改写它。
- **同归属也串行发布**：即使账套与期间相同，程序也会用 `.profit-close-output.lock`
  串行化整个“计算 + 结果/凭证/清理”发布过程；最终 `profit-close-batch-result.json` 与
  `voucher.json`/`vouchers.json` 始终成对一致（不会出现 blocked 结果配旧凭证）。
- **发布事务化/可回滚**：发布前先对 **输出与 state 目标**（basis、`runs/<periodId>.json`）
  及其父路径做可替换性预检（同名目录、父路径为普通文件、不可写、FIFO/套接字等特殊文件、
  不可替换/仅追加（`UF_IMMUTABLE`/`UF_APPEND`/系统标志）属性，父目录同样检查），并把锁
  路径类型（缺失或普通文件，非目录/符号链接）与现有锁文件的**可写打开**一并预检；之后才把
  整套结果/摘要/CSV/凭证写入临时文件并逐个原子替换；首次 `basis` 与
  归档**只在输出成功提交后**写入。任一写入/替换/清理失败时，按**完整布局**（内容、文件类型、
  符号链接目标、权限、文件标志、扩展属性与 ACL，含**符号链接自身的多条目/多权限 ACL 与
  flags**，含多 ACE 的原始顺序与 `file_inherit`/`directory_inherit` 等继承标志，
  恢复后校验完整 ACL 文本一致）**只回滚
  实际被替换的路径**；无法恢复的
  特殊目标不会被删除，恢复失败或临时文件清理失败都会准确报告 `EFS_IO_ERROR`（不会谎称已完整
  回滚；已成功 `rename` 的临时文件不视为残留，仅报告真实存在且未清理的临时路径），绝不出现“新 blocked 结果 + 旧凭证”或半提交依据/归档，也不会把未替换的归档/依据
  无谓地重写。
- **精度与缺行**：超政策 scale 的余额按原行位置报告，诊断含 `accountCode` 与原输入行号；
  “缺行”仅指原始余额表中整行不存在，不因精度被过滤而误报该科目漏列。
- **全部可能拒绝的计算先于写盘**：输入、state 根、依据/政策，以及结转向量与聚合金额等
  所有可能抛错的校验/计算都在锁定、占位或发布之前完成；任何退出 2（含 `EFS_AMOUNT_RANGE`
  等发布前聚合拒绝）都不会在 `--out`/`--state` 创建目录、锁、归属占位或结果文件。把同一
  路径同时用作 `--state` 与 `--out` 而被拒时同样不留下任何文件；`basis --action init/update`
  也先完成全部构建/校验（含生效期间格式）再取 state 锁，非法利润科目/生效期等拒绝不留
  state 目录或 `.lock`。
- **归档身份**：覆盖既有 `runs/<periodId>.json` 前校验其为 JSON 对象且 `companyId`/
  `ledgerId`/`periodId`/`currency` 与当前账套**精确一致**；缺失或 `null` 的币种不是通配符，
  一律视为无法验证身份并拒绝。非对象/非法 JSON 或身份不符都以受控 `EFS_IO_ERROR`/
  `PROFIT_CLOSE_STATE_IDENTITY` 拒绝；解析异常（含深层嵌套 `RecursionError`）也统一转为受控
  `EFS_IO_ERROR`，绝不覆盖或 traceback。
- **state 目标同样预检**：归档/首次依据目标为目录、特殊文件、父路径为文件、不可替换或不可写
  时，在创建任何锁或 `--out` 目录之前拒绝；`basis --out`（`basis-update-result.json` /
  `basis-summary.json`）也先预检并在写入失败时回滚已提交的 state，受控返回 `EFS_IO_ERROR`
  而非 traceback。
- **物理落点校验**：state 根以及由它派生的 company/ledger/module 目录、锁、basis、runs、
  归档与 `--out` 目标，都按真实路径（`realpath`/祖先解析）**逐级**检查：每一级必须仍在
  本账套目录/本 state root 内、不得通过符号链接跳到他账套或 Skill 安装目录；跨账套的
  `runs` 链接、company 指入安装后再由 ledger 指回外部等“中间一级”绕行都会被拒绝且无写入。
  大小写按**物理身份**判断：仅当不同拼写解析到同一 inode/dev（`samefile` 为真）时才视为
  身份冲突并拒绝；大小写敏感卷上物理独立、仅拼写不同的两个账套都可正常读写。安装目录判断
  使用 `realpath` 前缀与逐级 `samefile`(inode/dev)，不做盲目的字符串大小写折叠拒绝。
  不能只校验 `--state` 根字符串。
- **输出身份**：owner（含旧格式）与已有结果的身份按
  companyId/ledgerId/periodId/**currency** 四元组校验；缺失/`null` 币种的旧 owner 仅在目录为空
  或存在同币种完整 result 时继续，否则在已有产物时受控拒绝，绝不当作通配。无 state 的
  一次性试算也校验已有结果币种，不同币种不会覆盖原输出，受控 `PROFIT_CLOSE_OUTPUT_OWNERSHIP`。
- **Unicode**：输入的所有字符串必须是合法 Unicode 标量；孤立 surrogate 等编码非法值在计算/
  哈希/发布前受控拒绝（`EFS_JSON_ENCODING`），无 traceback、无副作用。
- **只读预检不创建文件**：对已有结果或“仅归属标记”的目录只做只读归属检查；其他账套被拒
  时不会额外创建锁，旧布局也不会因检查而补写锁。owner/结果路径是目录或 `[]` 等非对象内容时
  返回清晰的 `PROFIT_CLOSE_OUTPUT_OWNERSHIP` 拒绝，而不是崩溃或补写锁。
- **锁协议**：state/output 锁文件持久存在、不 unlink。优先使用 Python `fcntl.flock`；
  没有 `fcntl` 模块时通过 `ctypes` 调用同一内核 `flock`（Windows 使用 `msvcrt.locking`）。
  内核在进程退出/被 kill 时自动释放，**不存在用户态的陈旧恢复空窗**，也不存在移走他人活锁的
  代码路径；若平台既无 `fcntl` 也无等价内核建议锁，则直接以 `EFS_IO_ERROR` 拒绝而不是使用
  不安全的用户态回退。锁路径必须缺失或为普通文件；目录、符号链接或不可写标志会在取任何锁
  之前被拒绝。
- **CLI 入口拒绝**（退出 2，例如缺本期余额表、身份不一致、输出归属冲突）时，程序**不在
  `--out` 写任何文件**，旧文件保持原样；同时在 stderr 输出
  `EFS_PROFIT_CLOSE_STALE_OUTPUT ...`，宿主**不得**把该目录里的旧结果/凭证当成本期结果。
- **结构化阻断**（退出 0、`status=blocked`）会重写 `profit-close-batch-result.json` /
  `summary.md` / `details.csv`，并**移除**旧的 `voucher.json` / `vouchers.json`，
  避免残留上一期的凭证被误用。

结果对象主要字段：

| 字段 | 说明 |
|---|---|
| `schemaVersion` | `efs/profit-close-batch-result/v1` |
| `module` / `moduleVersion` | `profit-close` / 批量模块版本 |
| `status` | `computed` \| `partial_blocked` \| `blocked`（批量路径目前只产生 `computed` / `blocked`） |
| `voucherStatus` | `candidate` \| `no_profit_accounts` \| `classification_incomplete` \| `blocked` |
| `posted` | 恒 `false` |
| `basis` | `source`（`state`/`input`）、`persisted`、`effectivePeriod`、`revision`、`digest` |
| `details[]` | 逐科目：`accountCode`、`accountName`、`classification`、`normalDirection`、`balanceSide`、`balanceAmount`、`abnormal`、`abnormalDirection`、`closingEntrySide`、`profitEntrySide`、`closingAmount`、`resultingBalance`、`status` |
| `totals` | `revenueTotal`、`expenseTotal`、`profitNetChange`（贷方为正）、`totalDebit`、`totalCredit`、`balanced`、`accountCount` |
| `trialBalance` | `digest`、`suppliedRows`、`debitTotal`、`creditTotal`、`balanced` |
| `unclassifiedAccounts[]` | 无法分类/需确认/疑似遗漏科目与原因 |
| `blockingIssues[]` | 阻断项（`code`/`path`/`message`/可选 `accountCode`；`path` 保留宿主原始行号） |
| `warnings[]` | 非阻断提示（如异常方向镜像结转、无发生额） |
| `candidateVouchers[]` | 批量建议凭证数组（`schemaVersion=efs/profit-close-batch-voucher/v1`，每张含 `posted=false`） |
| `counts` | 余额行数、非零行数、结转科目数、凭证数等 |

`basis --out`（可选）：

| 命令 | 输出文件 |
|---|---|
| `basis --action init/update --out <dir>` | `basis-update-result.json`（动作、生效期、版本、科目数、是否变化） |
| `basis --action show --out <dir>` | `basis-summary.json`（版本列表、最新分类、本年利润科目、政策） |

## 8. 业务记忆（独立持久状态与跨会话定位）

```text
<state_root>/<companyId>/<ledgerId>/profit-close/
├── basis.json              # 分类、方向、本年利润科目的版本数组（唯一依据来源）
└── runs/<periodId>.json    # 本期结果归档；恒为未入账，绝不作下期余额或累加底数
```

- **状态根必须显式给出，且位于 Skill 安装目录之外**（程序拒绝安装目录内的 `--state`）。
  路径先 `realpath` 归一；文件内再次校验 `companyId`/`ledgerId`/`currency`，跨账套严格隔离。
- **跨会话定位**：同一 workspace 的新会话复用**同一个** `--state`、`--company`、`--ledger`；
  把该持久路径记录在 workspace 的授权配置/说明中，或由用户明确指定。
- 写入采用同目录临时文件 + `fsync` + 原子替换，`fcntl` 排他锁串行化读改写；内容相同的
  重放不重写文件。
- `runs/` 只读：重复计算同月结果幂等一致；下期只读 `basis.json`，不读上期余额。

## 9. `basis` 版本语义

- `init`：新建账套依据；必须带 `policy`、`profitAccountCode` 与带类别的 `accounts`。
  已存在时仅允许完全一致的重放（幂等 `unchanged`），否则报错并改用 `update`。
- `update`：`effectivePeriod` 必填，不得早于最新版本。
  - 大于最新生效期 → **该生效期或之后任一月份已有归档结果时拒绝**（追加/追溯版本会改变这些
    月份选用的版本）；只有完全没有相关归档时才追加新版本；
  - 等于最新生效期且内容**完全相同** → 幂等成功（`unchanged`），即使该生效月已有归档结果；
  - 等于最新生效期但内容不同 → **该生效期或之后任一月份已有归档结果时拒绝**（后续月份同样
    使用该版本，原地替换会改写它们的归档）；只有完全没有相关归档时才原地替换该版本。
  - `accounts` 是**增量**：给出的科目覆盖/新增，未给出的沿用上一版本；`category` 可省略
    （仅改启停/方向）；**省略 `category` 只给 `abnormalDirection` 的规则变更会真正保存并
    自 `effectivePeriod` 起生效**（不是被丢弃）。
  - `policy` / `profitAccountCode` 省略时沿用上一版本。
- 任意目标期间 `P` 只使用 `effectivePeriod ≤ P` 的最新版本，因此 `P < effectivePeriod`
  的历史依据与结果不变。

## 10. 最小可运行流程

以下命令均可在**任意 cwd** 执行（企业/账套为虚构）。示例输入使用安装目录中的绝对路径，
请先按自己的安装位置设置变量（下例假定 Skill 根为 `$SKILL_DIR`）：

```sh
SKILL_DIR=/path/to/enterprise-month-end          # 含 scripts/ 与 references/
EXAMPLES="$SKILL_DIR/references/profit-close-batch-example"
STATE_ROOT=/path/to/profit-close-state           # state 根（外部目录）
OUT_ROOT=/path/to/profit-close-out               # 输出根（外部目录）
```

首次与次月**各用自己的输出目录**（`$OUT_ROOT/2026-12`、`$OUT_ROOT/2027-01`），不要混用。

### 10.1 首次结转（唯一主路径，1 次调用）

```sh
python3 -I -B -S "$SKILL_DIR/scripts/profit_close.py" close \
    --period 2026-12 \
    --input "$EXAMPLES/trial-balance-2026-12.json" \
    --save-basis --state "$STATE_ROOT" --out "$OUT_ROOT/2026-12"
# EFS-06 close: period=2026-12 status=computed voucher=candidate details=5 vouchers=2
```

### 10.2 分类变更（在 2027-01 首次结转之前，显式生效期）

```sh
python3 -I -B -S "$SKILL_DIR/scripts/profit_close.py" basis \
    --action update --state "$STATE_ROOT" \
    --input "$EXAMPLES/basis-update-2027-01.json"
```

> 变更必须在对应生效月份的**首次结转之前**执行；该月或之后已有归档时，追加/替换版本会被
> 拒绝以保护历史（见 §9 与 §7.1）。若只是独立演练分类变更、不结转该月，也可单独执行本步。

### 10.3 次月续算（1 次调用，不重传分类）

```sh
python3 -I -B -S "$SKILL_DIR/scripts/profit_close.py" close \
    --period 2027-01 \
    --input "$EXAMPLES/trial-balance-2027-01.json" \
    --state "$STATE_ROOT" --company demo-pc-01 --ledger ledger-pc-001 \
    --out "$OUT_ROOT/2027-01"
```

### 10.4 查看已保存依据

```sh
python3 -I -B -S "$SKILL_DIR/scripts/profit_close.py" basis \
    --action show --state "$STATE_ROOT" --company demo-pc-01 --ledger ledger-pc-001
```

## 11. 宿主硬约束

- 直接按**原始工作簿**提取事实，构造**一份**批量 JSON，**一次**调用完成保存分类 + 计算 +
  建议凭证；不拆成逐科目多次调用。
- 次月只发 1 次 `close --state ... --period ... --input <本期余额表>`，不重传分类；
  但**必须**带本期余额表。
- 直接引用程序输出；**不另写脚本复算金额、不 `shasum`/`sha256sum`/`hashlib` 核对摘要**。
- 只使用本文件记录的字段；内部标识、`executionId`、`digest`、`basisDigest` 等由程序生成。
- 不伪造 `review.json`、`history.json`、确认书等治理材料；普通月度结转不需要它们。
- 空白**不等于**零；只有确实缺失的公共政策、科目类别或关键金额才集中追问。
- 真实资料只允许在**授权环境**处理；真实资料不得进入 Git、公开包或公共夹具。
- **一个 `--out` 只放一个账套/期间/币种的结果**；不要把不同账套、期间或币种指向同一目录
  （顺序与并发都会被原子归属标记拒绝），也不要把 CLI 拒绝后残留的旧文件当本期结果（读取
  stderr 的 `EFS_PROFIT_CLOSE_STALE_OUTPUT`）；旧 owner 例外见 §7.1。

## 12. 宿主自检清单

1. 本期余额表是否提供？借贷是否精确平衡？金额小数位是否**严格 ≤** `policy.scale`
   （末尾 0 也计入，`1000.000` 在 `scale=2` 下会被阻断）？
2. 每个**非零**科目是否都能从已保存分类或输入可靠类别确定类别？
3. 已知收入/费用科目（首次看本次 `accounts[]`，续算看已保存分类）是否都在本期余额表中出现
   （零余额也要有行）？余额行类别是否与已保存分类一致？
4. 非零余额的资产负债表科目是否都启用且可记账？
5. 是否存在未分类/疑似遗漏/类别冲突？若有，是否接受 `blocked`、按 `unclassifiedAccounts[]`
   补齐后再算，而不是强行出凭证？
6. 本年利润科目是否存在、启用、可记账且非损益？
7. 结果顶层与**每张批量凭证**的 `posted` 是否都为 `false`，批量凭证是否是
   `efs/profit-close-batch-voucher/v1`（而非冻结 v1），并已如实转述 `status` /
   `voucherStatus`？
8. `candidateVouchers` 是否按类别汇总（收入 1 张、费用 1 张），且借贷平衡、无零额分录？
9. `--out` 是否为本账套本期专用目录（且未被其他账套/期间抢占）？若 CLI 拒绝，是否忽略旧文件
   并按 stderr 提示处理？
10. 首次 `--save-basis` 被阻断后，是否确认**没有**留下部分依据；修正输入后是否直接用原命令
    重跑成功？
11. 首次 `close` 是否没有携带未来/其他期间的 `effectivePeriod`？追加分类版本前是否确认
    该生效期及之后没有任何已归档月份？
12. 任何退出 2 的请求之后，`--out` 是否没有新增锁、归属占位或结果文件？
13. 是否只把建议凭证交给外部财务系统，未声称已入账或已结账？
