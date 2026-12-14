# 工资及社保公积金计提主路径：账套记忆、批量工资与建议凭证

本文件是宿主（人 / LLM / Agent）的**默认入口文档**：首次导入、次月计算、沿用上月
标准、公积金不适用、可复用参数变更与建议凭证，只读本文件即可完成；不需要阅读
`scripts/*.py` 源码，也不需要在宿主侧手算金额、内部标识或摘要。

本文件以已交付的批量入口实现为准（`efs/payroll-batch/v1`）。旧的
`--input / --output / --verify` 显式材料入口属于底层兼容能力，见
`payroll-accrual.md`，**普通月度工资计提不要使用**。

## 1. 两条主命令

```sh
# 记住 / 变更 / 查看可复用依据（政策、科目映射、部门费用归属）
python3 -I -B -S <skill>/scripts/payroll_accrual.py basis \
    --action init|update|show --state <state_root> \
    [--input <change.json>] [--company <id> --ledger <id>] [--out <out_dir>]

# 计算一个月并输出建议计提凭证
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <YYYY-MM> --out <out_dir> \
    [--state <state_root>] [--company <id> --ledger <id>] \
    [--input <payroll.json>] [--save-basis] \
    [--reuse-previous-standard] [--reuse-declaration "<声明原文>"]
```

- **首次导入（唯一主路径，恰好 1 次业务调用）**：
  `accrue --period 2026-12 --input payroll.json --save-basis --state <state_root> --out <out_dir>`。
  它同时记住该账套的政策 / 科目映射 / 部门费用归属、计算当月计提、输出明细、
  汇总与建议凭证。**不要先 `basis init` 再 `accrue`**，也不要拆成两步。
- **次月及以后（1 次调用）**：
  - 有新工资表：`accrue --period 2027-01 --input payroll-2027-01.json --state ... --out ...`
    （`--save-basis` 只用于把**新的**可复用依据记为生效版本；工资金额不是可复用依据）。
  - 没有新工资表：必须显式声明沿用上月，见第 5 节。
- `accrue` 文档的 `effectivePeriod` 不得晚于 `--period`：晚于目标期的配置不会被提前
  使用，按 `PAYROLL_BATCH_EFFECTIVE_NOT_APPLICABLE` 拒绝。要登记未来配置，请使用
  `basis --action update`。
- **一次性无状态试算**：`accrue --period 2026-12 --input payroll.json --out <dir>`，
  不传 `--state`，不保存任何记忆。
- `--save-basis` 必须与 `--state` 同用；`--state` 必须显式给出。
- 状态根（`--state`）必须位于 Skill 安装目录之外；程序按 `realpath` 归一后拒绝安装
  目录内的路径。
- 不另复算、不核摘要：直接使用程序输出；不要另写脚本重算金额，也不要
  `shasum` / `sha256sum` / `hashlib` 计算或核对任何摘要；不读 `scripts/*.py` 源码。
- 退出码：`0` 表示已产出结果（含 `partial_blocked` / `blocked`，结果文件即交付物）；
  `2` 表示输入 / 状态校验失败，未产出结果。

## 2. 一份批量 JSON

同一份文档用于 `accrue --input` 与 `basis --input`；`basis --action show` 不需要输入。

```json
{
  "schemaVersion": "efs/payroll-batch/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2026-12",
  "policy": {"scale": 2, "rounding": "HALF_UP"},
  "accounts": [
    {"code": "2201", "name": "应付职工薪酬-工资"},
    {"code": "2202", "name": "应付职工薪酬-社会保险费"},
    {"code": "2203", "name": "应付职工薪酬-住房公积金"},
    {"code": "5001", "name": "生产成本"},
    {"code": "5101", "name": "制造费用"},
    {"code": "5201", "name": "管理费用"},
    {"code": "5301", "name": "销售费用"}
  ],
  "accountMapping": {
    "wagePayableCode": "2201",
    "socialInsurancePayableCode": "2202",
    "housingFundPayableCode": "2203"
  },
  "allocations": [
    {
      "departmentId": "dept-prod",
      "departmentName": "生产部",
      "expenseNature": "PRODUCTION",
      "expenseAccountCode": "5001",
      "grossWages": "120000.00",
      "employerSocialInsurance": "19200.00",
      "employerHousingFund": "9600.00",
      "personalSocialInsurance": "12600.00",
      "personalHousingFund": "9600.00"
    }
  ]
}
```

### 2.1 文档字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 否 | 出现时必须为 `efs/payroll-batch/v1` |
| `companyId` / `ledgerId` | 是 | 账套身份；与 `--company/--ledger` 同时给出时必须一致 |
| `currency` | 是 | 三位大写币种，如 `CNY` |
| `periodId` | `accrue` 必填 | 会计期间 `YYYY-MM`；也可由 `--period` 提供，二者不一致拒绝 |
| `effectivePeriod` | 否 | 可复用依据的生效期间。首次导入可省略（默认等于 `periodId`）；**后续政策 / 映射 / 归属变更必须显式给出**，`periodId` 不能替代。不得晚于 `accrue --period`（否则拒绝，避免提前生效） |
| `policy` | 首次必填 | `{"scale": 0..64, "rounding": "HALF_UP"|"HALF_EVEN"}` |
| `accounts` | 否 | `[{"code", "name"?, "enabled"?, "postable"?}]`；提供时校验映射科目与费用科目存在且可直接记账；不提供时只按显式映射校验 |
| `accountMapping` | 首次必填 | 工资/社保/公积金应付款科目；项目不适用时可缺省对应科目 |
| `housingFundApplicable` | 否 | 默认 `true`；显式 `false` 表示本单位确实没有公积金 |
| `socialInsuranceApplicable` | 否 | 默认 `true`；同上，对称支持社保不适用 |
| `attributions` | 否 | 部门 + 费用性质到费用科目的可复用归属，见 2.3 |
| `allocations` | `accrue` 必填* | 本月按部门 + 费用性质 + 费用科目的汇总行，见 2.2 |
| `periodStatus` | 否 | `open`（默认）或 `closed`；`closed` 阻断凭证 |
| `reusePreviousStandard` | 否 | 显式沿用上月声明，见第 5 节；与 `allocations` 互斥 |

\* 无 `allocations` 时只有在明确声明沿用上月的情况下才允许。

可复用政策 / 科目映射 / 费用归属可以省略：程序使用该账套已保存、且在目标期间
已生效的最新版本。**工资人员与金额不是可复用政策，必须每个月有自己的依据。**

### 2.2 `allocations[]` 行字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `departmentId` | 是 | 部门 ID |
| `expenseNature` | 是 | 费用性质（如 `PRODUCTION` / `ADMIN` / `SELLING`） |
| `expenseAccountCode` | 否 | 费用科目；省略时使用已保存的费用归属 |
| `departmentName` | 否 | 仅用于展示 |
| `grossWages` | 是 | 应发工资合计 |
| `employerSocialInsurance` | 社保适用时必填 | 单位承担社保 |
| `personalSocialInsurance` | 社保适用时必填 | 个人承担社保（仅明细） |
| `employerHousingFund` | 公积金适用时必填 | 单位承担公积金 |
| `personalHousingFund` | 公积金适用时必填 | 个人承担公积金（仅明细） |

规则：

- 金额只用十进制字符串（如 `"120000.00"`），不使用 JSON 数字。
- `allocations` 以 `(departmentId, expenseNature)` 为键：重复键按
  `EFS_STRUCT_DUPLICATE` 拒绝；行序不影响结果。
- 必需金额缺失即拒绝（`EFS_STRUCT_MISSING_FIELD`），**绝不解释为零**。
- 项目显式声明不适用时，对应金额可以省略；若给了非零金额，按
  `PAYROLL_BATCH_CONFLICT` 冲突拒绝。

### 2.3 `attributions[]` 变更字段

```json
{"departmentId": "dept-prod", "expenseNature": "PRODUCTION",
 "expenseAccountCode": "5002", "departmentName": "生产部",
 "effectivePeriod": "2027-02"}
```

- `departmentId` / `expenseNature` / `expenseAccountCode` 必填；`effectivePeriod`
  省略时等于文档的 `effectivePeriod` 或 `periodId`。
- `departmentName` 也是**版本化的归属事实**：更名属于变更，必须显式
  `effectivePeriod`，只在生效期及以后使用；旧版本与已记录期间不被改写。
- 行省略 `departmentName` 时使用该期间生效归属的名称；即使明送与已存归属相同的
  `expenseAccountCode`，也不会丢失已保存的名称。只省略 `expenseAccountCode` 而给出
  新名称时，同样按已存归属解析科目并视为归属变更。
- 同一 `(departmentId, expenseNature)` 在不同生效期间可以有不同费用科目；
  生效前的期间继续使用旧版本。

## 3. 可复用业务记忆

```text
<state_root>/<companyId>/<ledgerId>/payroll-accrual/
    basis.json                 # 政策 / 科目映射 / 费用归属的可复用版本
    periods/<periodId>.json    # 该期间的依据、结果与数据来源
    .basis.lock                # 写入互斥
```

- `basis.json` 按 `effectivePeriod` 保存版本：
  - `policyRevisions[]`：`{effectivePeriod, scale, rounding}`
  - `accountMappingRevisions[]`：`{effectivePeriod, wagePayableCode, socialInsurancePayableCode?, housingFundPayableCode?}`
  - `attributionRevisions[]`：`{effectivePeriod, departmentId, expenseNature, expenseAccountCode, departmentName?}`
- 计算某期间时只选用 `effectivePeriod <= 目标期间` 的最新版本；记录新版本不会改写
  更早期间的依据或结果。
- 状态目录按账套身份分量存放：全小写 ID 保持历史目录名；含大写字符的 ID 使用
  `~<小写 base32(精确 ID)>` 的可逆编码（编码本身不含大小写差异），避免大小写不敏感
  文件系统上不同合法 ID 落到同一物理目录；`.`、`..` 与点开头 ID 也会编码。安装目录
  及其派生目录用真实路径 inode/`samefile` 物理比较，大小写别名同样按 `/state` 拒绝。
  身份仍按字面字符串比较。
- 派生路径（模块目录、`basis.json`、`periods/`、各月期间文件、锁文件）逐级拒绝
  符号链接，并要求 `realpath` 落在本账套目录内；写入已有期间前先校验记录内的
  公司/账套/币种/期间身份，防止跨账套或安装目录被覆盖。
- 期间记录读取时校验内嵌 `periodId` 与文件名/请求期间一致、`companyId`/`ledgerId`/
  `currency` 与当前账套一致；自动发现先对候选 `basis.json` 做路径/链接守卫，不读取
  符号链接或越界目标。
- 期间目标必须是普通文件或不存在；目录、FIFO、设备等非普通路径按
  `/periods/<periodId>` 结构化拒绝，且发生在写 basis/期间之前。`read` / `show` 对
  非法期间目标同样受控报错。写入顺序为先期间后 basis，期间写入失败不改写 basis。
- 正常状态更新一律“临时文件 + `fsync` + 原子 `replace`”（既有文件 inode 会变化，
  旁路硬链接仍读旧内容）；替换前对既有文件建硬链接备份，任一步失败通过 `rename`
  备份恢复原 inode/mtime/权限，成功后清理备份。只回滚实际尝试改动的文件，未改文件
  不动；I/O 异常按 `PAYROLL_BATCH_STATE_IO` / `/state` 受控拒绝（exit 2、无
  traceback），只读目标在替换前拒绝，临时文件清理。替换后的文件继承原文件权限
  （临时文件在 `os.open` 创建时即用原 mode 并 `fchmod`，写入第一个字节前就受限），
  新文件按 umask。
- 写入前先比较目标字节：内容相同则跳过写入/备份（只读状态目录的相同重放也能成功），
  不为未改文件申请目录写权限或执行恢复。
- 自动发现列举公司/账套目录前逐项 `lstat`：符号链接目录按 `/state` 拒绝，不枚举
  链接目标。
- 写入使用临时文件 + `fsync` + 原子替换，并持有文件锁；内容完全相同时重放不重写。
- 同一 `state_root` 下不同 `companyId/ledgerId` 完全隔离，互不覆盖。

## 4. 专业计算口径

- 逐行、逐组件按政策 `scale` / `rounding` 量化，并披露
  `roundingDelta = amount - rawAmount`（零写 `0`）。
- **工资**：应发工资进入费用，贷记工资应付款，形成 `wages` 候选凭证。
- **企业承担**：单位社保 + 单位公积金进入费用，贷记社保 / 公积金应付款，
  形成 `employer` 候选凭证。
- **个人承担**：只在 `details[]` 中单独呈现（`component` 为
  `personal-si` / `personal-hf`，没有 `slot`），**不进入费用、不进入任何凭证分录或
  `posting`**；个人承担合计大于应发工资时阻断该批。
- 明细 `detailId` 固定为 `payroll:<component>:<departmentId>:<expenseNature>`，
  可直接按组件、部门、费用性质核对。
- 候选凭证使用**模块批量凭证契约** `efs/payroll-batch-voucher/v1`：字段与冻结
  `efs/voucher/v1` 相同，额外显式带 `posted=false`，`status=candidate`；结果内
  `candidateVouchers[]` 与独立 `voucher.json` / `vouchers.json` 使用该契约。
- 同时写出**未改动的**冻结 v1 导出 `voucher-v1.json` / `vouchers-v1.json`（不含
  `posted`），供冻结 schema / `parse_voucher` 直接消费。**不要把批量凭证直接当作
  `efs/voucher/v1` 解析**；需要公共 v1 凭证时读取 `*-v1.json`。旧入口的 v1 凭证与
  旧测试保持不变。
- 本模块**不过账、不发放、不计算个税、不推导社保费率或基数**。
- 量化后全部为零：给出 `PAYROLL_ZERO_ACCRUAL` 警告，不生成候选凭证。

## 5. 跨月与“沿用上月标准”

工资金额属于**期间事实**，不是可复用依据。程序**不会**自动把上月工资、人员或社保
数据当作本月事实。

- 计算新月份时提供了该月 `allocations`：按本月数据计算。
- 未提供本月数据、也未声明沿用：拒绝，返回
  `PAYROLL_PERIOD_DATA_MISSING`，提示提供 `--input` 或显式声明。
- 用户明确说明“本月沿用上月标准且无变化”时，可执行：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-01 --state <state_root> --out <out_dir> \
    --reuse-previous-standard \
    --reuse-declaration "本月沿用上月标准且无变化"
```

  等价地可通过 `--input` 提交一份**完整的**沿用 JSON 文档（不含本期工资行）：

```json
{
  "schemaVersion": "efs/payroll-batch/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "periodId": "2027-03",
  "reusePreviousStandard": {
    "declaration": "本月沿用上月标准且无变化",
    "previousPeriodId": "2027-02"
  }
}
```

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-03 \
    --input <skill>/references/payroll-batch-example/reuse-2027-03.json \
    --state <state_root> --out <out_dir>
```

  “上月”严格指目标月份**紧邻的上一自然月**。`previousPeriodId` 省略时，程序只读取
  该紧邻期间（必须存在且为 `computed`）的已记录工资行；若它没有记录，拒绝并提示
  提供该月数据或显式 `previousPeriodId`，**不会**自动回退到更早月份。显式
  `previousPeriodId` 必须早于目标期间，并在结果中记录实际来源。写入结果和期间记录：
  `dataSource=reused_previous_standard`，
  `reuseSource={previousPeriodId, previousDigest, declaration, ...}`。
  **声明必须由调用方明确给出，程序不替用户假设“无变化”。**
- 沿用声明与**本期自己的 `allocations`** 互斥：JSON 声明本身通过 `--input` 传入是
  正常用法，但该文档不得再包含本期工资行；CLI 的 `--reuse-previous-standard` 也不能
  与包含本期工资行的 `--input` 同时使用。
- 沿用来源的 `appliedAllocations` 必须带有来源适用性所需的
  `gross` / 单位社保 / 单位公积金 / 个人社保 / 个人公积金；缺失、未知组件或金额格式
  错误按 `/periods/<来源>[/appliedAllocations/...]` 拒绝，不生成候选、不写本期期间。
- 来源 `applicability` 的每个键必须是严格布尔（拒绝 `null`/字符串/数字）；`false`
  对应组件必须缺省或为零（非零冲突拒绝），`true` 必需组件完整合法；无
  `applicability` 的旧记录按 `true` 处理并要求五个组件完整。
- 上月记录不是 `computed` 状态时不能作为沿用来源。
- 沿用声明同时显式声明 `housingFundApplicable:false`（或 `socialInsuranceApplicable:false`）
  时，程序按**本月声明**处理：排除来源中的对应组件，不生成该组件明细 / 分录，并在
  `reuseSource.applicabilityOverrides` 记录被排除的来源金额，同时给出
  `PAYROLL_REUSE_APPLICABILITY_OVERRIDE` 警告。反向声明（显式适用但来源无金额）按
  `PAYROLL_BATCH_CONFLICT` 拒绝。
- 变化后的新月份提供新工资表即可；历史期间的 `periods/<periodId>.json` 不被改写。

## 6. 参数变更与生效期间

- 首次导入可以在文档中给出政策 / 映射 / 费用归属并以本期初始化（`--save-basis`）。
- 之后的任何政策 / 科目映射 / 费用归属**变更**必须显式 `effectivePeriod`：可用
  `basis --action update`，或在 `accrue --save-basis` 文档中显式写 `effectivePeriod`。
  只重发未变化的政策 / 映射 / 归属不需要 `effectivePeriod`。
- `basis --action update` 必须显式给出 `effectivePeriod`；仅给 `periodId` 不再视为
  生效期，按 `PAYROLL_BATCH_EFFECTIVE_PERIOD_REQUIRED` 拒绝。
- 生效期之前期间的依据与结果保持不变；生效期起使用新配置。
- 费用归属的 `departmentName` 与科目一样按生效期版本化：同一旧工资输入在更名后
  重跑，仍使用旧版本名称，历史期间字节不变。
- 只改费用科目、未给名称的新版本会继承上一生效版本的 `departmentName`；直接新表与
  明确沿用来源的名称、金额和凭证保持一致。
- 同一次 `accrue --save-basis` 会**先合并依据再计算**：当期名称以目标期间最后生效的
  归属版本为准（含账号变更时继承的名称）。行内 `departmentName` 只用于在显式
  `effectivePeriod` 下创建/更新版本，不会覆盖目标期已存在的更晚版本；未保存为依据
  的临时行名称也不会改变当期显示。
- 目标期间生效的归属版本即使没有 `departmentName`，当期也以“无名称”为准，不回退到
  更早版本或行内临时名称。
- 不带 `--save-basis` 时，文档中的显式 `attributions[]` 必须与目标生效期已存版本
  一致；不一致（含未映射科目）按 `PAYROLL_BASIS_CONFLICT` 拒绝，不会静默改用旧科目
  生成候选。需要变更请使用 `--save-basis` 或 `basis --action update`。
- 文档显式提供 `accounts` 时，已生效的显式归属科目必须在其中存在、启用且可记账；
  即使本期没有使用该部门/性质的工资行也要校验，缺失按
  `PAYROLL_ACCOUNT_UNMAPPED` 指向 `attributions[i]/expenseAccountCode` 拒绝。
- 当前批次明确不适用的组件（如 `housingFundApplicable: false`）不要求历史映射中的
  对应应付款科目出现在 `accounts`；该映射仍保留，后续真正适用时照常校验。
- 同一校验也适用于 `basis --action init|update`：保存依据前先校验文档显式归属科目。
- 该校验覆盖文档中**所有**将保存的显式归属行（含行级 `effectivePeriod` 晚于顶层
  生效期的未来行）；任一行科目缺失/禁用/不可记账即拒绝，依据不变。
- `basis init|update` 提供 `accounts` 时，`accountMapping` 的应付款科目与所有工资行 /
  归属的费用科目也必须存在、启用且可记账，分别按 `/accountMapping/<field>`、
  `/allocations/<行>/expenseAccountCode` 拒绝且不保存。
- 该校验覆盖**合并后新版本**实际保存/生效的继承科目（继承的应付款映射、解析/继承的
  费用归属与工资行科目），不只看输入显式列出的代码；未提供 `accounts` 时不改变既有
  复用行为。
- `basis init|update` 按目标版本的 `effectivePeriod` 解析/校验合并结果；`periodId`
  是可选的报表期间，不参与版本科目校验（仅 `accrue` 必须提供 `periodId`）。
- `accrue --save-basis` 对**实际保存的生效版本**执行与 `basis` 相同的合并后科目校验，
  而不是只按运行期校验；提交较早 `effectivePeriod` 时同样在写依据前拒绝未列科目。
- 该预校验只覆盖保存版本继承/解析出的科目；本批**行内显式**费用科目仍交给计算阶段，
  问题行输出结构化 `partial_blocked`（`blockedRows[].sourceIndex`、无候选、不写状态），
  不把首批单行问题升级成整批输入错误。
- 变更文档中同样给出与已保存版本在该期间冲突的映射 / 政策 / 归属时，按
  `PAYROLL_BASIS_CONFLICT` 拒绝，提示改用 `basis --action update` 记录生效版本。
- 未带生效期、或期间格式非法（如 `2027-13`），拒绝。
- 阻断 / 部分阻断只是诊断结果：不会写入或覆盖 `basis.json` 与期间记录（已有
  `computed` 期间不受影响）；修正输入后用同一 state 重试即可。
- 期间写入前先校验目标路径与既有记录身份；校验失败（链接/越界/身份不符）时不写
  `basis.json`、不留下期间或输出（必要时回滚已写部分）。无 `--currency` 的 CLI
  沿用从已存 basis 解析有效币种，同一命令重放幂等。
- `basis --action show` 查看当前可复用依据与已记录期间。

## 7. 输出

`accrue --out <dir>` 写出：

| 文件 | 内容 |
|---|---|
| `payroll-batch-result.json` | 完整结果（明细、汇总、凭证、阻断 / 警告） |
| `summary.md` | 人读摘要：总额、按部门、建议凭证、声明与阻断 |
| `details.csv` | 逐组件明细（含 `slot`、`rawAmount`、`amount`、`roundingDelta`） |
| `voucher.json` | 恰好 1 张候选凭证时输出（模块批量凭证契约） |
| `vouchers.json` | 多于 1 张候选凭证时输出（数组，模块批量凭证契约） |
| `voucher-v1.json` / `vouchers-v1.json` | 同一凭证的**冻结 `efs/voucher/v1` 导出**（无 `posted`，可直接用公共 schema / `parse_voucher` 消费） |

### 7.1 批量凭证契约 `efs/payroll-batch-voucher/v1`

批量凭证对象字段：

`schemaVersion`、`status`（`candidate`）、`posted`（`false`）、`companyId`、`ledgerId`、
`periodId`、`date`、`currency`、`module`、`sourceSystem`、`sourceId`、`businessId`、
`executionId`、`slot`、`voucherId`、`summary`、`entries[]`（`accountCode` / `side` /
`amount`）。

它与冻结 `efs/voucher/v1` 的区别只有：`schemaVersion` 为
`efs/payroll-batch-voucher/v1`，并多一个必需的 `posted=false`；其余字段与金额完全
一致。需要公共 v1 对象时读取 `voucher-v1.json` / `vouchers-v1.json`；**不要**把
`voucher.json` / `vouchers.json` 直接交给冻结 v1 解析器（会按未知字段拒绝）。

`payroll-batch-result.json` 主要字段：

| 字段 | 说明 |
|---|---|
| `schemaVersion` / `module` / `moduleVersion` | 结果版本标识 |
| `status` | `computed` / `partial_blocked` / `blocked` |
| `voucherStatus` | `candidate` / `accounts_incomplete` / `no_accrual` / `blocked` |
| `posted` | 恒为 `false` |
| `policy` / `accountMapping` / `housingFundApplicable` / `socialInsuranceApplicable` | 本次实际使用的口径 |
| `basisDigest` | 本次应用的可复用依据摘要（只读，不需宿主计算） |
| `dataSource` | `current_period_input` 或 `reused_previous_standard` |
| `reuseSource` | 沿用上月时出现：`previousPeriodId` / `previousDigest` / `declaration` |
| `details[]` | `detailId`、`component`、`departmentId`、`expenseNature`、`expenseAccountCode`、`slot`（个人承担无）、`rawAmount`、`amount`、`roundingDelta` |
| `blockedRows[]` | 被阻断的行及其 `issues` |
| `totals` | `gross`、`employerSocialInsurance`、`employerHousingFund`、`employerTotal`、`personalSocialInsurance`、`personalHousingFund`、`expenseTotal` |
| `byDepartment[]` / `byExpenseAttribution[]` / `byAccount[]` | 按部门、费用归属、费用科目的小计 |
| `candidateVouchers[]` | 建议凭证（`efs/payroll-batch-voucher/v1`）；`status=candidate`、`posted=false`，借贷精确平衡；独立 `voucher.json` / `vouchers.json` 内容相同 |
| `issues[]` / `warnings[]` | 阻断与警告（含 `code` / `severity` / `path` / `message`） |

- `partial_blocked` / `blocked` 时 `candidateVouchers=[]`，且不写出残缺凭证文件。
- 阻断行不进入 `details` 与 `totals`；`blockedRows` 列出原因。

## 8. 状态与阻断代码

| 代码 | 含义 |
|---|---|
| `PAYROLL_PERIOD_DATA_MISSING` | 本月无工资数据且未声明沿用上月 |
| `PAYROLL_REUSE_SOURCE_MISSING` | 紧邻上一期无记录（且未显式指定 `previousPeriodId`）、声明的来源不存在 / 不早于目标期间 / 不是 `computed` |
| `PAYROLL_REUSE_APPLICABILITY_OVERRIDE` | 沿用来源含某项金额，但本月显式声明该项不适用；已按声明排除并记录（警告） |
| `PAYROLL_BATCH_EFFECTIVE_NOT_APPLICABLE` | `accrue` 文档的 `effectivePeriod` 晚于目标期间，拒绝提前生效 |
| `PAYROLL_BATCH_EFFECTIVE_PERIOD_REQUIRED` | 后续政策 / 映射 / 归属变更或 `basis update` 未显式给出 `effectivePeriod` |
| `PAYROLL_BASIS_CONFLICT` | 文档口径与已保存的生效版本冲突（改用 `basis update`） |
| `PAYROLL_BATCH_CONFLICT` | 声明不适用却给出非零金额等冲突 |
| `PAYROLL_ACCOUNT_UNMAPPED` | 科目缺失 / 停用 / 不可记账，或费用科目未映射 |
| `PAYROLL_ACCOUNT_CONFLICT` | 应付款科目重复，或费用科目被当作应付款 |
| `PAYROLL_BATCH_POLICY_REQUIRED` | 缺少会计政策 |
| `PAYROLL_BATCH_MAPPING_REQUIRED` | 缺少应付款科目映射 |
| `PAYROLL_PERSONAL_EXCEEDS_GROSS` | 个人承担合计大于应发工资 |
| `PAYROLL_ROW_EMPTY` | 汇总行金额全为零；整批全零时转为 `PAYROLL_ZERO_ACCRUAL` 警告，与有效行混排时阻断该行 |
| `PAYROLL_ZERO_ACCRUAL` | 量化后整体为零（警告，无候选） |
| `EFS_PERIOD_CLOSED` | 期间已关闭 |
| `EFS_STRUCT_*` / `EFS_VALUE_*` | 输入结构、格式或版本错误（入口拒绝） |

## 9. 边界

- 不建设员工档案 / 考勤 / 薪酬管理系统；输入始终是按部门汇总的金额。
- 不执行工资发放、不代扣代缴、不申报个税、不计算社保费率或基数。
- 不混淆企业承担与个人承担：个人承担只在明细与披露性小计列示，不进入费用与凭证。
- 不自动入账 / 过账；结果根与每张候选凭证都显式 `posted=false`，凭证仅为候选。
- 不把缺失金额解释为零；不自动沿用上月工资数据。
- 真实企业、员工或工资资料不得进入 Git、公开包或测试夹具。

## 10. 宿主自检清单

1. 首次：是否只用了一次 `accrue --input --save-basis --state --out`？
2. 次月：是否提供了本月工资表，或明确声明“本月沿用上月标准且无变化”？
3. 是否没有把上月金额直接当作本月事实（除非有明确声明）？
4. 公积金确实不存在时，是否用 `housingFundApplicable: false` 声明，而不是填零？
5. 金额是否全部为十进制字符串，且没有把缺失字段补零？
6. 后续参数变更是否显式带 `effectivePeriod`（`basis --action update` 或
   `accrue --save-basis`；不能用 `periodId` 代替）？
7. 是否直接使用输出，未另算金额、未核对摘要、未读源码？
8. `status` / `voucherStatus` 是否可接受？`blocked` 时是否未使用任何凭证？
9. 是否确认结果根与每张批量候选凭证都是 `posted=false`，且没有把它当作已入账？
10. 次月沿用是否确实有紧邻上一期的记录（或显式 `previousPeriodId`），而不是更早月份？
11. 文档 `effectivePeriod` 是否不晚于 `--period`（未来配置是否改用 `basis update`）？
12. `blocked` / `partial_blocked` 是否只当诊断使用，并确认它没有改写 state 中的
    `basis.json` 或已有 `computed` 期间？
13. 需要公共 v1 凭证时，是否读取 `voucher-v1.json` / `vouchers-v1.json`，而不是把
    批量凭证直接交给冻结 v1 解析器？

## 11. 旧入口兼容

`payroll_accrual.py --input DIR --output FILE --verify FILE` 保持原有行为、退出码与
输出格式，用于既有显式材料记录；其字段与规则见 `payroll-accrual.md`。新旧入口共用
同一套工资量化算法（`payroll_engine.compute_payroll_components`），不会产生不一致
口径。旧入口的 `efs/voucher/v1` 凭证输出不变；批量入口另行提供冻结 v1 导出。

## 12. 限制与后续

- 不处理个税、社保费率 / 基数、支付、过账 / 关账、审批或正式发布。
- 部门费用归属只按 `(departmentId, expenseNature)` 记忆；更细的成本中心 / 项目维度
  不在本模块范围。
- 仅使用虚构汇总数据；任何真实工资或企业数据都不应进入仓库、日志或测试。
