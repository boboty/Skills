# enterprise-month-end 参考材料（EFS-02～06）

本目录随包安装，供执行者按需阅读；五个独立模块共用这些参考材料。所有示例与
字段均为**虚构**。

## 文件索引

| 文件 | 内容 |
|---|---|
| `asset-ledger.md` | 版本化资产台账字段、约束与部门口径 |
| `depreciation-policy.md` | 折旧政策（方法、起止月规则、用途→科目映射） |
| `month-end-snapshot.md` | 跨月快照、确认文件、版本替代与并发/中断规则 |
| `amortization/README.md` | EFS-03 摊销字段、期限规则与边界 |
| `payroll-accrual.md` | EFS-04 工资汇总、科目映射与外部确认 |
| `periodic_accrual.md` | EFS-05 周期费用计提与反转政策 |
| `profit_close_classification.json` / `profit_close_example_bundle.json` | EFS-06 科目分类与虚构余额表 bundle |
| `actions/` | 14 个专业动作的输入/处理/输出/阻断契约与能力状态（EFS-A01） |
| `intake/` | 非标准输入的识别、字段字典、追问与构造规范及虚构示例（EFS-A02） |
| `delivery/` | 结果交付与展示：标准输出、七态、模板、转换/核对工具与适配边界（EFS-A03，只读） |
| `input-templates/` | 可直接复制的虚构输入模板 |
| `contracts/` | 本包实际引用的 v1 契约闭包（构建时从源码复制，勿手改） |

## 材料清单（run / verify / publish 共用）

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

## 折旧口径

- 折旧基数 = 原值 − 残值；直线法按 `usefulLifeMonths` 平均。
- 起月：`MONTH_AFTER_IN_SERVICE` 自启用次月，`IN_SERVICE_MONTH` 自启用当月。
- 止月：`DISPOSAL_MONTH` 含处置当月，`MONTH_BEFORE_DISPOSAL` 为止于处置前一月。
- 每月定额按政策 `scale`/`rounding` 量化；最后一期用「基数 − 已累计」补齐尾差，
  因此累计额恰为基数，且不越过残值。提足或超过止月后不再计提。
- 只支持`STRAIGHT_LINE`；出现其他方法、辅助维度、红字、减值或税会差异时阻断。

## 安全边界

- 不读取真实企业资料、不联网、不写企业默认政策。
- `verify` 只读；`run` 只写 `--out`；`publish` 只写受控 `--store`。
- 材料通过 `verify` 只表示内部一致，不代表已确认或已记账。
