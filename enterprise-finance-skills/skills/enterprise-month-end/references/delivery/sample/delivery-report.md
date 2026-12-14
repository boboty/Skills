# 月末结果交付报告（只读展示）

> 由 `delivery_convert.py` v1.3.0 从五个入口的真实输出生成；只读、不重算、不导入、不登账、不审核、不结账。

## 1. 任务与范围

| 项目 | 值 |
|---|---|
| 任务 | 10 |
| 标题 | EFS-A03：标准输出与结果交付 |
| 任务 ID | 01M9S3G61TC3R8PTK7WQ12S3HM |
| 基线提交 | d10e88d023f177f0d5ec6aa19c12588cca7f334d |
| 范围 | 五模块结果展示与交付（只读、不重算、不导入、不登账、不审核、不结账） |
| 运行次数 | 8 |
| 不适用动作数 | 11 |

## 2. 身份与边界

| 企业 companyId | 账套 ledgerId | 本位币 | 期间 periodId |
|---|---|---|---|
| demo-joint-01 | ledger-joint-001 | CNY | 2026-12 |

- 身份只来自显式工作区绑定与引擎输出，不由显示名、路径或文件名推导。
- 候选凭证 `status=candidate`，不是正式凭证；不出现正式凭证号。
- **离线转换/核对永不生成或核准“已确认入账”**；该状态只能由宿主在另行取得授权的独立权威来源确认后自行组织展示。
- 清单中的本地确认（若有）只作为提交复核材料，不参与状态抬升。
- 预测余额、快照内容与候选金额都不是正式账簿事实。

## 3. 展示状态图例（七种）

| 状态 | 定义 |
|---|---|
| 已计算 | 引擎已按显式政策完成确定性计算并产出结果，但本次没有候选凭证需要交付（如金额为零或无可结转余额）；不代表已入账。 |
| 待复核 | 执行成功但存在 warning、尾差（roundingDelta 非零）或未决事项；候选与明细不得直接交付，须人工复核。 |
| 已生成候选 | 已生成 status=candidate 的候选凭证，等待外部复核与权威确认；候选不是正式凭证，也不是入账事实。 |
| 已确认入账 | 仅由宿主在另行取得授权的独立权威来源确认后自行组织展示；离线转换与核对**永不**生成、核准或渲染该状态。 |
| 无需处理 | 引擎明确判定本期无需计提/无发生（如 not-started / not-scheduled / expired）且没有候选，无需外部确认。 |
| 阻断 | 存在 blocking 问题或 conflict/rejected 判定；候选必须为空，不能继续，须先解决阻断原因。 |
| 不适用 | 当前安装包内没有该动作的可执行引擎（外部系统职责或尚未实现）；不得调用，也不得生成候选。 |

## 4. 五模块总览

| 模块 | module | 动作 | 对象 | 专业状态 | 执行状态 | 决策 | 展示状态 | 候选数 | 来源系统 |
|---|---|---|---|---|---|---|---|---|---|
| 固定资产折旧 | fixed-asset-depreciation | EFS-ACT-01 | asset-joint-01 | accrued | success | new | 已生成候选 | 1 | asset-ledger |
| 无形资产摊销 | generic-amortization | EFS-ACT-02 | intangible-joint-01 | amortized | success | new | 已生成候选 | 1 | amortization-ledger |
| 工资及单位承担计提 | payroll-accrual | EFS-ACT-04, EFS-ACT-05 | payroll-joint-2026-12-01 |  | success | new | 已生成候选 | 2 | payroll-fixture |
| 周期性费用计提 | periodic-expense-accrual | EFS-ACT-06 | expense-item-joint-01 | accrued | success | new | 已生成候选 | 1 | periodic-accrual-book |
| 损益结转 | profit-close | EFS-ACT-07 | profit-close-2026-12 | balanced | success | new | 已生成候选 | 4 | profit-close |
| 损益结转（未确认调整阻断样例） | profit-close | EFS-ACT-07 | profit-close-2026-12 |  | blocked | new | 阻断 | 0 | profit-close |
| 损益结转（零余额无需结转样例） | profit-close | EFS-ACT-07 | profit-close-2026-12 | balanced | success | new | 已计算 | 0 | profit-close |
| 工资计提（量化到零待复核样例） | payroll-accrual | EFS-ACT-04, EFS-ACT-05 | payroll-joint-2026-12-01 |  | warning | new | 待复核 | 0 | payroll-fixture |

## 5. 分模块明细

### 5.1 固定资产折旧（`depreciation-2026-12`）

**展示状态：已生成候选**

状态依据：
- candidateVouchers=1 且状态为 candidate
- 没有 warning、blocking 或非零尾差
- 离线展示不据此声称已确认入账

| 项目 | 值 |
|---|---|
| module | fixed-asset-depreciation |
| moduleVersion | 1.0.0 |
| 入口 | scripts/enterprise_month_end.py |
| 动作 | EFS-ACT-01 |
| 对象 | asset-joint-01 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | asset-ledger / asset-joint-01 |
| businessId | 8e4f04352a6d063010892176ea6600e527ee04ac76a59bb15965ea6d1df2c923 |
| executionId | 00000000-0000-4000-8000-000000000201 |
| 执行状态 / 决策 | success / new |
| inputSha256 | 2cffd81b78931fe550e1db7187bc7a1c01537116d57dd4d6243fc0ee31fb4fa2 |
| outputSha256 | 2791f0273d6e1c93bcdf4c373b5c75a1d6fea02869761d047fa3cb1e78ce0531 |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1900.00 | 1900.00 | 0 | dep-production |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| cumulativeDepreciation | 20900.00 |
| isFinalMonth | False |
| monthlyDepreciation | 1900.00 |
| monthsDepreciated | 11 |
| netBookValue | 99100.00 |
| periodDepreciation | 1900.00 |
| remainingMonths | 49 |
| tailTopUp | 0 |

**候选凭证（`status=candidate`，不是正式凭证）**

- `虚构固定资产折旧计提 asset-joint-01` slot=`dep-production` voucherId=`00000000-0000-4000-8000-000000000201/dep-production` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 5101 | 1900.00 |
| credit | 1602 | 1900.00 |

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | ffbde3e01668f797b540cecdc99b4e7f8cfe30444fb3d3a73cd3e31c447268ae |
| opening | 274a988d9fc4ce40f9869a2bb8e6113321cef9bdca968628db42ed5dadc0ecd2 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 95ff191395bb046280085d30ebc92caf0062e422ee1408195f9c253caa35b307 |
| source | d1b7ee6da252f687eb165bc901deaa8cc439169597d04b05981bc8d757b6346e |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| result | raw/depreciation/month-end-result.json | 9fb96e16d7fdb745bc7fd0967e128af9e8d78acc15a3b12a8b0dae741ff32d01 | 2201 |
| professional | raw/depreciation/depreciation-result.json | ec33f039bc53ead0caebef94b7997937a871ed2402012537373c65f845adb871 | 1135 |
| executionRecord | raw/depreciation/execution-record.json | 6e87515c585684b9ce6530ddb10c0f728c6aadc0e1d3e094c93f6d87b3373f97 | 1316 |
| voucher | raw/depreciation/voucher.json | 085367321b1c76fc71d84a723715e06e74bcb0bb03d4ee33fcdef359b7cec9a8 | 674 |
| snapshot | raw/depreciation/snapshot-draft.json | 63e8bf7307c285a61a7d511630e77de3d2d5e045da2f29eae4460a7c5fdaeba2 | 740 |
| summary | raw/depreciation/summary.txt | 6e86b88c831291e9caed007640b6001557c9c0bc097d5c19da33eec5e22dabdd | 184 |

### 5.2 无形资产摊销（`amortization-2026-12`）

**展示状态：已生成候选**

状态依据：
- candidateVouchers=1 且状态为 candidate
- 没有 warning、blocking 或非零尾差
- 离线展示不据此声称已确认入账

| 项目 | 值 |
|---|---|
| module | generic-amortization |
| moduleVersion | 1.0.0 |
| 入口 | scripts/amortization_cli.py |
| 动作 | EFS-ACT-02 |
| 对象 | intangible-joint-01 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | amortization-ledger / intangible-joint-01 |
| businessId | 9dd394940ab9fdb80ac4eaa49361058efe6a562aa1dcbbd335652a9a761a0c90 |
| executionId | 00000000-0000-4000-8000-000000000202 |
| 执行状态 / 决策 | success / new |
| inputSha256 | 5707b65d1e38e28f4635f0de4e74d5303732b09c82da97ee36cae446345ad9c8 |
| outputSha256 | eb7d2fe7ee99e2d4e42ad2b0c8a6639bcf6a1547011dda6627b1992cdb08be47 |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1000.00 | 1000.00 | 0 | amort-operations |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| cumulativeAmortization | 11000.00 |
| isFinalMonth | False |
| monthlyAmortization | 1000.00 |
| monthsAmortized | 11 |
| netCarryingAmount | 25000.00 |
| periodAmortization | 1000.00 |
| remainingMonths | 25 |
| tailTopUp | 0 |

**候选凭证（`status=candidate`，不是正式凭证）**

- `虚构通用摊销计提 intangible-joint-01` slot=`amort-operations` voucherId=`00000000-0000-4000-8000-000000000202/amort-operations` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 6602 | 1000.00 |
| credit | 1702 | 1000.00 |

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | ffbde3e01668f797b540cecdc99b4e7f8cfe30444fb3d3a73cd3e31c447268ae |
| opening | 9f2dcaadc569ab5834138a1ce40ef28e7ce3120c75ff242b828273795306ce45 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | d00aaa4e47e4ed0ab3c73362a1625f90ae3be15c71a7bbc032a47e00b08cad16 |
| source | 86f5ab2ff9148dbbc8a81fde8d0469af021e109245e01a25e97ab20feffb5213 |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| result | raw/amortization/month-end-result.json | 6041c34b69f100479673a349622963ad192ac357919a6751e0310e51ab3a9b33 | 2222 |
| professional | raw/amortization/amortization-result.json | 7132e91bd2b650a64a554341541c1c12c0b9da05abf5a8206e44d3ec5e5f975f | 1197 |
| executionRecord | raw/amortization/execution-record.json | 2e986a0a02af61ae764125a6195d8ce6e34a0fb41d4a020bf257e26a27750d7c | 1324 |
| voucher | raw/amortization/voucher.json | 65dbaa44e810a585c6b7792984421bc5ff349be82c758d443b48ccbf38f49c2d | 685 |
| snapshot | raw/amortization/snapshot-draft.json | d398fe495119f6116a76ee8246a4a8e0a7f9198c4685b5d2a98449b640a36474 | 771 |
| summary | raw/amortization/summary.txt | c1e9ee73844fbfeb8b338e0fdaa66cebd61a8a4e282219367a00135b50f74188 | 184 |

### 5.3 工资及单位承担计提（`payroll-2026-12`）

**展示状态：已生成候选**

状态依据：
- candidateVouchers=2 且状态为 candidate
- 没有 warning、blocking 或非零尾差
- 离线展示不据此声称已确认入账

| 项目 | 值 |
|---|---|
| module | payroll-accrual |
| moduleVersion | 1.0.0 |
| 入口 | scripts/payroll_accrual.py |
| 动作 | EFS-ACT-04, EFS-ACT-05 |
| 对象 | payroll-joint-2026-12-01 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | payroll-fixture / payroll-joint-2026-12-01 |
| businessId | 2bf1ad22476ecfd9805472bc40700641e98b509d4d47e0c34b55e4cef54d68a8 |
| executionId | 00000000-0000-4000-8000-000000000203 |
| 执行状态 / 决策 | success / new |
| inputSha256 | c45c6459fa2dac926e7dcb1fb50852129716f4b685acc3f43c7339ea160c5d46 |
| outputSha256 | 56797e45c4a664842f4f55ea5a7a810113a94c09d2a47cf51a7ed0d2a178a7dd |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| payroll:gross:dept-prod:PRODUCTION | 120000.00 | 120000.00 | 0 | wages |
| payroll:employer-si:dept-prod:PRODUCTION | 19200.00 | 19200.00 | 0 | employer |
| payroll:employer-hf:dept-prod:PRODUCTION | 9600.00 | 9600.00 | 0 | employer |
| payroll:personal-si:dept-prod:PRODUCTION | 12600.00 | 12600.00 | 0 |  |
| payroll:personal-hf:dept-prod:PRODUCTION | 9600.00 | 9600.00 | 0 |  |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| candidateCount | 2 |
| detailCount | 5 |
| note | 本模块没有独立专业汇总证据；金额与状态以原始结果为准。 |

**候选凭证（`status=candidate`，不是正式凭证）**

- `工资计提` slot=`wages` voucherId=`00000000-0000-4000-8000-000000000203/wages` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 5101 | 120000.00 |
| credit | 2201 | 120000.00 |

- `单位承担社保公积金计提` slot=`employer` voucherId=`00000000-0000-4000-8000-000000000203/employer` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 5101 | 28800.00 |
| credit | 2202 | 19200.00 |
| credit | 2203 | 9600.00 |

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | 3154dffb6b43e92f42085b50f5b783105b9b2575f38a8f5c5cd5edc36d0f0de6 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 7e5130e97eb8b648d503d31cc5bac29af5a9a7e559246b8f8d6423d843c1ced5 |
| source | 792115bfa22f46cc550bd06806b643c9d776271305204cf24e7e2f1563272cd5 |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| result | raw/payroll/result.json | 1aaa8f85b442b3f6a7f0c323eb6d8fe397c4deb445157e6b812ce90481f3ed20 | 4451 |

### 5.4 周期性费用计提（`periodic-2026-12`）

**展示状态：已生成候选**

状态依据：
- candidateVouchers=1 且状态为 candidate
- 没有 warning、blocking 或非零尾差
- 离线展示不据此声称已确认入账

| 项目 | 值 |
|---|---|
| module | periodic-expense-accrual |
| moduleVersion | 1.0.0 |
| 入口 | scripts/periodic_accrual.py |
| 动作 | EFS-ACT-06 |
| 对象 | expense-item-joint-01 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | periodic-accrual-book / expense-item-joint-01 |
| businessId | 56b18735f5be5899e5d6a334ef2619ca98c642dd7119de348c33590df2c5943e |
| executionId | 00000000-0000-4000-8000-000000000204 |
| 执行状态 / 决策 | success / new |
| inputSha256 | 202ea995b5d68b250564e0f58d7b4d6cff3c415cc26b59b025bc0c1ec3618b10 |
| outputSha256 | 70db515a01ffa7feaffd6cf70f03d729a0e95bcad7c30647e01c43e57e4206a6 |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1200.00 | 1200.00 | 0 | accrual |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| cumulativeAccrued | 14400.00 |
| occurrencesDone | 12 |
| perOccurrenceAmount | 1200.00 |
| periodAccrual | 1200.00 |
| remainingOccurrences | 0 |
| reversalApplied | False |
| reversalPolicy | NONE |
| scale | 2 |
| currentStatus | accrued |
| totalOccurrences | 12 |

**候选凭证（`status=candidate`，不是正式凭证）**

- `虚构周期性费用计提 expense-item-joint-01` slot=`accrual` voucherId=`00000000-0000-4000-8000-000000000204/accrual` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 6602 | 1200.00 |
| credit | 2241 | 1200.00 |

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | d1b8044624bbe42edc662c4685106468e0d8954b5a65ae4f5166419deffd4734 |
| opening | a89df36e3f51d9d160c7007fcc83dd45e26e085f5f7475e90919ac3d02e18b4a |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 7c286d29c71f9ffb9bf6ad12e943c8fc22dc9948e2edacf3290d077f6895ba26 |
| source | 6810a4bc413f7e6d6e18b43f41379cb89bbb8025563e8efbf847d8fb32c6877f |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| result | raw/periodic/month-end-result.json | 5130632728789eae7bce68361ded144f649ad6fd33a43b8c8c38ed91f4342046 | 2216 |
| professional | raw/periodic/periodic-accrual-result.json | 3858d6205b75930813480b1734d1e6b44bb2b56d196a8aeebb5540fdd0d8e08d | 1558 |
| executionRecord | raw/periodic/execution-record.json | 4be099516431fe12795e980e7c7242c950c5ecbf609b94d59fecd8f3a1fe95ac | 1332 |
| voucher | raw/periodic/voucher.json | 9a42dd44148636ea5328304858a211e42031bcefaf6ca3d0d24c7b36e105573f | 680 |
| snapshot | raw/periodic/snapshot-draft.json | 6c91ac87e8b5b14055c4537652692076cdde0e4495e300312456f8f4ae7fb581 | 1007 |
| summary | raw/periodic/summary.txt | 52ae082e26a4edbe9904e63dadce55a5a999274d2bbdf71dad68f154b29a2b53 | 252 |

### 5.5 损益结转（`profit-close-2026-12`）

**展示状态：已生成候选**

状态依据：
- candidateVouchers=4 且状态为 candidate
- 没有 warning、blocking 或非零尾差
- 离线展示不据此声称已确认入账

| 项目 | 值 |
|---|---|
| module | profit-close |
| moduleVersion | 1.1.0 |
| 入口 | scripts/profit_close.py |
| 动作 | EFS-ACT-07 |
| 对象 | profit-close-2026-12 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | profit-close / profit-close-2026-12 |
| businessId | 051d38c987b758f1b489bcb5b11bbce5e923ec7b8fd87382dd825c12b0e5fe64 |
| executionId | 00000000-0000-4000-8000-000000000205 |
| 执行状态 / 决策 | success / new |
| inputSha256 | d540787c691a3b95fe61fb4c80e16582b32db190b892b0aefa89584cb77e1a64 |
| outputSha256 | 941391f3edeaff183882b822998090c3da9e9a3b002183f62da51ac28e2d8e3b |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d-5101 | 150700.00 | 150700.00 | 0 | 5101 |
| d-6001 | 500000.00 | 500000.00 | 0 | 6001 |
| d-6401 | 300000.00 | 300000.00 | 0 | 6401 |
| d-6602 | 2200.00 | 2200.00 | 0 | 6602 |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| profitAccountCode | 4103 |
| totalDebit | 952900.00 |
| totalCredit | 952900.00 |
| balanced | True |
| trialBalanceDebit | 652900.00 |
| trialBalanceCredit | 652900.00 |
| trialBalanceBalanced | True |
| profitNetChange | 47100.00 |

**候选凭证（`status=candidate`，不是正式凭证）**

- `虚构损益结转 5101` slot=`5101` voucherId=`00000000-0000-4000-8000-000000000205/5101` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| credit | 5101 | 150700.00 |
| debit | 4103 | 150700.00 |

- `虚构损益结转 6001` slot=`6001` voucherId=`00000000-0000-4000-8000-000000000205/6001` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| debit | 6001 | 500000.00 |
| credit | 4103 | 500000.00 |

- `虚构损益结转 6401` slot=`6401` voucherId=`00000000-0000-4000-8000-000000000205/6401` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| credit | 6401 | 300000.00 |
| debit | 4103 | 300000.00 |

- `虚构损益结转 6602` slot=`6602` voucherId=`00000000-0000-4000-8000-000000000205/6602` status=`candidate`

| side | accountCode | amount |
|---|---|---|
| credit | 6602 | 2200.00 |
| debit | 4103 | 2200.00 |

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | 3154dffb6b43e92f42085b50f5b783105b9b2575f38a8f5c5cd5edc36d0f0de6 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 16a2f27bf5d29a0b32975d08df4b78644380e94de54a186bf3755545f9e8bc8f |
| source | 04bab606c6790738c670d22c38d9f5b719756cace5624c5e3b2357be1d829f9b |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| payload | raw/profit_close/happy-run-2026-12.json | 3fff5161ad6b78bd4e69c2346caae8947f43de812ea135175425a4ceedeebf2e | 8735 |

### 5.6 损益结转（未确认调整阻断样例）（`profit-close-blocked-2026-12`）

**展示状态：阻断**

状态依据：
- executionRecord.status=blocked
- blocking issues: PROFIT_CLOSE_TRIAL_BALANCE_DIGEST

| 项目 | 值 |
|---|---|
| module | profit-close |
| moduleVersion | 1.1.0 |
| 入口 | scripts/profit_close.py |
| 动作 | EFS-ACT-07 |
| 对象 | profit-close-2026-12 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | profit-close / profit-close-2026-12 |
| businessId | 051d38c987b758f1b489bcb5b11bbce5e923ec7b8fd87382dd825c12b0e5fe64 |
| executionId | 00000000-0000-4000-8000-000000000206 |
| 执行状态 / 决策 | blocked / new |
| inputSha256 | 657804290eb224d0223fa90bdbc0940f33f5c631429e079dcf64e6a6632ad70b |
| outputSha256 | f9b60c7a714fc3ce88137c47f9895dc5c65e112a6ce8e0ee6a181782787bda55 |

**计算明细（原样引用）**

_本次没有计算明细行。_

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| candidateCount | 0 |
| detailCount | 0 |
| note | 本模块没有独立专业汇总证据；金额与状态以原始结果为准。 |

**候选凭证（`status=candidate`，不是正式凭证）**

_本次没有候选凭证。_

**差异**

| kind | 标识 | 说明 | 值 |
|---|---|---|---|
| issue | PROFIT_CLOSE_TRIAL_BALANCE_DIGEST | the trial balance digest does not match the supplied balances |  |

**待确认 / 下一步**

- `blocked`：先解决阻断原因；在解决前不得生成或重发候选，也不得入账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | 3154dffb6b43e92f42085b50f5b783105b9b2575f38a8f5c5cd5edc36d0f0de6 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 16a2f27bf5d29a0b32975d08df4b78644380e94de54a186bf3755545f9e8bc8f |
| source | f28cdcbf1c30ebda0c5a8c144491193aa50dea674d12a59376d63c0a642720e5 |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| payload | raw/profit_close/blocked-unconfirmed-adjustment.json | 2d39be67f9be77897a7cda7ad599d9daf361ebb25e22830b9a7579cc1d96ec3d | 2017 |

### 5.7 损益结转（零余额无需结转样例）（`profit-close-zero-2026-12`）

**展示状态：已计算**

状态依据：
- executionRecord.status=success 且没有候选凭证
- 本次没有可交付金额（如零金额或无可结转余额）

| 项目 | 值 |
|---|---|
| module | profit-close |
| moduleVersion | 1.1.0 |
| 入口 | scripts/profit_close.py |
| 动作 | EFS-ACT-07 |
| 对象 | profit-close-2026-12 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | profit-close / profit-close-2026-12 |
| businessId | 051d38c987b758f1b489bcb5b11bbce5e923ec7b8fd87382dd825c12b0e5fe64 |
| executionId | 00000000-0000-4000-8000-000000000208 |
| 执行状态 / 决策 | success / new |
| inputSha256 | 3b5463add119dca6992e9a2ac25048c07f321a6b3654950c69ff780d54dea421 |
| outputSha256 | 5ae1625b488b3935122d8dd627fe575b388a5aa360378fa4407aad08baaed1e2 |

**计算明细（原样引用）**

_本次没有计算明细行。_

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| profitAccountCode | 4103 |
| totalDebit | 0.00 |
| totalCredit | 0.00 |
| balanced | True |
| trialBalanceDebit | 0.00 |
| trialBalanceCredit | 0.00 |
| trialBalanceBalanced | True |
| profitNetChange | 0.00 |

**候选凭证（`status=candidate`，不是正式凭证）**

_本次没有候选凭证。_

**差异**

_没有尾差或异常问题。_

**待确认 / 下一步**

- `none`：本次无候选；如需入账请另行取得权威依据，展示层不推断入账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | 3154dffb6b43e92f42085b50f5b783105b9b2575f38a8f5c5cd5edc36d0f0de6 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 16a2f27bf5d29a0b32975d08df4b78644380e94de54a186bf3755545f9e8bc8f |
| source | f07ea30a734b6859a1734521aa0b8c91e40fcda879e97e340113cafdeea0779f |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| payload | raw/profit_close/zero-balance.json | de29aec36b41c1ea1ac95552fafe69ef6b97e0b39be04d100621b6e76b636df7 | 2661 |

### 5.8 工资计提（量化到零待复核样例）（`payroll-zero-2026-12`）

**展示状态：待复核**

状态依据：
- executionRecord.status=warning
- warning issues: PAYROLL_ZERO_ACCRUAL
- 存在非零 roundingDelta，需要复核

| 项目 | 值 |
|---|---|
| module | payroll-accrual |
| moduleVersion | 1.0.0 |
| 入口 | scripts/payroll_accrual.py |
| 动作 | EFS-ACT-04, EFS-ACT-05 |
| 对象 | payroll-joint-2026-12-01 |
| 企业 / 账套 / 期间 / 币种 | demo-joint-01 / ledger-joint-001 / 2026-12 / CNY |
| 来源系统 / 来源编号 | payroll-fixture / payroll-joint-2026-12-01 |
| businessId | 2bf1ad22476ecfd9805472bc40700641e98b509d4d47e0c34b55e4cef54d68a8 |
| executionId | 00000000-0000-4000-8000-000000000209 |
| 执行状态 / 决策 | warning / new |
| inputSha256 | 3eac10d84f252c93a91ef79712e197344cdc94cc2804e5625573a4e77f30e134 |
| outputSha256 | 77bfa3e41bd2019b09e4362ed1f5507f6f570e5fe7cb03df147e14efef339d16 |

**计算明细（原样引用）**

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| payroll:gross:dept-prod:PRODUCTION | 0.001 | 0.00 | -0.001 |  |

**汇总（引用引擎自身字段，不做跨行/跨模块加总）**

| 字段 | 值 |
|---|---|
| candidateCount | 0 |
| detailCount | 1 |
| note | 本模块没有独立专业汇总证据；金额与状态以原始结果为准。 |

**候选凭证（`status=candidate`，不是正式凭证）**

_本次没有候选凭证。_

**差异**

| kind | 标识 | 说明 | 值 |
|---|---|---|---|
| roundingDelta | payroll:gross:dept-prod:PRODUCTION | 尾差只报告，不默认归属末行，也不生成补平科目。 | -0.001 |
| issue | PAYROLL_ZERO_ACCRUAL | the confirmed summary produces no accrual amount at the policy scale |  |

**待确认 / 下一步**

- `manual-review`：存在 warning、尾差或未决事项，须人工复核后才能推进。
- `external-confirmation`：候选凭证 status=candidate，尚未入账；须由外部复核并取得权威过账依据，本展示不构成入账、审核或结账。

**证据索引（executionRecord.evidence）**

| role | sha256 |
|---|---|
| chart | c423de50e89b9626cc2830848fa502a56338bc683efa4089e289ee8ac27a0dbf |
| company | 3154dffb6b43e92f42085b50f5b783105b9b2575f38a8f5c5cd5edc36d0f0de6 |
| period | 882ea3bf2d6441349dbc642eb67e87bd793fa5a508da96720fafaddef9726d9e |
| policy | 8d0c2490e1d40043baa26d953b77e25d98130a27a09feb3dfa1b2d967038f14d |
| review | 7e5130e97eb8b648d503d31cc5bac29af5a9a7e559246b8f8d6423d843c1ced5 |
| source | d39bf434215bb5f3ab5693c1181923b1f680a6cb8d5bf1ed836d7b74933c452d |

**原始文件**

| role | path | sha256 | size |
|---|---|---|---|
| result | raw/payroll-zero/result.json | 55f906a5f1001a005a2b4e705f042c9d3edda748a8703bf687ed44bcbf11b89b | 2032 |

## 6. 不适用动作与外部职责

| 动作 | 名称 | 原因 |
|---|---|---|
| EFS-ACT-08 | 销售成本 | 事实由外部成本/存货系统产生，包内无计算引擎；不得本地推算或倒挤。 |
| EFS-ACT-09 | 增值税期末结转 | 属外部税务系统职责，包内无计算引擎，不启动税务计算。 |
| EFS-ACT-10 | 税金及附加 | 属外部税务系统职责，包内无计算引擎。 |
| EFS-ACT-11 | 所得税 | 属外部税务系统职责，包内无计算引擎。 |
| EFS-ACT-13 | 月末账务检查 | 本阶段仅定义契约，包内无可执行检查引擎。 |
| EFS-ACT-14 | 月末处理任务编排 | 本阶段仅定义契约，包内无编排器；五个入口不自动串联。 |
| EXT-01 | 生产领料 | 权威值由生产/仓储系统产生，本 Skill 不查询库存、不改库存台账。 |
| EXT-02 | 制造费用分配 | 分配标准与分配率属企业成本政策，须外部确认，本 Skill 不擅自分摊。 |
| EXT-03 | 生产成本 | 成本计算单由外部成本核算系统产生，本 Skill 不反推、不按毛利率倒挤。 |
| EXT-04 | 往来核销 | 属业务事实匹配，本 Skill 只输出候选与差异供复核，不直接改账。 |
| EXT-05 | 正式结账 | 期间关闭与总账过账由外部系统完成；本 Skill 不记账、不过账、不关账。 |

## 7. 证据索引（全部已声明原始文件，23 个）

| runId | role | path | sha256 | size |
|---|---|---|---|---|
| depreciation-2026-12 | result | raw/depreciation/month-end-result.json | 9fb96e16d7fdb745bc7fd0967e128af9e8d78acc15a3b12a8b0dae741ff32d01 | 2201 |
| depreciation-2026-12 | professional | raw/depreciation/depreciation-result.json | ec33f039bc53ead0caebef94b7997937a871ed2402012537373c65f845adb871 | 1135 |
| depreciation-2026-12 | executionRecord | raw/depreciation/execution-record.json | 6e87515c585684b9ce6530ddb10c0f728c6aadc0e1d3e094c93f6d87b3373f97 | 1316 |
| depreciation-2026-12 | voucher | raw/depreciation/voucher.json | 085367321b1c76fc71d84a723715e06e74bcb0bb03d4ee33fcdef359b7cec9a8 | 674 |
| depreciation-2026-12 | snapshot | raw/depreciation/snapshot-draft.json | 63e8bf7307c285a61a7d511630e77de3d2d5e045da2f29eae4460a7c5fdaeba2 | 740 |
| depreciation-2026-12 | summary | raw/depreciation/summary.txt | 6e86b88c831291e9caed007640b6001557c9c0bc097d5c19da33eec5e22dabdd | 184 |
| amortization-2026-12 | result | raw/amortization/month-end-result.json | 6041c34b69f100479673a349622963ad192ac357919a6751e0310e51ab3a9b33 | 2222 |
| amortization-2026-12 | professional | raw/amortization/amortization-result.json | 7132e91bd2b650a64a554341541c1c12c0b9da05abf5a8206e44d3ec5e5f975f | 1197 |
| amortization-2026-12 | executionRecord | raw/amortization/execution-record.json | 2e986a0a02af61ae764125a6195d8ce6e34a0fb41d4a020bf257e26a27750d7c | 1324 |
| amortization-2026-12 | voucher | raw/amortization/voucher.json | 65dbaa44e810a585c6b7792984421bc5ff349be82c758d443b48ccbf38f49c2d | 685 |
| amortization-2026-12 | snapshot | raw/amortization/snapshot-draft.json | d398fe495119f6116a76ee8246a4a8e0a7f9198c4685b5d2a98449b640a36474 | 771 |
| amortization-2026-12 | summary | raw/amortization/summary.txt | c1e9ee73844fbfeb8b338e0fdaa66cebd61a8a4e282219367a00135b50f74188 | 184 |
| payroll-2026-12 | result | raw/payroll/result.json | 1aaa8f85b442b3f6a7f0c323eb6d8fe397c4deb445157e6b812ce90481f3ed20 | 4451 |
| periodic-2026-12 | result | raw/periodic/month-end-result.json | 5130632728789eae7bce68361ded144f649ad6fd33a43b8c8c38ed91f4342046 | 2216 |
| periodic-2026-12 | professional | raw/periodic/periodic-accrual-result.json | 3858d6205b75930813480b1734d1e6b44bb2b56d196a8aeebb5540fdd0d8e08d | 1558 |
| periodic-2026-12 | executionRecord | raw/periodic/execution-record.json | 4be099516431fe12795e980e7c7242c950c5ecbf609b94d59fecd8f3a1fe95ac | 1332 |
| periodic-2026-12 | voucher | raw/periodic/voucher.json | 9a42dd44148636ea5328304858a211e42031bcefaf6ca3d0d24c7b36e105573f | 680 |
| periodic-2026-12 | snapshot | raw/periodic/snapshot-draft.json | 6c91ac87e8b5b14055c4537652692076cdde0e4495e300312456f8f4ae7fb581 | 1007 |
| periodic-2026-12 | summary | raw/periodic/summary.txt | 52ae082e26a4edbe9904e63dadce55a5a999274d2bbdf71dad68f154b29a2b53 | 252 |
| profit-close-2026-12 | payload | raw/profit_close/happy-run-2026-12.json | 3fff5161ad6b78bd4e69c2346caae8947f43de812ea135175425a4ceedeebf2e | 8735 |
| profit-close-blocked-2026-12 | payload | raw/profit_close/blocked-unconfirmed-adjustment.json | 2d39be67f9be77897a7cda7ad599d9daf361ebb25e22830b9a7579cc1d96ec3d | 2017 |
| profit-close-zero-2026-12 | payload | raw/profit_close/zero-balance.json | de29aec36b41c1ea1ac95552fafe69ef6b97e0b39be04d100621b6e76b636df7 | 2661 |
| payroll-zero-2026-12 | result | raw/payroll-zero/result.json | 55f906a5f1001a005a2b4e705f042c9d3edda748a8703bf687ed44bcbf11b89b | 2032 |

## 8. 宿主组织“已确认入账”的证据索引（离线工具不生成）

离线交付包**不包含**“已确认入账”运行。宿主若另行取得授权的独立权威来源确认，应按 `posting-evidence-template.md` 与 `templates/host-posting-evidence.json` 单独填写证据索引，至少包含：外部对象/凭证号/来源定位、权威状态、企业/账套/币种/期间、时间、范围，以及与候选的逐项核对结果。

该证据文件由宿主维护，不由本工具生成或校验；本工具不写回任何冻结状态。

## 9. 边界与限制

- 本报告是**展示**，不是记账凭证、不是申报表、不是结账结果。
- 候选凭证不能作为正式凭证；预测余额与快照不是正式事实。
- 展示层不重复计算：金额与状态均引用引擎输出，仅做字段搬移与状态推导。
- 离线转换/核对**永不**声称“已确认入账”；该状态只由宿主另行组织。
- 正式入账、审核、结账、导入都不在本能力范围内。
- 未知目标系统字段或辅助核算维度一律提示并阻断导入，不得宣称可安全导入（见 `adapter-interface.md`）。
