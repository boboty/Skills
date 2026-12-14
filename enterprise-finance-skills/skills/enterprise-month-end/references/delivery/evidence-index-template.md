# 证据索引模板（EFS-A03）

证据索引把每个运行与其**输入证据角色**、**原始输出文件**和**外部权威证据**对应
起来，便于复核者追溯“哪次执行、用了什么、生成了什么”。它只做索引与完整性
标记，不证明业务事实。

## 1. 运行内证据（`executionRecord.evidence`）

| runId | role | sha256 | 说明 |
|---|---|---|---|
| depreciation-2026-12 | chart | `<64 hex>` | 当期科目快照 |
| depreciation-2026-12 | company | `<64 hex>` | 企业身份 |
| depreciation-2026-12 | opening | `<64 hex>` | 期初承接（与 previous 互斥） |
| depreciation-2026-12 | period | `<64 hex>` | 会计期间 |
| depreciation-2026-12 | policy | `<64 hex>` | 政策 |
| depreciation-2026-12 | review | `<64 hex>` | 月末复核依据 |
| depreciation-2026-12 | source | `<64 hex>` | 模块专业来源 |

必有角色：`chart`、`company`、`period`、`policy`、`review`、`source`；
需要前序时增加 `opening` 或 `previous`，二者**互斥**。同一运行内角色唯一，
按 `role` 升序排列。

> 证据摘要证明“输入内容一致”，**不**证明操作者身份、**不**证明已入账、
> **不**证明跨设备唯一。

## 2. 原始文件索引

| runId | role | path | sha256 | size |
|---|---|---|---|---|
| depreciation-2026-12 | result | raw/depreciation/month-end-result.json | `<64 hex>` | `<bytes>` |
| depreciation-2026-12 | professional | raw/depreciation/depreciation-result.json | `<64 hex>` | `<bytes>` |
| profit-close-2026-12 | result | raw/profit_close/happy-run-2026-12.json | `<64 hex>` | `<bytes>` |

规则：

- `path` 用**相对路径**（相对交付清单所在目录），不使用绝对业务路径；
- `sha256` 为小写 64 位十六进制，按文件字节计算；
- `size` 为字节数；
- 原始文件一旦生成不再改写；派生展示不得回写原始文件；
- 缺失的文件保持缺失，不补造摘要。

## 3. 外部权威证据由宿主单独维护（不在本索引）

本索引**只索引原始引擎文件**，不生成、不校验、也不因任何本地确认产生“外部权威
证据”条目。`sample/evidence-index.json` 明确声明 `scope: raw-engine-files-only`
与 `hostPostingEvidence.generated = false`。

宿主若另行取得授权的独立权威来源确认，应按 `posting-evidence-template.md` 与
`templates/host-posting-evidence.json` **单独**维护证据文件，至少包含：外部对象/
正式凭证号/来源定位、权威状态与授权来源、企业/账套/币种/期间、`postedAt`/
`confirmedAt`、范围、与候选逐项核对结果。该文件不属于交付包；交付工具不读取、
不校验、不写回。

## 4. 样例中的实际索引

`sample/evidence-index.json` 由 `tools/delivery_convert.py` 生成，包含 8 次运行的
**全部 23 个原始文件**（`result` / `payload`、`professional`、`executionRecord`、
`voucher`、`snapshot`、`summary`）；不含任何外部权威证据：

```json
{
  "schemaVersion": "efs/delivery-evidence-index/v1",
  "scope": "raw-engine-files-only",
  "files": [
    {
      "path": "raw/depreciation/month-end-result.json",
      "role": "result",
      "runId": "depreciation-2026-12",
      "sha256": "<64 hex>",
      "size": 1234
    }
  ],
  "hostPostingEvidence": {
    "generated": false,
    "template": "posting-evidence-template.md"
  }
}
```

`sample/checks.json` 会逐文件重新计算 sha256 并核对一致。

## 5. 完整性 vs 权威性

| 问题 | 证据索引能回答 | 不能回答 |
|---|---|---|
| 文件有没有被改过 | 能（sha256 一致） | — |
| 用了哪版政策/科目/期间 | 能（角色 + 摘要） | 政策是否被有权人批准 |
| 是否已入账 | 不能 | 需要宿主另行取得的授权独立权威来源证据（本索引不提供） |
| 操作者是谁 | 不能 | 摘要/ID/布尔声明都不证明身份 |
| 是否跨设备唯一 | 不能 | 需要外部确认流程 |

## 6. 禁止项

- 不用绝对路径、真实企业路径或个人信息填充索引；
- 不把摘要当成授权、审批或入账凭证；
- 不用同一摘要冒充不同证据；
- 不删除已列出的原始文件后仍保留索引；
- 不在索引里写“已入账”等超出证据范围的结论。

## 7. 核对方式

`tools/delivery_check.py` 对每个 `rawFiles[].path` 重新计算 sha256，并与交付包
记录比较；同时校验声明的 raw 清单与该运行 raw 目录的实际文件集合一致（不遗漏、
不重复、不引用不存在文件）。它还会校验 `sourceSystem`/`sourceId` 与证据、整个
渲染投影与 raw 一致、standalone `execution-record`/`voucher`/`summary` 与内嵌结果
一致，以及证据角色齐全、唯一、有序、`opening`/
`previous` 互斥、摘要为 64-hex。
