# 月末快照、确认与版本（EFS-02）

## 状态布局

受控状态目录 `<store>` 下按业务键定位，每个版本两个文件：

```text
<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/
    v000001.json                 完整快照（原子改名后才可见）
    v000001.confirmation.json    该版本的显式确认
```

- 只把正则 `vNNNNNN.json` 匹配的完整文件当作状态；`.tmp` 临时文件与 `.publish.lock`
  遗留锁不作为状态，也不被读取为前序。
- 顶层 `previousSha256` 指向前一自然月**唯一有效**版本的整份摘要；`supersedes`
  只在更正版本中指向被替代版本。
- `basisRef` 指向确认对象 `{id, sha256}`。快照自身不含散列，摘要由引用方保存。

## 快照头

| 字段 | 说明 |
|---|---|
| `schemaVersion` | `efs/month-end-snapshot/v1` |
| `companyId` / `ledgerId` / `currency` / `module` / `objectId` | 与状态目录作用域一致 |
| `periodId` | `YYYY-MM` |
| `version` | 从 1 递增；发布时由存储分配 |
| `kind` | `opening`（期初基线，无前序、无执行）或 `month` |
| `status` | 首版仅 `confirmed` |
| `moduleVersion` | 计算实现版本 |
| `executionId` | 产生本快照的执行；期初为 `null` |
| `previousSha256` | 前序整份摘要；期初为 `null` |
| `supersedes` | 被替代版本摘要；非更正为 `null` |
| `content` | 模块自有的不透明内容（累计、剩余、净额、起止月等） |

## 确认文件

`kind` 为 `opening-baseline`（期初）或 `period-close`（发布本月）。期末确认必须匹配
企业、账套、币种、模块、对象、期间、`contentSha256` 与 `resultSha256`，并满足：

- `financialStatus` 为 `posted` 或 `notRequired`；
- `posted` 须携带完整正式过账投影：确认内 `posting` 对象，或经
  `--confirmation-evidence` 提供的同摘要 `posting` 证据。投影按原执行 ID、账套、
  期间、币种与 `(slot, accountCode, side)` 金额逐项与原始候选核对，无候选或任一
  不符即拒绝；`postingRef` 的摘要必须与投影一致。
- `notRequired` 须附非空 `reason`，且只适用于**没有候选凭证**的结果；有候选时拒绝。
- `unresolvedMatters` 为空数组；任何未决事项都阻断发布；
- 确认的身份、内容摘要与结果摘要与实际对象逐项相等，否则拒绝。

确认是**独立于复核**的外部证据；发布不再要求 `review.financialStatus` 与确认一致，
也不允许通过把复核改成 `posted` 重跑 `new` 来获取确认。

## 发布与并发

- 发布先在持锁状态下持久化确认文件，回读校验快照临时文件后再 `os.replace` 原子
  改名；因此不会被读取到“没有确认的快照”。未完整发布不可作为前序。
- 通过 `O_CREAT|O_EXCL` 的 `.publish.lock` 保证单发布者；已持锁时返回
  `EFS_SNAPSHOT_BUSY`，不重复推进。
- 相同内容重复发布幂等，返回既有版本，不新增版本号；不同内容且未声明替代时返回
  `EFS_SNAPSHOT_CONFLICT`。
- 更正/替代必须显式提供 `--correction-authorization`、预期当前版本与摘要，并且在
  持锁状态下重新核对有效版本后才分配下一版本；旧版本文件与身份保留，新版本以
  `supersedes` 指向旧版，旧前序的后继随即失效。
- 旧版为 `posted` 且新旧投影金额不同时，必须提供明确的 `adjustment` 确认；否则
  返回 `EFS_SNAPSHOT_CORRECTION_INVALID`。程序不自动冲销、不反关账；期间关闭时
  阻断发布与更正。

## 承接规则

| 情形 | 动作 |
|---|---|
| 常规跨月（含 12 月→次年 1 月） | 仅接受紧邻上期、唯一有效、已确认且摘要链一致的前序 |
| 首次建档 / 期中接入 | 必须显式提供经确认的期初基线；缺失阻断，不视为零 |
| 重跑 | 从同一确认起点重算，禁止在上次试算余额上累加 |
| 跳月 / 错链 / 摘要不符 / 多有效版本 | 阻断并保留证据，不取最近修改时间、不自动修复 |
| 更正 | 保留旧版本，另存更正版本与替代关系；依赖失效月份停止承接 |
| 并发 / 中断残留 | 核对既有结果；遗留锁或临时文件不作为状态 |

本机制只保证本地文件层面的原子与单发布者；摘要与本地文件不能证明跨设备唯一或
操作者身份，外部确认人仍须核实账簿事实、撤回与授权。
