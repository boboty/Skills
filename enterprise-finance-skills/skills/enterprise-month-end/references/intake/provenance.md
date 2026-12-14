# 事实分类与独立映射（provenance）

月末输入最大的风险不是"算错"，而是把**推测**当成**事实**、把**空白**当成**零**、
把**两处不一致**悄悄择一。本文件定义七类事实、独立映射的格式与使用规则。

## 1. 七类事实

| 类别 | 含义 | 能否直接进入结构化输入 | 处理方式 |
|---|---|---|---|
| `user_fact` 用户事实 | 用户/资料直接给出，明确、可定位 | ✅ 是 | 直接采用；不再追问 |
| `authorized_query` 授权查询 | 向已授权权威来源取得（账套绑定、科目表、期间状态、已确认期初/余额表） | ✅ 是 | 记录来源与查询时点 |
| `confirmed_policy` 确认政策 | 经确认的方法、起算规则、残值率、科目映射、分类规则 | ✅ 是（作为规则） | 只按政策执行，不取默认 |
| `derivation` 推导 | 在显式规则下由已知事实换算，可复算 | ✅ 是 | 必须登记规则与来源；结果落在契约精度 |
| `inference` 推测 | 由经验/上下文猜出，未获确认 | ❌ 否 | 只用于生成追问，不构造输入 |
| `missing` 缺失 | 资料未提供 | ❌ 否 | 必填则阻断相关动作；可选则说明后跳过 |
| `conflict` 冲突 | 两处来源不一致 | ❌ 否 | 不择一、不取平均；集中追问 |

一条事实只能归一类；同一字段若既有用户事实又有推导，以**更直接、可复核**的来源为准，
其余作为核对项记录，不重复采用。

## 2. 独立映射，不进核心 Schema

契约 Schema 只接收业务字段，且 `additionalProperties: false`；把"来源/分类/定位"
塞进契约会被引擎拒绝，也会污染计算指纹。因此关键事实的定位记录在**独立映射**中，
与结构化输入并列存放、由人复核，引擎从不读取。

独立映射的最小条目：

```json
{
  "module": "fixed-asset-depreciation",
  "target": "efs-02-fixed-asset/asset-ledger.json#/residualValue",
  "value": "6000.00",
  "class": "derivation",
  "locator": "source/02-...md §固定资产卡片「预计净残值率」+ 备注",
  "rule": "120,000.00 × 5% = 6,000.00",
  "policyRef": "source/01-...md §一「残值 5%」",
  "note": "空白不得按零；不得猜残值率"
}
```

字段说明：

| 键 | 作用 |
|---|---|
| `module` | 归属模块；`common` 表示跨模块公共上下文 |
| `target` | 结构化文件 + JSON Pointer（`#/a/b`），指向被采用的值 |
| `value` | 采用值（金额用字符串，保留精度） |
| `class` | 七类之一 |
| `locator` | 资料位置：文件 + 小节 + 行标签/单元格；自然语言资料用可复核的引文 |
| `alias` | 资料里的其他叫法（可选，用于同义词识别） |
| `rule` | 推导规则/换算公式（`derivation` 必填） |
| `policyRef` | 政策出处（涉及口径时填写） |
| `note` | 取舍理由、禁猜提示、核对说明 |

`notAdopted` 记录**看见但不采用**的事实（实发、价税合计、导出批次、空白项、近似值），
必须写理由；`openQuestions` 记录需要追问或已判定不影响的推测。

## 3. 使用规则

1. **先分类，再构造**：未分类的事实不得写入结构化输入。
2. **已提供不再问**：`user_fact`/`authorized_query`/`confirmed_policy` 已明确给出的，
   不重复追问；只有 `missing`/`conflict`/`inference` 才进入问题清单。
3. **空白不等于零**：空白记为 `missing`；必填空白阻断，可选空白注明后跳过。
4. **冲突不择一**：同一事实两值不一致记为 `conflict`，列出两处来源与影响，集中追问。
5. **推测不入输入**：`inference` 只生成问题；若其被证实，升级为 `user_fact`/`authorized_query`。
6. **推导可复算**：每条 `derivation` 必须有 `rule` 与来源，复核人能用同一规则重算。
7. **粒度到字段**：一个字段一条记录；同一字段的多个来源各记一条，并注明采用哪条。
8. **不进指纹**：独立映射不参与 `inputSha256`，也不改变业务身份；它是审计与追问的索引。

## 4. 示例

完整示例见 `examples/non-standard/intake-map.json`：它把五份虚构资料映射为五个模块的
结构化输入，覆盖 `user_fact`、`authorized_query`、`confirmed_policy`、`derivation`，
并在 `notAdopted` / `openQuestions` 中给出 `missing` 与 `inference` 的处理。
`examples/missing/` 与 `examples/conflict/` 给出阻断示例。
