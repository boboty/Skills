# 工资及社保公积金计提模块（payroll-accrual）输入与规则

本文件是包内 `scripts/` 中 payroll 专用模块的随附说明。模块只处理**外部已确认的虚构汇总数据**，输出月末候选结果；它不登账、不支付、不计算个税、不推导社保费率或基数，也不读取员工个人资料、生产系统或任何未显式传入的文件。

> **普通月度工资计提请先读 `batch-payroll-accrual.md`。** 本文件描述的是旧的
> 显式材料目录入口（`--input/--output/--verify`），它继续保留以兼容既有记录；
> 新的批量主路径（`basis` / `accrue` 子命令，单份批量 JSON、账套记忆、跨月续算）
> 见该文档。两个入口共用同一套量化算法（`payroll_engine.compute_payroll_components`）。

## 1. 边界

- 输入是**按部门、费用性质、显式费用科目**归集的汇总行，不是员工明细。每行包含应发工资、单位承担社保、单位承担公积金、个人承担社保、个人承担公积金。
- 个人承担部分**只在计算明细中单独呈现**（component 为 `personal-si`/`personal-hf`，`slot` 省略），不生成代扣/结算候选，也不进入 `candidateVouchers` 或 `posting` 投影；它**不进入费用**，因此不重复计成本。
- 单位承担部分进入费用并与应付款平衡；应发工资进入费用并贷记工资应付款。
- 不实现个税、社保费率/基数计算、支付、过账、关账、跨月快照或正式发布。这些属于外部流程或后续阶段。
- 金额只用十进制字符串和 `Decimal`，按会计政策的 `scale`/`rounding` 逐行量化；尾差逐行报告，不做跨行尾差归属。

## 2. 输入目录

独立入口 `scripts/payroll_accrual.py --input DIR` 只读取以下显式文件：

| 文件 | 作用 |
|---|---|
| `workspace-binding.json` | 外部账套绑定 `(companyId, ledgerId, currency)` |
| `company.json` | 企业上下文 |
| `accounting-policy.json` | 会计政策（缺失即拒绝；`scale`/`rounding` 决定量化） |
| `chart-of-accounts.json` | 当期科目快照 |
| `accounting-period.json` | 会计期间；`closed` 阻断新候选 |
| `payroll-source.json` | 版本化工资汇总与科目映射（模块自有对象，无公共 Schema） |
| `payroll-evidence.json` | 模块专属外部确认表 `id -> 确认对象` |
| `review.json` | EFS-01 月末复核材料 |
| `review-evidence.json` | EFS-01 复核引用表 |
| `history.json` | 显式历史数组；首次为 `[]` |

企业、政策、科目表、期间、复核、历史和绑定沿用 EFS-01 v1 契约；`payroll-source.json` 与 `payroll-evidence.json` 是模块自有材料。

## 3. `payroll-source.json`

```json
{
  "schemaVersion": "efs/payroll-accrual-source/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "periodId": "2026-12",
  "sourceSystem": "payroll-fixture",
  "sourceId": "payroll-2026-12-01",
  "sourceRevision": 1,
  "confirmationRef": {"id": "payroll-confirm-01", "sha256": "<确认对象的规范摘要>"},
  "accountMapping": {
    "revision": 1,
    "chartId": "main",
    "chartRevision": 1,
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

规则：

- `allocations` 是以 `(departmentId, expenseNature)` 为键的**集合**。解析时按该键排序；重复键按 `EFS_STRUCT_DUPLICATE` 拒绝；空数组拒绝。文件行序不影响确认内容，重排后仍判为同一输入。
- 五个金额字段都必填且为非负十进制字符串；缺失即拒绝，不默认补零。
- `departmentName` 只用于显示，不参与计算键或业务身份。
- `accountMapping` 是显式外部配置，模块**不**从科目编码前缀推断分类、余额方向或结转属性。`chartId`/`chartRevision` 必须与当期科目快照一致；工资、社保、公积金三个应付款科目必须互不相同，且不得与任何费用科目相同。旧版中仅用于已移除个人结算候选的 `personalSocialInsurancePayableCode`/`personalHousingFundPayableCode` 为可选旧字段：可以出现但不要求，且不参与计算、不进入候选。
- `sourceRevision` 是正整数；它与 `accountMapping`、排序后的 `allocations` 一起构成 `sourceContentSha256`，并随完整 `source.to_dict()` 进入 EFS-01 source 证据摘要。
- `sourceSystem`/`sourceId` 是稳定业务批次编号，须由外部提供；不得按文件名、行号或执行时间补造。

## 4. 外部确认 `payroll-evidence.json`

```json
{
  "payroll-confirm-01": {
    "kind": "payroll-confirmation",
    "companyId": "demo-01",
    "ledgerId": "ledger-001",
    "businessId": "<H([efs-key-v1, companyId, ledgerId, periodId, module, sourceSystem, sourceId])>",
    "periodId": "2026-12",
    "sourceSystem": "payroll-fixture",
    "sourceId": "payroll-2026-12-01",
    "sourceRevision": 1,
    "sourceContentSha256": "<source.content_sha256()>",
    "confirmedAt": "2026-12-31T09:00:00Z",
    "confirmedBy": "虚构薪酬主管"
  }
}
```

- `source.confirmationRef.sha256` 必须等于上述确认对象的规范 JSON 摘要（小写 64 位 SHA-256）。摘要按 EFS-01 规范方式计算：`json.dumps(sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)` 的 UTF-8 字节。
- 确认对象必须与来源同企业、同账套、同期间、同来源命名空间、同来源编号、同 `sourceRevision`，且 `sourceContentSha256` 等于来源内容摘要。
- `confirmedAt` 必须不晚于复核 `asOf`，也不晚于本次执行 `startedAt`。
- 确认表与复核引用表分开；模块不把确认对象塞进公共 `reviewEvidence`，也不把它写进结果。生成候选与外部确认在文件和结果中是两个独立事实。

## 5. 计算与输出

对每个汇总行、每个非零金额按政策量化：

- `gross`（应发工资）、`employer-si`、`employer-hf`、`personal-si`、`personal-hf`。
- `detailId` 固定为 `payroll:<component>:<departmentId>:<expenseNature>`，例如 `payroll:gross:dept-prod:PRODUCTION`。这是公开、稳定的核对语法：按 `component` 汇总得到总额，按 `<departmentId>:<expenseNature>` 汇总得到部门/费用性质小计。
- `rawAmount` 是原始字符串，`amount` 是按政策量化的字符串，`roundingDelta = amount - rawAmount`（精确值，零写 `0`）。

候选凭证（`status=candidate`）只有工资和单位承担两类，按固定 slot 生成：

| slot | 借方 | 贷方 |
|---|---|---|
| `wages` | 各费用科目（按科目汇总应发工资） | 工资应付款 |
| `employer` | 各费用科目（按科目汇总单位社保+单位公积金） | 社保应付款、公积金应付款 |

- 每张凭证借贷精确相等；金额为零的行不生成分录；整体量化后为零时给出 `PAYROLL_ZERO_ACCRUAL` 警告而不生成候选。
- 个人承担不生成候选：它只在 `details` 中以 `payroll:personal-si:<departmentId>:<expenseNature>`、`payroll:personal-hf:...` 呈现，`slot` 省略。因此个人承担不进入费用、不进入 `candidateVouchers`，也不进入任何 `posting` 投影，不额外计成本。
- 结果状态：`success`（无异常）、`warning`（有警告，需复核）、`blocked`（阻断，候选必须为空）。任何状态都不表示已记账。

阻断代码（`blocked` 结果或入口拒绝）：

| 代码 | 含义 |
|---|---|
| `PAYROLL_SOURCE_UNCONFIRMED` | 未提供确认，或确认引用/摘要不匹配 |
| `PAYROLL_CONFIRMATION_MISMATCH` | 确认内容、身份、版本或时间与来源不一致 |
| `PAYROLL_ACCOUNT_UNMAPPED` | 映射科目在当期科目表不存在、停用或不可直接记账 |
| `PAYROLL_ACCOUNT_CONFLICT` | 应付款科目重复，或费用科目被当作应付款 |
| `PAYROLL_CHART_MISMATCH` | 映射的 `chartId`/`chartRevision` 与当期快照不一致 |
| `PAYROLL_PERSONAL_EXCEEDS_GROSS` | 个人承担合计大于应发工资 |
| `PAYROLL_ROW_EMPTY` | 汇总行五个金额全为零 |
| `EFS_PERIOD_CLOSED` | 期间已关闭 |
| `EFS_STRUCT_*` / `EFS_VALUE_*` | 输入结构、格式或版本错误（入口拒绝） |

## 6. 重跑与历史

模块薄装配 EFS-01 的 `month_end_result._analyze` / `_build_result`：业务身份、证据摘要、复核资格、历史链和 duplicate/conflict/replace 判定都不在本模块复制。

- 相同来源内容（同一 `sourceContentSha256`、同一上下文）重跑 → `duplicate`，不重复生成候选。
- 内容变化但无撤回/替代授权 → `conflict`，`blocked`，不生成候选。
- 已入账（`posted`）后内容变化 → `conflict`，`blocked`；相同内容重跑 → `duplicate`。
- 已确认未入账版本被撤回并取得替代授权，且新输入指纹与授权一致 → `replace`，生成新候选并记录前序执行。

历史材料中的 `materials.source` 由模块自己的 `PayrollSource` 解析器读取（`scripts/payroll_history.py`），不使用 EFS-01 的固定 `SourceDocument` 样例来源。

## 7. 命令

**批量主路径（推荐）**，详见 `batch-payroll-accrual.md`：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py basis \
    --action init|update|show --state <state_root> [--input <json>] [--out <dir>]

python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period <YYYY-MM> [--input <payroll.json>] [--save-basis] \
    --state <state_root> --out <dir>
```

**旧显式材料入口（兼容保留）**，在安装包根目录（`<skill>` 为安装后的
`enterprise-month-end` 目录）：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <skill>/references/payroll-accrual-example \
    --output /tmp/payroll-result.json \
    --execution-id 00000000-0000-4000-8000-000000000101 \
    --started-at 2026-12-31T10:00:00Z

python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <skill>/references/payroll-accrual-example \
    --verify <skill>/references/payroll-accrual-example/result.json
```

第二条按记录的 `executionId`/`startedAt` 重新确定性求值并逐值比较；退出码 0 表示材料能复现记录结果，不表示已入账或已获外部确认。

## 8. 限制与后续

- 未实现个税、社保费率/基数、支付、过账/关账、跨月快照、锁、审批或正式发布。
- 旧入口从显式材料目录读取，不做账套记忆；单份批量 JSON、状态根隔离、跨月续算
  由 `accrue` / `basis` 子命令提供，两份入口共用同一量化算法。
- 安装包构建后，`accrue` / `basis` 入口可从与安装目录无关的 cwd 运行；打包清单与
  版本记录仍由 `tools/build_package.py` 统一生成。
- 科目专业属性（费用性质、余额方向等）不在公共科目表中，由外部显式映射提供；模块不猜测。
- 仅使用虚构汇总数据；任何真实员工、工资或企业数据都不应进入仓库、日志或测试。
