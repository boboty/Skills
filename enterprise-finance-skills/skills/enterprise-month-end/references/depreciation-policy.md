# 折旧政策（depreciation-policy.json）

版本化、单账套。企业未提供政策时**阻断**，不使用任何默认政策或隐式映射。

```json
{
  "schemaVersion": "efs/depreciation-policy/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "module": "fixed-asset-depreciation",
  "policyId": "straight-line-explicit",
  "revision": 1,
  "depreciationMethod": "STRAIGHT_LINE",
  "startRule": "MONTH_AFTER_IN_SERVICE",
  "endRule": "DISPOSAL_MONTH",
  "usageAccounts": [
    {
      "usage": "production",
      "expenseAccountCode": "5101",
      "accumulatedDepreciationCode": "1602"
    }
  ]
}
```

| 字段 | 约束 |
|---|---|
| `schemaVersion` | 固定 `efs/depreciation-policy/v1` |
| `policyId` / `revision` | 与台账引用逐字一致 |
| `depreciationMethod` | 首版仅 `STRAIGHT_LINE` |
| `startRule` | `MONTH_AFTER_IN_SERVICE` 或 `IN_SERVICE_MONTH` |
| `endRule` | `DISPOSAL_MONTH` 或 `MONTH_BEFORE_DISPOSAL` |
| `usageAccounts` | 非空，按 `usage` 升序且唯一 |
| `usageAccounts[].expenseAccountCode` | 折旧费用借方科目 |
| `usageAccounts[].accumulatedDepreciationCode` | 累计折旧贷方科目 |

两条科目编码必须在当期科目表中存在、`enabled` 且 `postable`；缺失或不可记账时阻断，
不改写方向、不退回普通科目。金额精度与舍入来自 `accounting-policy.json`，不来自本文件。
