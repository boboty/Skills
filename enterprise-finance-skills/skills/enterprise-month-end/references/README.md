# enterprise-month-end 参考材料（EFS-02～06）

本目录随包安装，供执行者按需阅读；五个独立模块共用这些参考材料。示例中的企业、
账套、科目、金额与编号均为**虚构**，仅用于离线复验，不得当作真实账簿数据。真实企业
资料只允许在授权环境处理，**禁止进入 Git、公开包或公共夹具**。

## 五模块主路径（宿主先读这里）

五个模块的产品主路径一致：**首次一次批量调用记住可复用业务事实并计算 → 后续 `--state`
续算 → `basis add/update`（带生效期）维护依据 → 输出明细/汇总/建议凭证（`posted=false`、
未入账）**。字段**不完全同构**，按模块读取对应文档即可；宿主不需要阅读 `scripts/*.py`
源码，也不需要在宿主侧计算哈希、内部标识或伪造治理材料。

| 模块 | 主路径文档 | 主入口命令 | 首次一次调用是否兼算 |
|---|---|---|---|
| **EFS-02 固定资产折旧** | **`batch-basis-and-depreciation.md`** | `enterprise_month_end.py`：`basis` / `depreciate` | 是（`--input --save-basis`） |
| EFS-03 无形资产/长期待摊摊销 | `batch-amortization.md` | `amortization_cli.py`：`basis` / `amortize` | 是（`--input --save-basis`） |
| EFS-04 工资及社保公积金计提 | `batch-payroll-accrual.md` | `payroll_accrual.py`：`basis` / `accrue` | 是（`--input --save-basis`） |
| EFS-05 周期费用计提 | `batch-periodic-accrual.md` | `periodic_accrual.py`：`basis` / `accrue` | 是（`--input --save-basis`） |
| EFS-06 损益结转 | `batch-profit-close.md` | `profit_close.py`：`basis` / `close` | 是（`--input --save-basis`） |

统一调用形态：

```sh
# 首次（五模块相同）：1 次调用记住依据 + 计算本期 + 建议凭证
python3 -I -B -S <skill>/scripts/<entry> <verb> \
    --period <YYYY-MM> --input batch.json --save-basis \
    --state <state_root> --out <out_dir>

# 折旧 / 摊销 / 周期计提：次月不重传 --input（完整参数见下方示例）
python3 -I -B -S <skill>/scripts/<entry> <verb> \
    --period <下一月> --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>

# 工资：次月默认带本期工资表（--input 必需）
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <下一月> --input <本期工资表>.json --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>
# 工资：仅在用户显式声明沿用上月且无变化时，可省略 --input 读取已登记金额
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <下一月> --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir> \
    --reuse-previous-standard --reuse-declaration "本月沿用上月标准且无变化"

# 损益结转：次月必须带本期余额表（--input 必需）
python3 -I -B -S <skill>/scripts/profit_close.py close \
    --period <下一月> --input <本期余额表>.json --state <state_root> \
    --company <companyId> --ledger <ledgerId> --out <out_dir>

# 依据维护：折旧 / 摊销 / 周期 basis 支持 init|add|update|show
# （add/update 必须带 effectivePeriod；init/show 不要求）
python3 -I -B -S <skill>/scripts/<entry> basis \
    --action init|add|update|show --state <state_root> \
    [--input delta.json] [--company <id> --ledger <id>]
# 工资 / 损益 basis 只支持 init|update|show（没有 `add`，新依据用 update 维护）
python3 -I -B -S <skill>/scripts/<entry> basis \
    --action init|update|show --state <state_root> \
    [--input change.json] [--company <id> --ledger <id>]
```

> **账套参数规则按模块与情形**（没有“单账套一律可省略”的通用规则）：命令带含
> `companyId`/`ledgerId` 的 `--input` 时可省略 `--company/--ledger`，程序从输入读取身份。
> **无 `--input` 时**：**折旧、摊销**必须显式 `--company/--ledger`（单账套也不自动定位；
> `basis show` 同）；**周期费用**本模块仅一个已登记账套时可自动定位、本模块有多个已登记账套时
> 必须显式；**工资**本模块仅一个已登记账套时无表沿用可自动定位、本模块有多个已登记账套时必须
> 显式；**损益** `basis show` 必须显式账套（`close` 带本期余额表时可省略）。
> 示例统一显式带 `--company/--ledger` 以兼容多账套。`init/show` 不要求 `effectivePeriod`；
> `add/update` 必须带；`init` 的缺省生效期来源以各模块 `batch-*.md` 为准（如摊销 `init` 可
> 省略、周期计提按各事项 `startPeriod`）。工资显式沿用读取的是**上月已登记工资金额**，不是
> 自动复用。

### 五模块一致的口径

- **一份批量 JSON**：整张清单/汇总表/余额表就是一份 JSON，公共信息只写一次；1 项业务也是
  长度 1 的数组。业务行按原表提取，不要求用户重写模板。
- **首次恰好 1 次业务调用**：不先 `basis init`、不按业务行拆多次；`--save-basis` 与 `--state`
  同用。
- **次月与变更**：折旧/摊销/周期计提在依据不变时不重传 `--input`（完整参数仍按上方示例含
  `--state`/`--period`/账套/`--out`）；工资**默认每月
  提供本期工资表**，**仅在用户显式声明沿用上月且无变化时**可不传 `--input`
  （`--reuse-previous-standard`，读取**上月已登记工资金额**；政策/映射/分类仍复用已存依据）；
  损益结转仍必须提供本期余额表。**无 `--input` 时不重传清单，但账套参数按模块**：折旧/摊销
  必须显式 `--company/--ledger`（单账套也一样）；周期本模块仅一个已登记账套时可自动定位、本模块
  有多个已登记账套时必须显式；工资本模块仅一个已登记账套时无表沿用可自动定位、本模块有多个已
  登记账套时必须显式；带身份的 `--input` 可省略账套参数；损益 `basis show` 必须显式账套。
  依据维护：**新增/变更（add/update）必须带 `effectivePeriod`**；`init`/`show` 不要求；
  `init` 的缺省生效期来源以各模块 `batch-*.md` 为准（如摊销 `init` 可省略、周期计提按各事项
  `startPeriod`）。折旧/摊销/周期新增用 `basis --action add`、变更用 `--action update`；
  工资/损益只有 `init|update|show`（**没有 `add`**），新依据用 `update` 带生效期。生效期之前
  的历史结果不被改写。
- **输出恒为未入账**：结果顶层 `posted=false`，建议凭证 `status="candidate"`；存在阻断时
  `candidateVouchers=[]` 且不生成残缺凭证；绝不自动标记已入账或正式凭证号。
- **凭证契约按模块区分**：折旧/摊销/周期计提的独立 `voucher.json` 用冻结 `efs/voucher/v1`
  （不含 `posted`）；工资的 `voucher.json`/`vouchers.json` 用 `efs/payroll-batch-voucher/v1`
  并另出 `voucher-v1.json`/`vouchers-v1.json`；损益结转的单张/多张凭证均用
  `efs/profit-close-batch-voucher/v1`（显式 `posted=false`），不要交给冻结 v1 解析器。
- **不读源码、不手算**：字段以各模块文档为准；内部标识/摘要由程序生成，宿主不读源码、
  不用 `shasum`/`sha256sum`/`hashlib` 核对摘要、不另写脚本复算金额。
- **不伪造治理材料**：普通月度批量不需要 `review.json`、`history.json`、
  `opening-confirmation.json` 等；这些只属于底层单对象兼容链路。
- **真实资料边界**：授权环境可处理真实资料，但不得进入 Git、公开包或公共夹具；不联网、
  不写企业默认政策。

## 按需参考（模块专属字段与底层链路）

| 文件 | 内容 |
|---|---|
| `asset-ledger.md` | 单资产台账字段、约束与部门口径（底层单资产链路） |
| `depreciation-policy.md` | 折旧政策（方法、起止月规则、用途→科目映射） |
| `amortization/README.md` | EFS-03 摊销字段、期限规则与边界（底层链路） |
| `payroll-accrual.md` | EFS-04 旧入口工资汇总、科目映射与外部确认（底层链路） |
| `periodic_accrual.md` | EFS-05 旧入口周期费用计提与反转政策（底层链路） |
| `profit_close_classification.json` / `profit_close_example_bundle.json` | EFS-06 科目分类与虚构余额表 bundle（底层链路） |
| `month-end-snapshot.md` | 跨月快照、确认文件、版本替代与并发/中断规则（底层链路） |
| `input-templates/asset-ledger.json` | 单资产输入模板（底层链路；批量入口用一份批量 JSON） |
| `actions/` | 14 个专业动作的输入/处理/输出/阻断契约与能力状态（EFS-A01） |
| `intake/` | 非标准输入的识别、字段字典、追问与构造规范及虚构示例（EFS-A02） |
| `delivery/` | 结果交付与展示：标准输出、七态、模板、转换/核对工具与适配边界（EFS-A03，只读）。其中 `delivery/standard-output.md` 是旧 `run` 等底层/交付层兼容产物，**批量输出以各模块 `batch-*.md` 为准** |
| `contracts/` | 本包实际引用的 v1 契约闭包（构建时从源码复制，勿手改） |

> **检索提示**：宿主做任一模块的月度批量处理时，只需对应模块的 `batch-*.md` 与
> `../SKILL.md`；`actions/` 中标注“仅定义未实现”的动作没有可执行入口，`intake/`、
> `delivery/` 是输入规范与只读交付参考，内部工程机制通常无需阅读。模块专属
> `batch-*.md` 之间不互相覆盖，字段以各自文档为准。

## 底层单资产链路的材料清单（`run` / `verify` / `publish` 共用）

| 文件 | 必需 | 说明 |
|---|---|---|
| `workspace-binding.json` | 是 | `{companyId, ledgerId, currency}`，外部建立，程序只读 |
| `company.json` | 是 | 企业身份与显示名 |
| `accounting-policy.json` | 是 | 精度 `scale` 与舍入 `rounding`（`HALF_UP` / `HALF_EVEN`） |
| `chart-of-accounts.json` | 是 | 当期科目快照；折旧费用与累计折旧科目须存在、启用且可记账 |
| `accounting-period.json` | 是 | 自然月首尾日与 `open` 状态；关账期间不得生成候选 |
| `asset-ledger.json` | 是 | 单资产、单版本台账；本期承担的原值与残值 |
| `depreciation-policy.json` | 是 | 单版本折旧政策；与台账引用的版本须一致 |
| `review.json` / `review-evidence.json` | 是 | 显式复核依据与引用表；缺依据不能承接 |
| `history.json` | 是 | 显式历史数组；同月重算时必须列出原结果及原材料 |
| 期初快照 + 期初确认 | 首次/期中 | 经确认的期初基线，显式传入，缺失即阻断 |

> 普通月度批量路径**不需要**上表治理材料；它使用账套记忆 `basis.json`，结果恒为未入账候选。

## 折旧口径

- 折旧基数 = 原值 − 残值；直线法按 `usefulLifeMonths` 平均。
- 起月：`MONTH_AFTER_IN_SERVICE` 自启用次月，`IN_SERVICE_MONTH` 自启用当月。
- 止月：`DISPOSAL_MONTH` 含处置当月，`MONTH_BEFORE_DISPOSAL` 为止于处置前一月。
- 每月定额按政策 `scale`/`rounding` 量化；最后一期用「基数 − 已累计」补齐尾差，
  因此累计额恰为基数，且不越过残值。提足或超过止月后不再计提。
- 只支持 `STRAIGHT_LINE`；出现其他方法、辅助维度、红字、减值或税会差异时阻断。
- 历史账面期初原样承接，不修改、不设全局静默容差；理论进度与实际账面之差以
  `priorScheduleDelta` 单独披露。

## 安全边界

- 不读取真实企业资料、不联网、不写企业默认政策；授权环境可处理真实资料，但真实资料
  不得进入 Git、公开包或公共夹具。
- `verify` 只读；`run` 只写 `--out`；`publish` 只写受控 `--store`；批量入口只写 `--out`
  与账套记忆。
- 材料通过 `verify` 只表示内部一致，不代表已确认或已记账。
