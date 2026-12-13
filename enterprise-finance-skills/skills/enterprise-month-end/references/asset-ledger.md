# 资产台账（asset-ledger.json）

版本化、单资产。身份字段逐字比较；金额为十进制字符串，小数位须等于会计政策
`scale`。

```json
{
  "schemaVersion": "efs/asset-ledger/v1",
  "companyId": "demo-01",
  "ledgerId": "ledger-001",
  "currency": "CNY",
  "module": "fixed-asset-depreciation",
  "assetId": "asset-001",
  "revision": 1,
  "assetName": "虚构数控机床",
  "usage": "production",
  "depreciationPolicyId": "straight-line-explicit",
  "depreciationPolicyRevision": 1,
  "originalCost": "120000.00",
  "residualValue": "6000.00",
  "usefulLifeMonths": 60,
  "inServiceDate": "2026-01-15"
}
```

| 字段 | 约束 |
|---|---|
| `schemaVersion` | 固定 `efs/asset-ledger/v1`，未知版本拒绝 |
| `companyId` / `ledgerId` / `currency` | 与绑定一致；`ledgerId` 不得由名称或路径推导 |
| `module` | 固定 `fixed-asset-depreciation` |
| `assetId` | 稳定业务对象 ID，单段字符，跨执行不变 |
| `revision` | 正整数；台账版本 |
| `assetName` | 仅显示，不进入计算指纹；改名不影响防重 |
| `usage` | 资产用途键，须在折旧政策 `usageAccounts` 中存在 |
| `depreciationPolicyId` / `depreciationPolicyRevision` | 必须正好指向随附政策版本 |
| `originalCost` | 原值，非负金额，小数位 = `scale` |
| `residualValue` | 残值，非负金额，须小于原值 |
| `usefulLifeMonths` | 正整数，折旧期数 |
| `inServiceDate` | `YYYY-MM-DD`，真实日历 |
| `disposalDate` | 可选，`YYYY-MM-DD`；用于止月规则 |

`assetName` 之外的字段都影响金额或身份；任一台账变更都会改变来源证据与输入指纹。
缺少台账、缺折旧政策或用途无科目映射时阻断，不猜测。
