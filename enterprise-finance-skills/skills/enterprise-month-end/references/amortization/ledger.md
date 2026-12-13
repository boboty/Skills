# 摊销台账（amortization-ledger.json）

版本化、单对象。身份字段逐字比较；金额为十进制字符串，小数位须等于会计政策
`scale`。缺少台账、类别不受支持、期限无效时**阻断**，不猜测。

```json
{
  "schemaVersion": "efs/amortization-ledger/v1",
  "companyId": "demo-03",
  "ledgerId": "ledger-003",
  "currency": "CNY",
  "module": "generic-amortization",
  "objectId": "intangible-001",
  "revision": 1,
  "objectName": "虚构软件著作权",
  "category": "INTANGIBLE_ASSET",
  "usage": "operations",
  "amortizationPolicyId": "straight-line-explicit",
  "amortizationPolicyRevision": 1,
  "originalAmount": "36000.00",
  "residualValue": "0.00",
  "termMonths": 36,
  "inServiceDate": "2026-01-15"
}
```

| 字段 | 约束 |
|---|---|
| `schemaVersion` | 固定 `efs/amortization-ledger/v1`，未知版本拒绝 |
| `companyId` / `ledgerId` / `currency` | 与绑定一致；`ledgerId` 不得由名称或路径推导 |
| `module` | 固定 `generic-amortization` |
| `objectId` | 稳定业务对象 ID，单段字符，跨执行不变 |
| `revision` | 正整数；台账版本 |
| `objectName` | 仅显示，不进入计算指纹；改名不影响防重 |
| `category` | 显式认定：`INTANGIBLE_ASSET` 或 `LONG_TERM_DEFERRED_EXPENSE` |
| `usage` | 用途键，须在政策 `usageAccounts` 中存在 |
| `amortizationPolicyId` / `amortizationPolicyRevision` | 必须正好指向随附政策版本 |
| `originalAmount` | 原值，非负金额，小数位 = `scale` |
| `residualValue` | 残值，非负金额，须小于原值（可摊销基数 > 0） |
| `termMonths` | 正整数，摊销期限（自然月数） |
| `inServiceDate` | `YYYY-MM-DD`，真实日历 |
| `maturityDate` | 可选；显式到期日，须与期限和到期规则一致 |
| `earlyTerminationDate` | 可选；**一旦提供即阻断**，本引擎不处理提前终止 |

`objectName` 之外的字段都影响金额、科目或身份；任一变更都会改变来源证据与输入
指纹。注意：台账不携带「已累计」或「剩余」字段——这些由经确认的前序快照提供，
避免用台账覆盖历史。
