# 五模块明细与汇总模板（EFS-A03）

本模板规定每次运行必须展示的**头信息、明细与汇总**。所有数值都是引用引擎输出，
展示层不加总、不补平。下方“样例值”来自 `sample/` 的虚构联合案例，仅作格式参考。

## 1. 运行头（每次运行必填）

| 字段 | 说明 | 来源 |
|---|---|---|
| `runId` | 运行标识（交付清单内唯一） | manifest |
| 任务 / 标题 / 基线 | 任务号、标题、基线提交 | manifest |
| `companyId` / `ledgerId` | 企业 / 账套 | `executionRecord` |
| `periodId` / `currency` | 期间 / 本位币 | `executionRecord` + 候选 |
| `module` / `moduleVersion` | 模块与版本 | `executionRecord` |
| `actionIds` | 动作 ID（如 EFS-ACT-01） | manifest |
| `objectId` | 专业对象（资产、摊销对象、费用事项等） | 专业证据 / 来源编号 |
| `sourceSystem` / `sourceId` | 稳定来源 | `executionRecord` |
| `executionId` / `businessId` | 执行 / 业务身份 | `executionRecord` |
| `status` / `decision` | 引擎执行状态 / 重跑判定（冻结） | `executionRecord` |
| `inputSha256` / `outputSha256` | 输入 / 输出摘要 | `executionRecord` |
| `displayState` / `stateBasis` | 展示状态与依据 | 交付层推导 |

> `status`、`decision`、候选 `status` 都是**冻结字段**，展示层只读。

## 2. 明细模板

| 列 | 含义 | 约束 |
|---|---|---|
| `detailId` | 稳定明细标识 | 非空；工资为 `payroll:<component>:<dept>:<nature>` |
| `rawAmount` | 量化前原始值 | 十进制字符串，不强制 scale |
| `amount` | 按政策量化后金额 | 小数位 = 政策 `scale` |
| `roundingDelta` | `amount − rawAmount` | 只报告；非零进入“差异/待复核” |
| `slot` | 候选用途标识（可空） | 非空时必须能对应一张候选凭证 |

明细为空时写“本次没有计算明细行”，不得用 0 行推断金额为零。

### 2.1 折旧（EFS-ACT-01）

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1900.00 | 1900.00 | 0 | dep-production |

汇总（引用 `depreciation-result.computation`）：

| 字段 | 样例值 |
|---|---|
| 原值 / 残值 / 折旧基数 | 120000.00 / 6000.00 / 114000.00 |
| 年限（月）/ 已提（月）/ 剩余（月） | 60 / 11 / 49 |
| 本月折旧 / 累计折旧 / 账面净值 | 1900.00 / 20900.00 / 99100.00 |
| 是否尾期 / 尾期补齐 | false / 0 |
| 起始月 / 最后折旧月 | 2026-02 / 2031-01 |
| 专业状态 | accrued |

### 2.2 摊销（EFS-ACT-02 / 03）

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1000.00 | 1000.00 | 0 | amort-operations |

汇总（引用 `amortization-result.computation`）：

| 字段 | 样例值 |
|---|---|
| 类别 | INTANGIBLE_ASSET（长期待摊为 LONG_TERM_DEFERRED_EXPENSE） |
| 原值 / 残值 / 摊销基数 | 36000.00 / 0.00 / 36000.00 |
| 期限（月）/ 已摊（月）/ 剩余（月） | 36 / 11 / 25 |
| 本月摊销 / 累计摊销 / 摊余净值 | 1000.00 / 11000.00 / 25000.00 |
| 是否尾期 / 尾期补齐 | false / 0 |
| 起始月 / 最后摊销月 | 2026-02 / 2029-01 |
| 专业状态 | amortized |

### 2.3 工资及单位承担（EFS-ACT-04 / 05）

明细按 `component` 区分；个人承担行**没有 slot**，只是计算明细，不生成候选、不进费用。

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| payroll:gross:dept-prod:PRODUCTION | 120000.00 | 120000.00 | 0 | wages |
| payroll:employer-si:dept-prod:PRODUCTION | 19200.00 | 19200.00 | 0 | employer |
| payroll:employer-hf:dept-prod:PRODUCTION | 9600.00 | 9600.00 | 0 | employer |
| payroll:personal-si:dept-prod:PRODUCTION | 12600.00 | 12600.00 | 0 | （无） |
| payroll:personal-hf:dept-prod:PRODUCTION | 9600.00 | 9600.00 | 0 | （无） |

汇总（本模块无独立 `computation`，展示层只给计数并注明以候选为准）：

| 字段 | 样例值 |
|---|---|
| 候选数 | 2（`wages`、`employer`） |
| 明细数 | 5 |
| 说明 | 金额以候选凭证为准；展示层不汇总，个人承担不进入费用 |

### 2.4 周期计提（EFS-ACT-06）

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d1 | 1200.00 | 1200.00 | 0 | accrual |

汇总（引用 `periodic-accrual-result.computation` 与 `schedule`）：

| 字段 | 样例值 |
|---|---|
| 频率 / 间隔（月） | MONTHLY / 1 |
| 每次发生额 / 本期计提 | 1200.00 / 1200.00 |
| 累计计提 / 已完成次数 / 剩余次数 | 14400.00 / 12 / 0 |
| 总次数 / 起止期间 | 12 / 2026-01 至 2026-12 |
| 当期状态 / 下次发生期间 | accrued / null |
| 反转政策 / 是否已反转 | NONE / false |

### 2.5 损益结转（EFS-ACT-07）

| detailId | rawAmount | amount | roundingDelta | slot |
|---|---|---|---|---|
| d-5101 | 150700.00 | 150700.00 | 0 | 5101 |
| d-6001 | 500000.00 | 500000.00 | 0 | 6001 |
| d-6401 | 300000.00 | 300000.00 | 0 | 6401 |
| d-6602 | 2200.00 | 2200.00 | 0 | 6602 |

汇总（引用 `balanceVerification`，**不**在展示层重算）：

| 字段 | 样例值 |
|---|---|
| 结转借方合计 / 贷方合计 | 952900.00 / 952900.00 |
| 结转后是否平衡 | true |
| 调整后余额表借 / 贷 | 652900.00 / 652900.00 |
| 余额表是否平衡 | true |
| 本年利润净变动 | 47100.00 |
| 利润科目 | 4103 |

## 3. 汇总口径与禁止项

**允许**：引用引擎自己的字段；给候选数、明细数；给“是否平衡”布尔。

**禁止**：

- 把多个模块的金额跨模块相加得到“月末合计”；
- 用明细自行重算专业金额（如用原值/年限重算折旧）；
- 用候选金额反推余额表或反推下一期；
- 把 `profitNetChange` 当作已入账利润；
- 用“无明细”推断金额为零或无需处理。

## 4. 展示顺序建议

1. 运行头（身份、来源、执行、展示状态）；
2. 明细；
3. 汇总；
4. 候选；
5. 差异；
6. 待确认；
7. 证据索引。

该顺序与 `tools/delivery_convert.py` 生成的报告一致。
