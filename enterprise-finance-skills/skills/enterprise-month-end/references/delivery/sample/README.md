# 交付样例（虚构，EFS-A03）

本目录是从五个已验收入口的**真实执行输出**派生的只读交付样例。所有企业、账套、
科目、金额、来源编号、期间与人员都是**虚构**的，不得当作真实账簿数据。

- 源码基线：`cea6e49e50c444c78ba870b7a242d0b04c9da687`（T1 计算核合入后）
- 目标测试包：`enterprise-month-end` `2.2.0-rc1`（五入口；正式 `2.1.0` 包不变）
- 摘要口径：凭证摘要为专业中文业务语言（不再带开发期“虚构”前缀）
- 统一身份：`companyId=demo-joint-01`、`ledgerId=ledger-joint-001`、
  `currency=CNY`、`periodId=2026-12`
- 执行时间：`2026-12-31T10:00:00Z`（固定，便于复现）
- 生成方式：直接调用真实入口；没有手工改写入口输出

## 1. 目录

| 路径 | 内容 |
|---|---|
| `materials/` | 五个模块的显式虚构输入（上下文、台账/事项/工资汇总、复核、历史、期初） |
| `materials/external/` | 独立编写的模拟外部调整表、余额表与声明（用于对账，不被引擎回填） |
| `raw/` | 入口原样写出的结果（逐字节拷贝，含 `payroll-zero` / `zero-balance`）：共 **23 个原始文件**，含 `month-end-result`/payload、专业证据、`execution-record`、`voucher`、`snapshot-draft`、`summary.txt` |
| `delivery-manifest.json` | 任务、身份、8 次运行、对账配置、不适用动作 |
| `delivery-pack.json` | 转换器生成的机器可读交付包 |
| `delivery-report.md` | 转换器生成的只读展示报告 |
| `evidence-index.json` | 全部 23 个原始文件的 role/path/sha256/size 索引 |
| `checks.json` / `checks.txt` | 独立核对器的逐项结果 |

## 2. 八次运行与展示状态

| runId | 入口 | 展示状态 | 关键事实 |
|---|---|---|---|
| `depreciation-2026-12` | `enterprise_month_end.py` | 已生成候选 | 1 张候选，`slot=dep-production` |
| `amortization-2026-12` | `amortization_cli.py` | 已生成候选 | 1 张候选，`slot=amort-operations` |
| `payroll-2026-12` | `payroll_accrual.py` | 已生成候选 | 2 张候选（`wages`、`employer`） |
| `periodic-2026-12` | `periodic_accrual.py` | 已生成候选 | 1 张候选，`slot=accrual` |
| `profit-close-2026-12` | `profit_close.py` | 已生成候选 | 4 张按科目结转候选 |
| `profit-close-blocked-2026-12` | `profit_close.py` | 阻断 | 未确认调整导致余额摘要不符，候选为空 |
| `profit-close-zero-2026-12` | `profit_close.py` | 已计算 | 零余额，无候选 |
| `payroll-zero-2026-12` | `payroll_accrual.py` | 待复核 | `PAYROLL_ZERO_ACCRUAL`，量化到零 |

样例**没有**“已确认入账”运行：离线工具永不产生该状态，本地确认不抬升。
“无需处理”没有真实运行，由 `tools/delivery_regression.py` 中**明确标注为虚构合成**
的规则覆盖用例验证（`currentStatus=expired` 且无候选），不伪装成真实入口执行。

## 3. 独立对账

`materials/external/formal-adjustments.json` 是独立编写的模拟外部调整表，不由任何
模块结果回填。`delivery_check.py` 把折旧、摊销、工资、周期计提四个模块的候选
分录（`module`、`slot`、`accountCode`、`side`、`amount`）与它做多集相等核对；
`formal-trial-balance.json` 借贷各 652,900.00，作为损益结转的独立输入。

## 4. 核对

`checks.json` 记录全部检查项与 `verdict`。核对覆盖：

- 身份：企业/账套/期间/币种；
- 金额：十进制、政策 scale、尾差关系、候选借贷平衡；
- 方向：分录方向、损益结转方向与分类一致；
- 科目：存在、启用、可记账；
- 来源：来源编号、证据角色与摘要；
- 来源：`sourceSystem`/`sourceId` 非空且与执行记录、候选凭证、pack 一致；
- 投影：execution/identity/source/professionalStatus/summary/differences/pending/
  displayState/stateBasis/details/candidates/rawFiles 与独立重算逐字段一致；
- 工件：standalone execution-record/voucher/summary/snapshot 与内嵌结果一致；
- 清单：`rawFiles` 与 raw 目录实际文件集合一致，路径唯一，共 23 个；
- 状态：blocked/conflict/rejected 无候选、候选恒 candidate、无正式凭证号、展示状态一致；
- 权威边界：交付包不得含“已确认入账”；`postingPolicy.offlineDisplayClaimsPosted=false`；
  `reviewMaterials.appliedToDisplay=false`；任何 posted 声明判 FAIL；
- 合成：合成规则样例必须带 `synthetic` 标记；
- 对账：候选行与外部调整表逐行一致；
- 完整性：23 个声明原始文件 sha256 与索引一致。

## 5. 复现

重跑命令见 `../conversion-and-check.md` 第 7 节。重跑应得到与 `raw/` 逐字节一致的
原始 JSON（执行 ID 与开始时间固定；8/8 场景逐字节一致）。`payroll-zero/result.json`
与 `profit_close/zero-balance.json` 是入口输出字节的直接拷贝，不经过 `sort` 或
重新序列化。`sample/raw/` 共 23 个文件，全部进入证据索引。本目录不包含 `store/`
与中间运行状态。

## 6. 限制

- 样例是**展示**，不是记账、不是申报、不是结账结果。
- 候选不是正式凭证；`snapshot-draft` 不是总账；预测余额不是事实。
- 不做正式导入；未知目标字段/辅助核算一律阻断（见 `../adapter-interface.md`）。
- 不宣称“可安全导入”。
