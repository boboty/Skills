# 宿主“已确认入账”证据模板（EFS-A03 R3）

本模板供**宿主**在另行取得授权的独立权威来源确认后，自行组织“已确认入账”展示
时填写。它不是离线交付工具的输出，也不由工具生成、校验或回写。

## 1. 硬边界

- 离线转换器/核对器**永不**生成、核准或渲染“已确认入账”。
- 本地确认（无论完整、伪造、另传文件、自报布尔、重算摘要或完全匹配）都只是
  **提交复核的材料**，不能抬升状态。
- 只有宿主在**另行取得授权的独立权威来源**确认后，才能填写本模板并组织最终展示。
- 本模板**不依赖** `snapshot-draft.json`，也不把摘要当作权威证明。
- 填写本模板**不得写回**任何冻结状态（`executionRecord.status`、`decision`、
  候选 `status`、引擎输出）。

## 2. 必填字段（证据索引）

| 字段 | 说明 |
|---|---|
| `authority.status` | 权威状态（如 `confirmed`）；由宿主声明，不由工具推断 |
| `authority.authorizedSource` | 授权来源/系统/批次/凭据定位 |
| `authority.obtainedBy` / `obtainedAt` / `scope` | 取得人/责任方、时间、范围 |
| `externalObject.system` / `objectType` / `objectId` | 外部对象定位 |
| `externalObject.voucherNumbers` | 正式凭证号（外部给出，非本 Skill 生成） |
| `externalObject.sourceLocation` | 导出/回执/凭证的可核验定位 |
| `identity` | 企业、账套、本位币、期间 |
| `time` | `postedAt`（外部过账时间）、`confirmedAt`（权威确认时间） |
| `runs[].runId` / `executionId` / `businessId` | 与交付包对应的运行 |
| `runs[].candidateReconciliation[]` | 与候选逐项核对：`slot`、`accountCode`、`side`、`amount`、`reconciled` |

## 3. 可填写模板

见 `templates/host-posting-evidence.json`。示例值均为占位/虚构，不得当作真实凭证。

```json
{
  "schemaVersion": "efs/host-posting-evidence/v1",
  "authority": {
    "status": "confirmed",
    "authorizedSource": "<外部权威系统 / 批次 / 回执定位>",
    "obtainedBy": "<责任方 / 角色>",
    "obtainedAt": "2026-12-31T12:00:00Z",
    "scope": "<本次确认覆盖的企业/账套/期间/对象>",
    "independentOfDeliveryTools": true
  },
  "externalObject": {
    "system": "<外部系统>",
    "objectType": "voucher",
    "objectId": "<外部对象 ID>",
    "voucherNumbers": ["<正式凭证号>"],
    "sourceLocation": "<导出文件 / 回执编号 / 可核验定位>"
  },
  "identity": {
    "companyId": "<companyId>",
    "ledgerId": "<ledgerId>",
    "currency": "<CNY>",
    "periodId": "<YYYY-MM>"
  },
  "time": {
    "postedAt": "2026-12-31T11:00:00Z",
    "confirmedAt": "2026-12-31T12:00:00Z"
  },
  "runs": [
    {
      "runId": "<交付包 runId>",
      "executionId": "<executionId>",
      "businessId": "<businessId>",
      "candidateReconciliation": [
        {
          "slot": "<slot>",
          "accountCode": "<accountCode>",
          "side": "debit",
          "amount": "<amount>",
          "reconciled": true
        }
      ]
    }
  ],
  "notes": "<补充说明；不得包含真实企业敏感资料>"
}
```

## 4. 填写规则

1. **独立取得**：`authority.authorizedSource` 必须是交付清单之外、由授权方提供的
   独立来源；不得由本目录的 manifest/raw 自证。
2. **逐项核对**：`candidateReconciliation` 必须覆盖该运行的全部候选分录，且
   `side`/`amount`/`accountCode`/`slot` 与原始候选一致；缺项或错配不得声称已确认。
3. **身份一致**：企业、账套、币种、期间必须与交付包一致。
4. **时点合理**：`postedAt` 不早于执行结束；`confirmedAt` 不早于 `postedAt`。
5. **范围明确**：`authority.scope` 说明覆盖对象与期间，不得跨账套复用。
6. **不写回**：本模板只用于展示层组织，不修改任何引擎输出或冻结状态。
7. **不依赖快照**：不得用 `snapshot-draft.json` 作为入账依据。
8. **摘要非权威**：不得仅凭本地 SHA-256 或布尔声明声称外部权威。

## 5. 与交付包/证据索引的关系

- 交付包的 `evidence-index.json` 只索引**原始引擎文件**，并明确
  `hostPostingEvidence.generated = false`。
- 宿主的本模板是**独立文件**；交付包不包含它，也不校验它的权威性。
- 交付报告§8 只说明如何组织，不展示“已确认入账”运行。

## 6. 未验证

真实外部系统、真实凭证号、真实授权与操作者权限均不在本任务范围；本模板只是
填写规范，不证明任何真实入账。
