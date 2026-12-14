# 模板 05 · 损益结转（可选参考）

> **模板是可选的**：仅说明字段形状，不是必填集合或固定表头。唯一契约是
> `efs/profit-close-source/v2`、分类资源与 bundle 解析器。示例均为虚构。

对应入口：`scripts/profit_close.py --evaluate DIR | --bundle FILE | --example`。

## 材料包字段（bundle）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 绑定 | `binding` | 是 | `{companyId, ledgerId, currency}` | 外部工作区 | `demo-bay-01` / `ledger-bay-001` / `CNY` |
| 企业 | `company` | 是 | `efs/company/v1` | 显示名 | `虚构蓝湾智造有限公司` |
| 政策 | `policy` | 是 | `efs/accounting-policy/v1` | 精度/舍入 | `scale=2, HALF_UP` |
| 科目表 | `chart` | 是 | `efs/chart-of-accounts/v1` | 当期快照 | 含 4103 等 |
| 期间 | `period` | 是 | `efs/accounting-period/v1` | 自然月 | `2026-12` |
| 来源 | `source` | 是 | `efs/profit-close-source/v2` | 已确认余额表 | 见下 |
| 分类 | `classification` | 是 | `efs/profit-close-classification/v1` | 收入/费用/资产负债表 | 见下 |
| 复核 | `review` / `reviewEvidence` | 是 | 复核对象 | 窗口与依据 | `asOf` / `validUntil` |
| 历史 | `history` | 是 | 数组 | 首次 `[]` | `[]` |

## 来源（`efs/profit-close-source/v2`）

| 中文名 | 内部字段 | 必选 | 类型·单位·精度 | 说明 | 虚构示例 |
|---|---|---|---|---|---|
| 材料类别 | `materialKind` | 是 | `confirmed-adjusted-trial-balance` | 固定 | 同左 |
| 来源 | `origin` | 是 | `external` | 固定 | `external` |
| 来源系统 | `sourceSystem` | 是 | 固定 `profit-close` | 命名空间 | `profit-close` |
| 来源编号 | `sourceId` | 是 | `profit-close-<periodId>` | 期间稳定 | `profit-close-2026-12` |
| 导出证据 | `export` | 是 | `{sourceSystem, sourceId, exportedAt}` | 批次证据 | `demo-gl / tb-bay-2026-12` |
| 科目表版本 | `chartId` / `chartRevision` | 是 | ID + 正整数 | 与当期一致 | `main` / `1` |
| 余额表摘要 | `trialBalanceSha256` | 是 | 64 位 hex | 规范化后计算 | — |
| 余额行 | `balances[]` | 是 | `{accountCode, side, amount}` | 借/贷→debit/credit | 见正文示例 |
| 外部确认 | `confirmation` | 是 | 布尔 + 时间 + 依据 | 必须外部确认 | `confirmed=true, external=true` |

## 分类（`efs/profit-close-classification/v1`）

| 中文名 | 内部字段 | 必选 | 说明 | 虚构示例 |
|---|---|---|---|---|
| 分类编号 | `classificationId` | 是 | 稳定编号 | `profit-close-bay-main-2026-12-r1` |
| 本年利润科目 | `profitAccountCode` | 是 | 结转目标 | `4103` |
| 科目分类 | `accounts[]` | 是 | `{code, classification, normalDirection?, abnormalDirection?}` | `6001 revenue credit mirror` |
| 分类取值 | `classification` | 是 | `revenue` / `expense` / `balanceSheet` | — |
| 异常方向 | `abnormalDirection` | 条件 | `mirror` / `block` | `6401 block` |

## 虚构余额行示例

```json
[
  {"accountCode": "1001", "side": "debit", "amount": "200000.00"},
  {"accountCode": "4103", "side": "credit", "amount": "30000.00"},
  {"accountCode": "6001", "side": "credit", "amount": "800000.00"},
  {"accountCode": "6051", "side": "credit", "amount": "20000.00"},
  {"accountCode": "6401", "side": "debit", "amount": "500000.00"},
  {"accountCode": "6601", "side": "debit", "amount": "60000.00"},
  {"accountCode": "6602", "side": "debit", "amount": "90000.00"}
]
```

## 构造后自检

- 余额表借/贷相等且已外部确认；未确认、内部确认、未平衡一律不结转；
- 来源编号是期间稳定编号，导出批次只进 `export`；
- 分类覆盖所有余额科目，异常方向按资源执行；
- 科目属性由分类资源给出，不从编码前缀推断。
