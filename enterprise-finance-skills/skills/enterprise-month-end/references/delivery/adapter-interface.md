# 未来系统适配输出接口及边界（EFS-A03）

本文件定义一个**目标系统无关**的适配请求形态，供未来工程外的“薄适配器”使用。
当前包内**没有**任何具体系统适配器，也**不**写导入文件、不调用外部系统。这里只
定义接口、判断规则和阻断边界。

## 1. 基本原则

1. **柔性只在宿主/适配层**：自然语言、字段别名、单位、来源编号的转换由适配层
   完成；进入运行时后一切刚性（ADR-A01-01）。
2. **适配必须显式、可追溯**：每个目标字段都要能指回来源指针、来源值、是否权威。
3. **不猜、不补零、不换汇、不改期间、不猜科目**（`external-boundaries.md` 第 6 节）。
4. **未知即阻断**：未知目标字段、未知目标版本、缺失的必需字段、缺失的辅助核算
   维度，一律 `blocked`，不得“先用默认值导进去试试”。
5. **不宣称可安全导入**：即使映射齐全，也只到 `ready-for-external-review`，正式
   导入由外部系统与复核人完成。

## 2. 适配请求 `efs/delivery-adapter-request/v1`

```json
{
  "schemaVersion": "efs/delivery-adapter-request/v1",
  "requestId": "adapter-req-demo-001",
  "targetSystem": {
    "systemId": "example-erp",
    "systemVersion": "v1",
    "exportProfile": "month-end-voucher-import",
    "profileKnown": true
  },
  "source": {
    "deliveryPackId": "efs/delivery-pack/v1",
    "runId": "depreciation-2026-12",
    "executionId": "00000000-0000-4000-8000-000000000201",
    "companyId": "demo-joint-01",
    "ledgerId": "ledger-joint-001",
    "periodId": "2026-12",
    "currency": "CNY"
  },
  "mapping": [
    {
      "targetField": "voucher.date",
      "sourcePointer": "/candidateVouchers/0/date",
      "sourceValue": "2026-12-31",
      "authoritative": true,
      "notes": "来自候选凭证，等外部复核"
    }
  ],
  "dimensions": [
    {
      "targetDimension": "department",
      "value": "dept-prod",
      "source": "payroll-source/allocations/departmentId",
      "authoritative": true
    }
  ],
  "unresolved": [
    {
      "targetField": "voucher.auxProject",
      "reason": "target requires an auxiliary project dimension that the public contract does not carry",
      "code": "ADAPTER_AUXILIARY_DIMENSION_MISSING",
      "severity": "blocking"
    }
  ],
  "decision": "blocked"
}
```

## 3. 字段规则

| 规则 | 判定 |
|---|---|
| `targetSystem.profileKnown=false` 或版本不支持 | `blocked`（`ADAPTER_TARGET_VERSION_UNSUPPORTED`） |
| 目标字段不在该 export profile 中 | `blocked`（`ADAPTER_TARGET_FIELD_UNKNOWN`） |
| 目标必需字段没有映射 | `blocked`（`ADAPTER_REQUIRED_FIELD_UNMAPPED`） |
| 映射的 `authoritative=false`（来自推测/默认） | `blocked`（`ADAPTER_AMBIGUOUS_MAPPING`） |
| 同一目标字段出现多个不同来源值 | `blocked`（`ADAPTER_AMBIGUOUS_MAPPING`） |
| 金额小数位/单位与目标不一致且无显式换算规则 | `blocked`（`ADAPTER_UNIT_OR_SCALE_MISMATCH`） |
| 期间/币种/账套与源不一致 | `blocked`（`ADAPTER_PERIOD_OR_CURRENCY_MISMATCH`） |
| 目标要求辅助核算维度，但公共契约没有该维度 | `blocked`（`ADAPTER_AUXILIARY_DIMENSION_MISSING`） |
| 来源系统/编号无法验证 | `blocked`（`ADAPTER_SOURCE_UNVERIFIED`） |
| 试图把候选当正式凭证/生成正式号 | `blocked`（`ADAPTER_POSTING_NOT_AUTHORITATIVE`） |
| 全部必需字段权威映射齐全 | `ready-for-external-review`（**仍不是**“可安全导入”） |

## 4. 未知字段与辅助核算：必须提示/阻断

月末公共契约（`references/contracts/`）只覆盖企业、政策、科目表、期间、凭证、执行记录、
月末结果。以下内容**不在**公共契约里，目标系统若要求，必须阻断：

- 辅助核算维度：部门、项目、客户、供应商、员工、成本中心、产品、合同等；
- 外币与本位币折算、汇率、汇率日期；
- 税码、税率、发票号、申报期间；
- 正式凭证类型、凭证字号、审核人、过账批次；
- 目标系统特有的自定义字段。

处理方式：

1. 在 `dimensions` 中显式列出目标维度；能指回已显式提供来源的才 `authoritative=true`；
2. 指不回去的，写入 `unresolved`，`severity=blocking`；
3. `decision` 只能为 `blocked`；
4. 展示层必须提示“未知目标字段/辅助核算，禁止导入”，不得显示“可安全导入”。

## 5. 决策语义

| decision | 含义 | 后续 |
|---|---|---|
| `blocked` | 至少一个 blocking 未解决 | 回宿主提问/补材料；不得生成导入文件 |
| `ready-for-external-review` | 映射齐全、全部权威 | 交外部复核人；由外部系统导入与过账 |

`ready-for-external-review` **不等于**“可安全导入”，更不等于“已入账”。适配器
不写正式凭证号、不设置 `posted`、不触发过账。

## 6. 与既有裁决的关系

- ADR-A01-01：柔性只在适配层；运行时刚性。
- ADR-A01-04：正式账务事实、业务计算依据、Skill 执行事实三层互不替代。
- ADR-A01-08：能由权威系统原生给出的事实优先复用，Skill 只校验与承接。
- ADR-A01-14：绑定即身份；适配不得跨账套复用输出。
- `external-boundaries.md`：生产领料、制造费用分配、生产成本、往来核销、正式结账
  都不在本 Skill 内。

## 7. 不得做的事

- 不实现具体系统适配器、不写导入文件、不联网；
- 不把候选凭证、预测余额、快照草稿送进任何正式账簿；
- 不用默认科目、默认部门、默认汇率补齐；
- 不把“映射成功”说成“导入成功”或“已入账”；
- 不在未知目标字段/辅助核算上宣称“可安全导入”。
