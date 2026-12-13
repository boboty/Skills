# EFS-01 数据契约与凭证模型

架构基线 v1.1。以下定义由 Skills 仓库的 `/Users/yanbo/GitHub/Skills/enterprise-finance-skills` 子工程维护，契约版本由 schemaVersion 标识，与 Git 提交号、架构版本及 Skill 发布版本分开管理。示例中的企业、科目和来源均为虚构。六份对象可分别验证，月末结果是第七个组合文档，仅供月末 Skill 使用。

## 1. 共同规则

- 使用 UTF-8 JSON，字段为 lowerCamelCase。拒绝重复键、非有限数、未知字段、类型强转和未声明的 null。下文示例中所有字段必填，另行注明的可选项除外。数组顺序有意义，明确声明为集合的项目须先按规定排序。文本非空，拒绝纯空白。
- 每种正式根对象的 schemaVersion 固定为下例所示字符串。采用 JSON Schema Draft 2020-12，每份文件有稳定的版本化 $id，引用只在本地解析。对象关闭额外字段。本次是首次发布 v1 前的基线勘误：未实施的 v1.0 文档示例不作为兼容输入。发布后，v1 只做不改变可接受数据集合的勘误，新增字段、枚举或改变语义发新版，旧样例保留。读取端不认识版本即拒绝，无隐式升级。
- 普通 ID、模块名、科目编码及版本号按字符串逐字比较，大小写敏感，保留前导零，禁止两端空白。用于拼接标识的单段 ID 限 ASCII 字母、数字、点、下划线、短横线，长度 1–128。日期用 YYYY-MM-DD 并做真实日历校验，期间为 YYYY-MM，时间戳为 UTC 整秒 YYYY-MM-DDTHH:MM:SSZ。哈希一律为小写 64 位十六进制 SHA-256。executionId 为每次尝试新生成的规范小写 UUID v4。
- 金额是本位币单位的十进制字符串。凭证和明细的非负金额词法为 `^(0|[1-9][0-9]*)(\.[0-9]+)?$`，须完整匹配。最终金额小数位严格等于政策 scale，零位时不带小数点。原值可多位，尾差允许负号但不允许负零。拒绝 JSON 数值、指数、千分位、空格、加号、前导零以及 NaN、Infinity。整数型配置如 scale 必须是 JSON 整数字面量，布尔值无效。
- 原始 JSON 加载器负责 UTF-8、JSON 语法、重复键、非有限数、拒绝非整数字面量的 JSON 数值（本契约无浮点字段，包括 `2.0`、`2e0`）；应在解析为普通对象前执行。Schema 只检查已解析实例的单件结构、类型、常量、枚举及字符串格式；JSON Schema 可将数学整数 `2.0` 判为 integer，无法恢复原始词法。Python 运行时用标准库显式校验单件结构和真实日期、键唯一性与数组排序、有效期、精度、借贷平衡、跨对象引用、摘要与状态。不以 Schema 单独证明后者。独立开发校验器检查同批结构样例；不用通用 Python Schema 引擎。

## 2. 四份上下文输入

### Company · 企业

companyId 为同一安装实例各企业工作区之间唯一且永不复用的稳定主键；ledgerId 是该企业唯一账套的稳定 ID，按同样的单段规则校验，不能由显示名、路径或税务标识推导，也不得复用。账套身份为 `(companyId, ledgerId)`；name 只作显示，currency 为三位大写本位币代码。更名、换路径或恢复备份沿用原绑定和历史。若企业实际换账或出现第二套账，超出首版范围，交由外部复核，不能静默重绑。

调用者显式选择独立企业工作区，将其 `workspace-binding.json` 作为本次预期身份，严格匹配 Company 的全部三个绑定字段。其余上下文、凭证、执行记录、复核及历史匹配企业和账套，凡有 currency 的对象也须匹配本位币。绑定只由外部建立，EFS-01 只读；不从 Company 回填，不扫描目录或记住上次选择。绑定缺失、错配均在入口拒绝；本次绑定仅能用于一个自然月，但绑定本身不含期间。示例绑定：

```json
{"companyId":"demo-01","ledgerId":"ledger-001","currency":"CNY"}
```

```json
{"schemaVersion":"efs/company/v1","companyId":"demo-01","ledgerId":"ledger-001","name":"虚构星环样例企业","currency":"CNY"}
```

### AccountingPolicy · 会计政策

(companyId, ledgerId, policyId, revision) 唯一标识不可变政策版本。revision 为正整数。validFrom、validTo 为闭区间，须覆盖整个月。scale 为非负整数，rounding 首版支持 HALF_UP 和 HALF_EVEN，显式映射到 Decimal 同名舍入模式。无政策、版本冲突或不支持的舍入方式均阻断。专业方法、分配策略和科目映射另由模块读取外部配置。

```json
{"schemaVersion":"efs/accounting-policy/v1","companyId":"demo-01","ledgerId":"ledger-001","policyId":"local","revision":1,"validFrom":"2026-01-01","validTo":"2026-12-31","scale":2,"rounding":"HALF_UP"}
```

### ChartOfAccounts · 科目表

(companyId, ledgerId, periodId, chartId, revision) 唯一，revision 为正整数。periodId 指定当期快照。accounts 非空，按 code 升序且编码唯一。每项含编码、显示名、是否启用 enabled、是否允许直接记账 postable，后两项为布尔值。传入快照须适用于当期，期内变更无法用单一快照表达时阻断。不得凭编码前缀推测可记账性。科目分类、余额方向、结转属性等以后放在模块自有的版本化科目属性配置中，按相同账套、期间、科目快照版本和 code 关联，参与计算时由 source 摘要覆盖；本期不向公共科目条目加字段或推断属性。

```json
{
  "schemaVersion":"efs/chart-of-accounts/v1","companyId":"demo-01","ledgerId":"ledger-001","chartId":"main","revision":1,"periodId":"2026-12",
  "accounts":[
    {"code":"001","name":"示例甲","enabled":true,"postable":true},
    {"code":"002","name":"示例乙","enabled":true,"postable":true}
  ]
}
```

### AccountingPeriod · 会计期间

(companyId, ledgerId, periodId) 唯一。startDate、endDate 必须是该自然月首尾日，含边界。status 为 open 或 closed，只有 open 可以生成新候选。期间状态来自外部资料，不随程序运行改变。

```json
{"schemaVersion":"efs/accounting-period/v1","companyId":"demo-01","ledgerId":"ledger-001","periodId":"2026-12","startDate":"2026-12-01","endDate":"2026-12-31","status":"open"}
```

## 3. 来源与身份

每个结果只覆盖一个可以独立重算的业务单元。module 为稳定的业务类型，sourceSystem 为来源命名空间，sourceId 是该空间内稳定的业务对象或约定批次编号。模块需固定批次粒度和拆分规则。缺少可靠编号时要求补录，禁止按文件名、行号或本次执行时间补造。

下面的 fixture 是虚构模块输入，仅用于说明从原始资料提取的计算字段。它不定义第七份公共对象。来源材料须保留稳定编号、映射与其他影响计算的配置，排除展示摘要和文件路径等无关字段。本例的 sourceSystem、sourceId 须与记录一致，amount 对应明细原值，两个编码分别对应借贷行。

```json
{"companyId":"demo-01","ledgerId":"ledger-001","periodId":"2026-12","sourceSystem":"fixture","sourceId":"batch-01","amount":"10.005","debitCode":"001","creditCode":"002"}
```

定义 H(x) 为对规范 JSON 的 UTF-8 字节计算 SHA-256。规范方式等同于 Python json.dumps 的 sort_keys=True、ensure_ascii=False、separators=(',', ':')、allow_nan=False，末尾无换行。只允许字符串、整数、布尔值以及相应数组和对象，保留数组顺序。例中各摘要均按此方法计算。

- businessId = H([ "efs-key-v1", companyId, ledgerId, periodId, module, sourceSystem, sourceId ])。固定位置数组消除拼接歧义。该值跨执行稳定，不含摘要文字、名称、行序、金额、策略版本、运行时间、路径和执行 ID。
- 一个业务单元可生成多个候选，slot 为稳定用途标识。逻辑凭证键为 (businessId, slot)，单次实例 voucherId 为 executionId 与 slot 用斜线连接。不可按数组位置分配 slot。变更候选拆分方式需复核整个业务单元。
- evidence 按 role 升序排列，每个角色唯一，每项为 role 和规范对象的 sha256。必有 chart、company、period、policy、review、source。需要前序时增加 opening 或 previous，二者互斥。EFS-01 对此类前序材料校验摘要以及同企业、账套、本位币和模块的标识字段（companyId、ledgerId、currency、module）；快照内容和相邻关系在 EFS-02 验证。新增计算配置须纳入 source，不得遗漏。证据通过角色和摘要在本次随附材料中定位，禁止存绝对路径或密钥。
- inputSha256 = H([ "efs-input-v1", businessId, currency, moduleVersion, 参与计算的证据数组 ])。数组沿用 evidence 中除 company 和 review 以外的所有项，企业身份和币种已显式纳入。显示名与财务复核信息不影响计算指纹。moduleVersion 标识计算实现版本，影响结果的公共实现升级也必须更新它。政策和科目版本、来源或前序变化触发复核。

review 为本次判定采用的月末专用材料，不新增公共 Schema。下面是首次处理时的 `review.json` 和 `review-evidence.json`；显式历史 `history.json` 为 `[]`。完整输入、其他情形及依据字段见第五节。

```json
{"companyId":"demo-01","ledgerId":"ledger-001","businessId":"9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb","asOf":"2026-12-31T10:00:00Z","validUntil":"2026-12-31T10:00:01Z","basisRef":{"id":"fixture-check-01","sha256":"da63d5f642bb3ceb88db7c5622c6d16ee6d1dc610f1af27b50e50a213d026485"},"historyComplete":true,"historyExecutions":[],"financialStatus":"unposted","withdrawals":[]}
```

```json
{"fixture-check-01":{"kind":"basis","companyId":"demo-01","ledgerId":"ledger-001","businessId":"9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb","asOf":"2026-12-31T10:00:00Z","validUntil":"2026-12-31T10:00:01Z","historyComplete":true,"historyExecutions":[],"financialStatus":"unposted","inTransit":false}}
```

## 4. Voucher 与 ExecutionRecord 的组合样例

以下为完整 MonthEndResult。取 candidateVouchers[0] 即独立 Voucher 正例，取 executionRecord 即独立 ExecutionRecord 正例。拆分交付时须保证内容相同。计算明细展示一个从原值到定额的过程，不代表具体业务政策。

```json
{
  "schemaVersion":"efs/month-end-result/v1",
  "details":[
    {"detailId":"d1","rawAmount":"10.005","amount":"10.01","roundingDelta":"0.005","slot":"main"}
  ],
  "candidateVouchers":[{
    "schemaVersion":"efs/voucher/v1","status":"candidate",
    "companyId":"demo-01","ledgerId":"ledger-001","periodId":"2026-12","date":"2026-12-31","currency":"CNY",
    "module":"fixture","sourceSystem":"fixture","sourceId":"batch-01",
    "businessId":"9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb",
    "executionId":"00000000-0000-4000-8000-000000000001","slot":"main",
    "voucherId":"00000000-0000-4000-8000-000000000001/main","summary":"虚构校验样例",
    "entries":[
      {"accountCode":"001","side":"debit","amount":"10.01"},
      {"accountCode":"002","side":"credit","amount":"10.01"}
    ]
  }],
  "issues":[],
  "executionRecord":{
    "schemaVersion":"efs/execution-record/v1","executionId":"00000000-0000-4000-8000-000000000001",
    "companyId":"demo-01","ledgerId":"ledger-001","periodId":"2026-12","module":"fixture","moduleVersion":"1.0.0",
    "sourceSystem":"fixture","sourceId":"batch-01",
    "businessId":"9580e30ca40dc2dc817bd8247889ffc8c723acebe008b5158afea980c739f2bb",
    "inputSha256":"4861baa44ea93f1f165d6b8cd5958f3b360986f79caef03a2716059409a85054",
    "outputSha256":"fa817ab5264c384628d4088913b45408bb66e7487a0846825634ef805791713e",
    "startedAt":"2026-12-31T10:00:00Z","finishedAt":"2026-12-31T10:00:01Z",
    "status":"success","decision":"new",
    "evidence":[
      {"role":"chart","sha256":"21f5cef7eaf39b153f70787422eabb926ea6571e7116bb41a9a96d50c626c03d"},
      {"role":"company","sha256":"ac1b2843fe11ee77bd024a7b1aaead550659dbf8ff5fe3497e8637d9bb08235e"},
      {"role":"period","sha256":"eec0ea061ad371a5d26a829f7ecfc02e3d16eb0c0fe16409cf3cfa2945d211c8"},
      {"role":"policy","sha256":"7be40de9a8de2af7dab3338991de41ded8f65a3705c08d67a80695d309115c7f"},
      {"role":"review","sha256":"d0768919ff576a77ff2675b809a55111bb34acee0edde28fd3bcad4690846eda"},
      {"role":"source","sha256":"0b26e450156c58fcd80b3b04ffed1cfd90b71a4083aef2a9adf84ff5fd931521"}
    ]
  }
}
```

### Voucher · 候选凭证

- status 仅允许 candidate，拒绝 posted、正式凭证号和入账标记。summary 为展示摘要。date 为凭证日期。企业、期间、币种、来源、业务键、执行 ID、slot 与 voucherId 依前三节及同次记录核对。单独加载时必须提供对应上下文才能判定可用。
- entries 至少两行，每行仅含 accountCode、side 和 amount。side 取 debit 或 credit，每行金额严格大于零，方向不靠正负号表达。至少各有一条借方、贷方。查当期科目表，拒绝不存在、停用或禁止直接记账的编码。按编码文本匹配。
- 首版仅支持无辅助维度的普通正金额借贷。发现源资料、科目要求或既有凭证依赖客户、项目等辅助维度，或必须采用红字凭证时，适配方应明确阻断并记录问题；不得丢维度、把红字改成正数换方向或伪造普通分录。公共凭证拒绝辅助字段、红字标记、负金额和未知字段。不以没有字段推断真实来源不需要辅助核算或红字。
- 所有上下文 companyId、ledgerId 一致，期间和科目快照一致，日期落在本期，币种与 Company 相同，政策覆盖当期且期间开放。借贷各自求和后必须精确相等，不设容差。已关闭期间的既有材料可依据原快照解析复核，禁止以当前关闭期间生成候选。
- 建议用不可变数据对象表示凭证与有序分录。严格解析 → 验证上下文 → 构造候选 → 显式转为 JSON 字典。反序列化走相同校验，不重新分配 ID，不改变分录顺序，不隐式量化。往返比较对象值与规范 JSON，不能丢字段。

### 精度与尾差

金额仅从字符串构造 Decimal。按输入有效位数、小数位和加总项数配置足够的局部精度，避免继承全局上下文造成静默舍入。超出支持范围明确拒绝。中间计算保留原值，只有生成定额时按政策量化。若读取的候选精度不符，直接拒绝。

明细的 roundingDelta = amount − rawAmount，保留差值的精确小数位，零使用 "0"。两笔 "0.005" 在 scale=2、HALF_UP 时逐笔为 "0.01"、"0.01"，合计原值量化为 "0.01"，待分配差额为 "-0.01"。公共层只报告差额，禁止默认塞给末行或补平科目。缺少外部归属规则且要求按总额分配时阻断。专业模块以后负责确定分配对象及记录分配依据。量化为零的明细可保留，不得生成零额分录。

### ExecutionRecord · 单次执行

- startedAt、finishedAt 是起止时间，结束不得早于开始。身份字段与第三节一致，记录所属企业、期间、来源和算法版本。每个候选必须绑定本次执行，且可由凭证定位记录、由记录定位具体证据。证据不含原始资料，复核时须一同提供原件或对应规范投影。
- outputSha256 = H([details, candidateVouchers, issues])，排除记录自身，避免循环。它校验本次内容，包含凭证实例 ID，不能代替输入指纹防重。摘要只用于一致性检查，不能证明操作者身份或抵抗整套文件被替换。
- status 仅表达计算执行结果，decision 表达重跑判定。previousExecutionId 在 duplicate、conflict、replace 时必填，其他情况禁止提供。该字段指向同一业务的原执行或获准替代的撤回末版，且不同于本次 ID。与前期快照引用分开处理。每次可识别尝试均保留独立记录，不能覆盖旧记录。

### MonthEndResult · 月末组合结果

根字段为 schemaVersion、details、candidateVouchers、issues、executionRecord，结果状态唯一来源为 executionRecord.status。所有数组必填，允许按下表为空。

- details 每项以 detailId 在本次内唯一标识计算行，包含非负原值 rawAmount、量化后 amount 和有符号的 roundingDelta。可选 slot 指向本结果中的一个候选，每张候选至少有一条对应明细。无凭证的明细省略 slot。具体计算依据由来源证据及版本化模块输入给出。
- candidateVouchers 的各项引用 Voucher。slot 与 voucherId 在本次分别唯一。一项校验失败则整单阻断，不输出部分可用候选。
- issues 每项必含 code、severity、path、message，分别表示稳定错误码、warning 或 blocking、指向相关输入或结果的 JSON Pointer 和脱敏说明。可选 detailId 如存在须能解析。阻断优先级最高。
- executionRecord 引用 ExecutionRecord。记录、明细、凭证和错误的引用须完整。示例警告为 `{"code":"REVIEW_REQUIRED","severity":"warning","path":"/details/0","message":"请复核尾差依据","detailId":"d1"}`。

| status | 条件 | 候选与使用边界 |
|---|---|---|
| success | 无异常 | 新结果可供复核。无应生成金额时允许空数组并保留原因明细 |
| warning | 至少一个 warning，无 blocking | 可展示通过校验的候选，需人工复核，不能自动承接 |
| blocked | 至少一个 blocking | candidateVouchers 必须为空，不发布后续状态，保留可核对的明细和错误 |

输入连身份或必要证据都无法建立时，在创建业务结果之前拒绝，返回脱敏错误码和字段路径。不能伪造 ID、摘要或空企业来凑齐记录。能够建立身份和证据后的业务校验失败则输出 blocked。任何状态都不表示已记账。

## 5. 财务处理状态与重跑契约

### 5.1 输入与证据

只读核验按原执行快照检查一致性，不生成新执行或新决策。判定接口显式接收工作区绑定、当前上下文及来源、拟判定执行的 ID 和起始时间、`review`、`reviewEvidence`、`history`。离线样例中后三者对应 `review.json`、`review-evidence.json`、`history.json`。所有材料从调用者传入，不搜索账簿、文件目录、审批系统或上次执行。月末专用输入适用第一节的结构关闭和严格加载规则，由月末 Python 校验。

- `review` 必填字段及空历史实例见第三节。`historyExecutions` 是按 `executionId` 升序的唯一项数组，每项为 `{ "executionId": UUID, "sha256": H(完整原 MonthEndResult) }`。`withdrawals` 是按 `executionId` 升序的唯一项数组，每项为 `{ "executionId": UUID, "ref": 引用 }`。仅存在有效版本时提供 `currentExecutionId`；只有申请替代时提供 `replacementRef`。`asOf`、`validUntil` 是依据声明的 UTC 核对点和有效截止，要求 `asOf <= startedAt <= validUntil`，且提供的历史均在 `asOf` 前或当时结束。没有默认有效期限。
- `history` 是显式数组，每项为 `{ "result": 原 MonthEndResult, "materials": { "chart": 原 ChartOfAccounts, "company": 原 Company, "period": 原 AccountingPeriod, "policy": 原 AccountingPolicy, "review": 原 review, "source": 原来源, "reviewEvidence": 原复核依据表 } }`；按原执行 evidence 可另带 `opening` 或 `previous`。无须递归内嵌原 history。检查原结果与原上下文（政策、科目和显示名可与当前不同）、身份、证据及输入输出摘要，核对原执行自己的决策结构和历史链引用；不以当前资料复算原财务事实。历史不得含本次执行、重复 ID 或其他业务；当前依据与实际提供的历史条目及摘要必须逐项相等。`historyComplete` 表示外部声称截至 `asOf` 查全了该业务所有执行、候选流转和正式账簿依据。空数组自身不能证明首次处理。
- `reviewEvidence` 是以稳定引用 ID 为键的对象。引用结构统一为 `{ "id": 单段 ID, "sha256": H(该依据对象) }`。程序在显式表中解析引用并验摘要、种类和 `companyId`、`ledgerId`、`businessId`；引用对象不是文件路径。下述各种依据对象都必含 `kind` 及上述三个身份字段。对当前复核只消费其引用的对象，不从其他表项补全依据。
- `basisRef` 指向 `kind: "basis"`，另含与 review 完全一致的 `asOf`、`validUntil`、`historyComplete`、`historyExecutions`、`financialStatus`，按下表附状态字段。`review` 的散列因这些引用或核对时点变化而变，但它们不进入计算指纹。
- 撤回引用指向 `kind: "withdrawal"`，另含匹配条目的 `executionId` 和 `withdrawnAt`。它表示外部已核实该执行的全部候选均撤回或不可使用，时间不早于该执行结束，且不晚于 `asOf`。撤回只能引用已产出候选的有效版本记录。
- `replacementRef` 指向 `kind: "replacement"`，另含 `previousExecutionId`、`newInputSha256`、`withdrawalRef` 和 `authorizedAt`。由外部明确允许用指定新输入替代指定原版；引用须等于该旧版在 `withdrawals` 中的 `ref`，授权时间不早于撤回且不晚于 `asOf`。旧版须确认未入账、无在途。无替代依据或已提供但不指向本次替代条件时不得生成候选；悬空、摘要不符或自相矛盾的依据按证据损坏拒绝。

financialStatus 只表示截至复核时点的财务事实。它独立于 success、warning、blocked 和候选状态。后续变化追加复核证据，不修改原始结果。

| financialStatus | 确认条件 |
|---|---|
| unknown | 不附状态字段。证据不足、仅部分入账、存在未核实冲销或结果不明。禁止生成和承接 |
| unposted | 依据须有 `inTransit: false`，表示已核对正式账簿及候选流转，明确未入账且无在途提交。无本地文件不足以确认 |
| posted | 依据须有 `postingRef` 引用，指向 `kind: "posting"`。必须提供后述已正式过账的规范投影。仅导入、审批或生成候选均无效 |
| notRequired | 依据须有非空 `reason`，禁止据此新发候选。历史有效版若已有候选，不得用此状态按同指纹判重复 |

`posting` 对象另含 `executionId`（对应当前有效原版）、`postedAt`（在原执行结束与 `asOf` 之间）、`periodId`、`currency`、非空且不重复的 `voucherNumbers`（正式凭证号文本）和非空 `entries`。`entries` 每项为 `{ "slot", "accountCode", "side", "amount" }`，`amount` 为原政策同精度正数，`side` 为 debit 或 credit。它是外部对正式账簿或可核验已过账回执所作的完整净额投影，按原候选 slot 归集，覆盖全部关联凭证、确认调整和冲销。程序核对身份、时间、期间、币种、凭证号列表，并在相同指纹时以 `(slot, accountCode, side)` 分组精确加总，与原候选逐项比较，不能只核对凭证总额。正式证据合规但指纹变化时冲突，无需计算新应计差额。将存在未核实调整或冲销的情形提交为 `unknown`。

### 5.2 当前版本与决策顺序

先查入口身份和本次必需证据。无法建立当前工作区绑定、业务身份或本次记录所需证据（例如根本未提供 `review` 或 `history`，或无法从原始 JSON 解析）时返回入口错误。已可建立本次记录，但历史缺件、依据引用坏损或内容互相矛盾时返回 `rejected`、`blocked`。`rejected` 不带 `previousExecutionId`。检查依据完整性与有效期、关账状态和 `unknown`，再比较指纹。

在历史中，`new`/`replace` 且 `success`/`warning` 的记录是版本节点。只允许一条链：首版为 `new`，成功替代链接到较早的版本节点，该节点须有当前核实的撤回依据；重复、冲突和失败尝试不成为节点，其 `previousExecutionId`（若契约要求）必须指向较早节点。历史成功替代须保留原复核材料中的替代和撤回依据。不存在记录、存在悬空、循环、分叉或多个首版时不得猜测有效版本；无记录只能按已核实首次处理规则判断。链末若未撤回，`currentExecutionId` 必须正好指向该末版；若链为空或末版已撤回，必须省略该字段。撤回末版只可用于改变指纹的授权替代。其他条件按下表：

下表仅在有足够材料形成记录时使用。关闭期间或不确定证据优先阻断。缺少必需材料无法形成记录时按第四节入口拒绝。

| 条件 | decision 与结果 | 后续动作 |
|---|---|---|
| 历史完整，确认 unposted 或 notRequired，且历史为空或仅含已核实从未产出候选的阻断记录 | new，按本次校验决定状态 | unposted 允许生成首版。notRequired 仅记录无需入账的明细 |
| 同一业务、同一输入指纹、已有唯一有效结果且与财务事实相符 | duplicate，沿用原 success 或 warning | `unposted` 须无在途；`posted` 须与原候选净额一致；`notRequired` 须无原候选。新 executionId，引用原执行。本次明细和候选均空；若原为 warning 则本次仅给出一个指向 `/executionRecord/previousExecutionId` 的复核警告 |
| 指纹变化，末版候选全部确认 unposted，已获明确重算授权且候选已撤回或确认不可再使用 | replace，重新校验 | 核对 `replacementRef`，沿用 businessId，新建执行和实例，保留旧版及替代关系。失败不得激活新版或恢复已撤回候选 |
| 指纹变化，已 posted 或不满足替代条件 | conflict，blocked | 引用原执行，未入账时待补替代依据，已入账时进入差额复核。均不得再发全额候选 |
| 期间关闭、unknown、证据损坏、历史不完整、已入账但缺原执行、同指纹结果与账务不符、多个相互冲突的有效版本或结果不明 | rejected，blocked | 不取最新文件猜测结论，不生成候选。补齐证据后重新判断 |

同指纹但末版已撤回时 `rejected`；指纹变化且有末版但缺少替代条件时 `conflict` 并引用末版，含末版已撤回但无授权的情形。执行 ID 每次更新，摘要变化不改变业务身份，不得因金额改变而另造来源编号。

### 5.3 复核示例

下表是在第三节首例上应用的确定变体。记 `A` 为第四节原成功结果，`B` 为自 A 成功替代的结果。`历史 [A]` 表示传入 A 及其原材料、并以 `{executionId: A.executionId, sha256: H(A)}` 更新 review 和 basis 的 `historyExecutions`，其余历史同理；每次新执行使用新的 UUID 和起止时间，复核时点更新为不早于相关历史结束及依据事件，更新 basis 引用及 review 摘要。下列 JSON 展示增量字段，`A`、`B`、`NEW_HASH` 和引用散列用实际值展开，引用对象均带 5.1 的共同身份字段；所有替代场景假定新计算通过，单列失败例外。

| 情形 | 输入变体 | 判定 |
|---|---|---|
| 已核实首次处理 | 第三节原件和显式 `[]` | `new` |
| 已核实未入账 | 历史 `[A]`，review 增加 `{"currentExecutionId":"A"}`，basis 保持 `unposted` 和 `inTransit:false` | 原输入 `duplicate`；指纹变了且无授权 `conflict` |
| 正式入账 | 历史 `[A]`，当前为 A。将 review 和 basis 的状态改为 `posted`，basis 移除 `inTransit` 并添加 `postingRef`，指向下列正式凭证投影 | 原输入与净额相符 `duplicate`；新指纹 `conflict`；净额不符但同指纹 `rejected` |
| 候选已撤回 | 历史 `[A]`，复核仍为 `unposted`，省略 `currentExecutionId`，加 `withdrawals:[{"executionId":"A","ref":{"id":"withdraw-a","sha256":"H(撤回依据)"}}]` | 同指纹 `rejected`；变化无授权 `conflict` |
| 获准替代 | 上一行并且改变指纹，review 增加 `replacementRef`，指向下列替代依据 | `replace`，`previousExecutionId=A`；业务校验失败则 `replace`/`blocked`，无新版本 |
| 替代后的当前版本 | 历史 `[A,B]`，保留 A 的撤回条目，设置 `currentExecutionId=B`，不传本次替代授权；B 原结果记录 `replace` 和 `previousExecutionId=A` | B 相同指纹 `duplicate`，引用 B |
| 历史不全或缺件 | `historyComplete:false`（basis 同步更新），或声明历史条目 A 但传 `[]` | `rejected`/`blocked`；整个 `history` 参数省略则入口错误 |

```json
{"kind":"posting","executionId":"A","postedAt":"2026-12-31T10:01:00Z","periodId":"2026-12","currency":"CNY","voucherNumbers":["FI-0001"],"entries":[{"slot":"main","accountCode":"001","side":"debit","amount":"10.01"},{"slot":"main","accountCode":"002","side":"credit","amount":"10.01"}]}
```

```json
{"kind":"withdrawal","executionId":"A","withdrawnAt":"2026-12-31T10:02:00Z"}
```

```json
{"kind":"replacement","previousExecutionId":"A","newInputSha256":"NEW_HASH","withdrawalRef":{"id":"withdraw-a","sha256":"H(撤回依据)"},"authorizedAt":"2026-12-31T10:03:00Z"}
```

**差额复核。** 按相同口径逐项比较新应计额与正式账簿已入账净额，净额含已确认调整和冲销。差额为零保留复核依据，不生成凭证。非零须另经授权，引用原业务、原执行、正式凭证、新指纹、差额依据及获准调整期间。后续调整以原业务与稳定调整单号关联防重，再次处理前重核累计净额。不得覆盖原账、自动反结账或重发全额。EFS-01 仅规定处理边界，不实现差额计算业务或生成调整凭证。

EFS-01 校验显式材料的内部一致性；外部复核人负责确认账簿事实、撤回与授权的真实性、完整性和有效期。散列、ID、文件名及布尔声明都不能证明操作者身份、实际过账或全局唯一性。只有已确认的 posted 或 notRequired 才可能满足[跨月生效条件](EFS-01-architecture.md)，本次执行不更新快照，也不实现持久化状态机、审批或账簿查询。
