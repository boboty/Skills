# 摊销政策（amortization-policy.json）

版本化、单账套。企业未提供政策时**阻断**，不使用任何默认政策或隐式映射。

```json
{
  "schemaVersion": "efs/amortization-policy/v1",
  "companyId": "demo-03",
  "ledgerId": "ledger-003",
  "currency": "CNY",
  "module": "generic-amortization",
  "policyId": "straight-line-explicit",
  "revision": 1,
  "amortizationMethod": "STRAIGHT_LINE",
  "startRule": "MONTH_AFTER_IN_SERVICE",
  "endRule": "MATURITY_MONTH",
  "usageAccounts": [
    {
      "usage": "operations",
      "expenseAccountCode": "6601",
      "accumulatedAmortizationCode": "1702"
    }
  ]
}
```

| 字段 | 约束 |
|---|---|
| `schemaVersion` | 固定 `efs/amortization-policy/v1` |
| `policyId` / `revision` | 与台账引用逐字一致 |
| `amortizationMethod` | 首版仅 `STRAIGHT_LINE` |
| `startRule` | `MONTH_AFTER_IN_SERVICE` 或 `IN_SERVICE_MONTH` |
| `endRule` | `MATURITY_MONTH` 或 `MONTH_BEFORE_MATURITY` |
| `usageAccounts` | 非空，按 `usage` 升序且唯一 |
| `usageAccounts[].expenseAccountCode` | 摊销费用借方科目 |
| `usageAccounts[].accumulatedAmortizationCode` | 贷方科目：无形资产用累计摊销科目，长期待摊费用可用被摊销的待摊费用科目 |

## 期限与到期规则

- 起月：`IN_SERVICE_MONTH` 自启用当月，`MONTH_AFTER_IN_SERVICE` 自启用次月。
- 末月（到期月）：由 `termMonths` 从起月推算，即起月 + `termMonths − 1`。
- 若台账提供 `maturityDate`：
  - `endRule = MATURITY_MONTH`：末月必须等于到期日所在月；
  - `endRule = MONTH_BEFORE_MATURITY`：末月必须等于到期日所在月的前一月；
  - 期限推算的末月与到期规则不一致时**阻断**（`EFS_AMORTIZATION_TERM_INVALID`）。
- 若台账未提供 `maturityDate`：`endRule` 必须是 `MATURITY_MONTH`；选择
  `MONTH_BEFORE_MATURITY` 而缺到期日时**阻断**，不静默忽略规则。

两条科目编码必须在当期科目表中存在、`enabled` 且 `postable`；缺失或不可记账时
阻断，不改写方向、不退回普通科目。金额精度与舍入来自 `accounting-policy.json`，
不来自本文件。
