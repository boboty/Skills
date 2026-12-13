# 摊销快照内容与承接（amortization snapshot）

快照文件头、版本目录、确认、原子发布、并发锁与版本替代沿用已验收的
`month_end_snapshot.py`（本模块不复制该机制）。本文件只说明摊销模块自有的
`content` 对象与承接口径。

## content 字段

```json
{
  "objectId": "intangible-001",
  "category": "INTANGIBLE_ASSET",
  "originalAmount": "36000.00",
  "residualValue": "0.00",
  "amortizableBase": "36000.00",
  "termMonths": 36,
  "monthsAmortized": 10,
  "cumulativeAmortization": "10000.00",
  "remainingMonths": 26,
  "netCarryingAmount": "26000.00",
  "startMonth": "2026-02",
  "lastAmortizationMonth": "2029-01"
}
```

| 字段 | 说明 |
|---|---|
| `objectId` | 稳定对象 ID |
| `category` | 摊销类别；变化视为不支持变动并阻断 |
| `originalAmount` / `residualValue` | 原值与残值，须与当前台账一致 |
| `amortizableBase` | 原值 − 残值 |
| `termMonths` | 期限 |
| `monthsAmortized` | 截至该期已摊销月数（0..termMonths） |
| `cumulativeAmortization` | 累计摊销；非末期 = 月定额 × 已摊销月数，末期 = 基数 |
| `remainingMonths` | 剩余月数 = 期限 − 已摊销 |
| `netCarryingAmount` | 净值 = 原值 − 累计摊销 |
| `startMonth` / `lastAmortizationMonth` | 起月与到期月 |

## 承接口径

- 常规跨月（含 12 月 → 次年 1 月）：只接受紧邻上期、唯一有效、已确认且摘要链
  一致的前序；前序 `content` 必须与当前台账、期限和起止月逐项一致。
- 首次建档 / 期中接入：必须显式提供经确认的期初基线；缺失阻断，不视为零。
- 重跑：从同一确认起点重算，禁止在上次试算余额上累加；同指纹重跑判定为
  `duplicate`，不新增明细或候选。
- 到期后：已摊销月数 = 期限、累计 = 基数、剩余 = 0，不再生成候选。
- 跳月、错链、摘要不符、多有效版本、未确认：阻断并保留证据，不取最近修改时间、
  不自动修复。
- 更正：保留旧版本，新版本以 `supersedes` 指向旧版；已入账金额变化须另附调整
  确认，程序不自动冲销、不反关账。

快照只保证本地文件层面的原子与单发布者；摘要与本地文件不能证明跨设备唯一或
操作者身份，外部确认人仍须核实账簿事实、撤回与授权。
