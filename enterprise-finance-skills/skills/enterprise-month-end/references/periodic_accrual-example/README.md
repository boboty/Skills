# 周期性费用计提虚构样例（EFS-05）

本目录全部为虚构数据，仅用于离线复验 `periodic-expense-accrual` 专业模块。
不读取真实企业资料，不记账、不关账、不付款、不申报。

## 场景

- 企业 `demo-acme`，账套 `ledger-001`，本位币 `CNY`。
- 费用事项 `expense-item-001`：虚构办公场地月度租金，范围
  `虚构办公场地月度租金`，`ACCRUAL`，期间 `2026-01`～`2026-12`，频率
  `MONTHLY`，每次 `1200.00`，借 `6602`、贷 `2241`，反转政策 `NONE`。
- 期初基线 `2026-02`：已发生 2 次，累计 `2400.00`，状态 `accrued`。
- 本期 `2026-03`：第 3 次发生，计提 `1200.00`，累计 `3600.00`，剩余 9 次。

## 文件

| 文件 | 说明 |
|---|---|
| `workspace-binding.json` … `accounting-period.json` | 公共上下文 |
| `periodic-accrual-item.json` | 稳定费用事项 |
| `periodic-accrual-policy.json` | 模块配置白名单 |
| `review.json` / `review-evidence.json` / `history.json` | 本期复核与显式历史 |
| `opening-snapshot.json` / `opening-confirmation.json` | 期初基线与其确认 |
| `month-end-result.json` / `execution-record.json` / `voucher.json` | 本月结果、执行记录、候选凭证 |
| `periodic-accrual-result.json` | 专业计算证据（计划、前序、累计、反转政策） |
| `snapshot-draft.json` | 待显式确认的月末快照草稿 |
| `confirmation.json` / `confirmation-evidence.json` | 外部期末确认与正式过账投影（演示发布） |
| `summary.txt` | 本次运行摘要 |

## 复验命令

从子工程根目录执行（`STORE` 为临时受控状态目录，首次运行会写入期初基线）：

```sh
python3 -I -B -S skills/enterprise-month-end/scripts/periodic_accrual.py run \
    --materials skills/enterprise-month-end/references/periodic_accrual-example \
    --store "$STORE" \
    --out /tmp/efs05-example-out \
    --opening skills/enterprise-month-end/references/periodic_accrual-example/opening-snapshot.json \
    --opening-confirmation skills/enterprise-month-end/references/periodic_accrual-example/opening-confirmation.json \
    --execution-id 33333333-3333-4333-a333-333333333333 \
    --started-at 2026-03-31T10:00:00Z

python3 -I -B -S skills/enterprise-month-end/scripts/periodic_accrual.py verify \
    --materials skills/enterprise-month-end/references/periodic_accrual-example \
    --store "$STORE"

# 演示显式外部确认后的本地快照发布（非真实记账）
python3 -I -B -S skills/enterprise-month-end/scripts/periodic_accrual.py publish \
    --materials skills/enterprise-month-end/references/periodic_accrual-example \
    --store "$STORE" \
    --confirmation skills/enterprise-month-end/references/periodic_accrual-example/confirmation.json \
    --confirmation-evidence skills/enterprise-month-end/references/periodic_accrual-example/confirmation-evidence.json
```

`verify` 成功只说明材料内部一致、可由同一材料复算，不表示已记账或已关账；
候选凭证的 `status` 恒为 `candidate`。
