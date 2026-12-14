# 标准输出（EFS-A03）

本文件说明五个已验收入口实际写出什么、这些产物的 Schema 版本、字段来源，以及
交付层如何**原样引用**它们。它是 `references/actions/README.md` 第 4.1 节
（结果载体）在“交付展示”侧的展开，不新增契约、不改变引擎。

## 1. 产物总表

| 入口 | 主要产物 | 附加专业证据 |
|---|---|---|
| `scripts/enterprise_month_end.py`（折旧） | `month-end-result.json`、`execution-record.json`、`voucher.json`（有候选时）、`snapshot-draft.json`、`summary.txt` | `depreciation-result.json` |
| `scripts/amortization_cli.py`（摊销） | 同上 | `amortization-result.json` |
| `scripts/payroll_accrual.py`（工资） | 单个结果文件（样例为 `result.json`），结构同 `month-end-result` | 无独立专业文件（专业信息在 `details`） |
| `scripts/periodic_accrual.py`（周期计提） | 同折旧（含 `snapshot-draft.json`） | `periodic-accrual-result.json` |
| `scripts/profit_close.py`（损益结转） | **标准输出到 stdout**：`{"monthEndResult": ..., "balanceVerification": ...}` | `balanceVerification`（同 payload 内） |

退出码与业务状态分开：入口/材料错误返回 `2` 或非零并输出稳定
`EFS_VERIFY_FAILED code=... path=...`；业务阻断（`blocked`）写在结果里，调用方
必须读取 `status` / `decision`，不能只看退出码。`profit_close.py` 对未确认调整
返回非零，但 payload 中仍是完整的 `monthEndResult`（`status=blocked`）。

## 2. Schema 版本

| 对象 | Schema |
|---|---|
| 月末结果 | `efs/month-end-result/v1` |
| 执行记录 | `efs/execution-record/v1` |
| 候选凭证 | `efs/voucher/v1` |
| 折旧专业证据 | `efs/depreciation-result/v1` |
| 摊销专业证据 | `efs/amortization-result/v1` |
| 周期计提专业证据 | `efs/periodic-accrual-result/v1` |
| 损益结转平衡校验 | `efs/profit-close-verification/v2` |
| 月末快照（草稿/已确认） | `efs/month-end-snapshot/v1` |

`efs/month-end-result/v1` 是**单一结果载体**（ADR-A01-03）：结果状态唯一来源是
`executionRecord.status`；专业证据只能作为附加文件，不新增平行结果格式。

## 3. 关键字段与来源

### 3.1 `month-end-result`

| 字段 | 含义 | 交付层用法 |
|---|---|---|
| `details[]` | 计算明细：`detailId`、`rawAmount`、`amount`、`roundingDelta`、可选 `slot` | 原样列出；尾差进“差异” |
| `candidateVouchers[]` | 候选凭证数组，`status` 恒为 `candidate` | 原样列出；**不是**正式凭证 |
| `issues[]` | `code` / `severity`（`warning` / `blocking`）/ `path` / `message` | 原样列出；影响状态推导 |
| `executionRecord` | 单次执行记录 | 身份、来源、状态、决策、摘要来源 |
| `schemaVersion` | `efs/month-end-result/v1` | 校验 |

### 3.2 `executionRecord`

| 字段 | 含义 |
|---|---|
| `executionId` / `businessId` | 执行身份 / 业务身份（稳定） |
| `companyId` / `ledgerId` / `periodId` | 显式身份（必须与绑定一致） |
| `module` / `moduleVersion` | 模块与版本 |
| `sourceSystem` / `sourceId` | 稳定来源编号（不得按文件名补造） |
| `status` | `success` / `warning` / `blocked` |
| `decision` | `new` / `duplicate` / `conflict` / `replace` / `rejected` |
| `inputSha256` / `outputSha256` | 输入/输出摘要 |
| `evidence[]` | `role` + `sha256`；必有 `chart`、`company`、`period`、`policy`、`review`、`source`，需要前序时加 `opening` 或 `previous`（互斥） |
| `startedAt` / `finishedAt` | 外部显式时间，不参与业务身份 |

### 3.3 候选凭证 `efs/voucher/v1`

| 字段 | 说明 |
|---|---|
| `status` | 恒为 `candidate`，绝不出现 `posted` |
| `slot` | 稳定用途标识；`voucherId = executionId + "/" + slot` |
| `entries[]` | `accountCode` / `side`（`debit`/`credit`）/ `amount`，借贷平衡 |
| `module` / `sourceSystem` / `sourceId` | 来源 |
| `businessId` / `executionId` | 追溯 |
| `summary` | 显示摘要（虚构） |

不出现正式凭证号；正式凭证号只能来自**外部**过账投影。

### 3.4 各模块专业证据

| 模块 | 关键字段 |
|---|---|
| 折旧 `depreciation-result.json` | `asset`（原值、残值、基数、年限、启用日、用途）、`computation`（本期、累计、净值、剩余月、是否尾期）、`prior`、`schedule`、`status` |
| 摊销 `amortization-result.json` | `ledger`（类别、期限、基数）、`computation`、`prior`、`schedule`、`status` |
| 周期计提 `periodic-accrual-result.json` | `item`（事项条款）、`policy`、`prior`、`schedule`（起止、频率、发生期间、`currentStatus`）、`computation`（单次、当期、累计、剩余、反转政策）、`status` |
| 损益结转 `balanceVerification` | `totalDebit`/`totalCredit`、`balanced`、`trialBalanceDebit`/`trialBalanceCredit`、`trialBalanceBalanced`、`profitNetChange`、`lines[]`（分类、正常方向、结转方向、金额） |
| 工资 | 无独立专业文件；`details` 的 `detailId` 形如 `payroll:<component>:<departmentId>:<expenseNature>`，`slot` 为 `wages` / `employer`；个人承担行无 `slot` |

### 3.5 快照草稿 vs 已确认快照

- `snapshot-draft.json` 是 `run` 产生的**待确认**快照草稿，`status=confirmed` 字段
  只表示“草稿已就绪、等待外部确认发布”，**不是**已入账、也不是总账余额。
- 只有显式外部确认发布后才在受控 `store` 中形成版本化快照；快照是承接证据，
  不是主数据（ADR-A01-05）。
- 交付展示不读取 `store` 作为事实来源，只读 `run` 的结果与专业证据。

### 3.6 `summary.txt`

`run` 写出的纯文本摘要，内容形如：

```text
status=success
decision=new
businessId=<64 hex>
executionId=<uuid>
candidates=1
snapshotDraft=yes
# 周期计提另有：
accrualStatus=accrued
occurrencesDone=12
cumulativeAccrued=14400.00
```

`summary.txt` 是便捷摘要，**不是**契约；权威值以 JSON 为准。

### 3.7 本地确认只作复核材料

交付清单可以携带本地确认（`authoritativeConfirmations`）作为**提交复核的材料**，
但**离线转换器完全不使用它**：不读取其布尔/状态/摘要，也不据此抬升状态。交付包
用 `reviewMaterials` 记录“是否携带本地确认”与 `appliedToDisplay=false`。

“已确认入账”不在离线交付包中产生。宿主若另行取得授权的独立权威来源确认，应按
`posting-evidence-template.md` 与 `templates/host-posting-evidence.json` 单独填写
证据索引；该文件不由本工具生成、校验或写回。

> 本地确认与 manifest 同源、可被同一方修改；自报布尔、重算摘要与本地 JSON 都不能
> 证明外部权威。因此离线工具一律不抬升。

## 4. 交付包 `efs/delivery-pack/v1`

由 `tools/delivery_convert.py` 生成，只做字段搬移与状态推导。

| 顶层字段 | 说明 |
|---|---|
| `schemaVersion` | `efs/delivery-pack/v1` |
| `tool` | 名称/版本；`mode=display-only`、`recomputesAmounts=false`、`postsOrImports=false` |
| `task` | 任务号、标题、ID、基线、范围 |
| `identity` | 企业 / 账套 / 本位币 / 期间 |
| `scope` | 期间、运行数、模块清单、说明 |
| `statusLegend` | 七种展示状态与定义 |
| `runs[]` | 每次运行一条，见下 |
| `notApplicable[]` | 无引擎/外部职责动作 |
| `evidenceIndex[]` | 全部已声明原始文件的 runId、role、path、sha256、size |
| `postingPolicy` | 声明离线展示不声称入账、`hostOrganizedOnly=true`、模板定位 |
| `reviewMaterials` | 本地确认是否存在、`appliedToDisplay=false` |
| `boundary` | 候选非正式凭证、预测余额非事实、自动过账禁止、宿主组织入账、禁止导入/登账/审核/结账/重算、未知字段阻断 |

`runs[]` 字段：

| 字段 | 来源 |
|---|---|
| `runId` / `module` / `moduleVersion` / `entryPoint` / `label` | manifest + `executionRecord` |
| `actionIds` / `objectId` | manifest / 专业证据或来源编号 |
| `synthetic` / `syntheticNote` | 是否明确标注为虚构合成规则样例（非真实入口执行） |
| `professionalStatus` | 专业证据 `status` / `schedule.currentStatus` / `balanced` |
| `displayState` / `stateBasis` | 由 `display-model.md` 规则推导，并记录依据 |
| `identity` | `executionRecord` + 候选币种 + manifest 兜底 |
| `source` | `sourceSystem` / `sourceId` / `businessId` |
| `execution` | 状态、决策、时间、摘要 |
| `details` / `candidates` | **原样复制**原始 JSON |
| `summary` | 引用引擎自身字段（见第 5 节） |
| `differences` | 非零 `roundingDelta` + `issues` |
| `pending` | 待复核 / 待外部确认 / 阻断 / 无需处理 |
| `evidence` | `executionRecord.evidence` 原样 |
| `rawFiles` | role + path + sha256 + size；由 manifest `runs[].rawFiles` **显式声明**，不扫描目录 |

> `runs[].rawFiles` 必须显式列出该运行的全部原始文件及角色：`result` / `payload`、
> `professional`、`executionRecord`、`voucher`、`snapshot`、`summary`。清单必须与该
> 运行声明的 raw 目录实际文件集合一致；缺项、重复或引用不存在文件都会失败。
> 样例 8 次运行共 23 个 raw 文件全部进入 `evidenceIndex`。

## 5. 汇总口径（不重算）

- 折旧/摊销/周期计提：引用专业证据的 `computation` 字段。
- 损益结转：引用 `balanceVerification` 的平衡与净额字段。
- 工资：只给候选数、明细数，并注明“金额以候选凭证为准”，**不**在展示层加总。
- 交付层**不产生**跨模块合计、不把多个模块金额相加、不补平尾差。

## 6. 标准输出不包含什么

- 不包含正式凭证号、`posted` 状态、审批或结账结果。
- 不包含真实企业数据；样例全部虚构。
- 不包含目标系统的字段映射；适配在工程外，见 `adapter-interface.md`。
- 不包含跨月余额预测作为事实；快照只是承接内容。
- **不包含“已确认入账”运行**：离线转换/核对永不生成或核准；本地确认不抬升。
- 不遗漏原始文件：`sample/raw/` 的 23 个文件（含 execution-record / voucher /
  summary）全部显式声明并索引。
- 不证明外部权威：确认书的真实性、操作者权限与实际过账由外部复核人负责。
