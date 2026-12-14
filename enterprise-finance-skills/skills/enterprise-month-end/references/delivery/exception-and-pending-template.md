# 异常 / 待确认模板（EFS-A03）

本模板规定交付展示如何列出**异常**与**待确认事项**。原则：不隐藏、不降级、
不自行“修复”，也不把待确认说成已完成。

## 1. 异常表

| 列 | 含义 |
|---|---|
| `code` | 稳定错误码（引擎给出） |
| `severity` | `warning` / `blocking` |
| `path` | JSON Pointer 字段路径 |
| `message` | 引擎消息（稳定、不回显被拒原始值） |
| `runId` | 归属运行 |
| `impact` | 对展示状态的影响 |
| `next` | 下一步（解决/复核/外部确认） |

规则：

- `blocking` → 运行必须显示“阻断”，且候选必须为空；不得降级为 warning。
- `warning` → 至少显示“待复核”；有候选也不能当“干净交付”。
- 一个运行可有多条异常；按 `severity` 降序、`code` 升序展示。
- 异常码与字段路径是**稳定接口**，不得改写或翻译成模糊描述。

### 1.1 样例：未确认调整阻断（损益结转）

| code | severity | path | message | 影响 |
|---|---|---|---|---|
| `PROFIT_CLOSE_TRIAL_BALANCE_DIGEST` | blocking | `/source/trialBalanceSha256` | the trial balance digest does not match the supplied balances | 阻断；无候选 |

含义：确认表摘要与实际余额不一致（外部确认后又加了未确认调整）。必须回到外部
权威来源重新确认，**不能**通过修改本地摘要或把复核改成 `posted` 绕过。

### 1.2 样例：量化到零待复核（工资）

| code | severity | path | message | 影响 |
|---|---|---|---|---|
| `PAYROLL_ZERO_ACCRUAL` | warning | `/source/allocations` | the confirmed summary produces no accrual amount at the policy scale | 待复核；无候选 |

明细：`rawAmount=0.001`、`amount=0.00`、`roundingDelta=-0.001`。尾差已报告，但
是否应保留这笔计提要由人判断，展示层不擅自归零或补平。

## 2. 待确认表

| 列 | 含义 |
|---|---|
| `kind` | `manual-review` / `external-confirmation` / `blocked` / `none` |
| `message` | 待办说明 |
| `owner` | 责任方（人工复核 / 外部系统 / 无） |
| `blocking` | 是否阻断推进 |
| `prerequisite` | 推进前必须具备的权威依据 |

### 2.1 `kind` 与状态的对应

| 展示状态 | 待确认类型 | 说明 |
|---|---|---|
| 已生成候选 | `external-confirmation` | 等待外部复核与权威过账依据 |
| 待复核 | `manual-review`（+ 可选外部确认） | 先解释 warning / 尾差 |
| 阻断 | `blocked` | 先解决 blocking，不得重发全额 |
| 已计算 | `none` | 本次无候选，无需外部确认 |
| 无需处理 | `none` | 引擎判定无发生，无需确认 |
| 已确认入账 | 不在离线待确认中 | 仅宿主另行取得授权权威来源后组织；离线工具不产生 |

### 2.2 样例：候选待外部确认

| kind | message | owner | blocking | prerequisite |
|---|---|---|---|---|
| `external-confirmation` | 候选 `status=candidate`，尚未入账；须外部复核并取得权威过账依据 | 外部复核/过账方 | 否（但不得入账） | 与候选逐项一致的 `posted` 投影 |

### 2.3 “已确认入账”不在离线待确认中

离线交付包**不会**产生“已确认入账”，也不产生 `confirmation-rejected` 或
`external-review`。候选的待确认只有 `external-confirmation`（等待外部复核）。
清单中的本地确认只作为提交复核材料，不参与状态推导。

宿主若另行取得授权的独立权威来源确认，应按 `posting-evidence-template.md` 组织
展示；该证据文件独立维护，不由交付工具生成、校验或写回。

## 3. 什么算“已解决”，什么不算

| 做法 | 是否算解决 |
|---|---|
| 宿主另行取得授权权威来源并按模板组织 | **算**（宿主展示；离线工具不生成该状态） |
| 提供本地确认（完整/最小/伪造/另传文件/重算摘要） | **不算**离线抬升，仍按引擎事实展示 |
| 外部权威来源重新确认并更新摘要 | **算**（阻断解除，可重跑） |
| 把本地 `review.financialStatus` 改成 `posted` 后重跑 | **不算**（禁止） |
| 手工改小 `trialBalanceSha256` 让它匹配 | **不算**（伪造证据） |
| 忽略 warning 直接交付 | **不算** |
| 把 blocking 降级成 warning | **不算** |

## 4. 展示用语

- 用“候选已生成，尚未入账”，不要用“已计提入账”。
- 用“阻断，需先解决”，不要用“稍后自动修复”。
- 用“待外部确认”，不要用“已确认”。
- 用“尾差只报告”，不要用“已自动补平”。
- 用“本期无需计提（引擎判定）”，不要用“余额为零”。

## 5. 禁止项

- 不隐藏任何 `blocking` / `warning`。
- 不把异常改写成“提示”或“无害”。
- 不自行生成解决方案、不自动冲销、不自动反结账。
- 不在没有权威依据时把待确认标记为完成。
- 不因“候选已生成”而跳过复核。
