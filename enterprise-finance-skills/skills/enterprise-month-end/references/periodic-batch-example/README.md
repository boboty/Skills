# 周期费用计提批量虚构样例（EFS-07）

本目录全部为虚构数据，仅用于离线复验 `periodic-expense-accrual` 的**批量主路径**
（`periodic_accrual.py basis` / `accrue`）。不读取真实企业资料，不记账、不关账、不付款、
不申报，也不生成任何自动冲销。

## 场景

- 企业 `demo-acme`，账套 `ledger-001`，本位币 `CNY`，政策 `scale=2`、`HALF_UP`。
- `rent-001`：虚构办公场地月度租金，`ACCRUAL`，`2026-01`～`2026-12`，`MONTHLY`，
  每次 `1200.00`，借 `6602`、贷 `2241`，`NONE`。
- `ins-001`：虚构季度保险费，`ACCRUAL`，`2026-01`～`2026-12`，`QUARTERLY`，
  每次 `900.00`，`MANUAL_ONLY`（模块从不自动冲销）。
- `add.json`：`2026-12` 起新增的包装费 `pkg-001`（`300.00`/月，至 `2027-06`）。
- `update.json`：`rent-001` 自 `2026-04` 起每次金额由 `1200.00` 变更为 `1500.00`。

## 文件

| 文件 | 说明 |
|---|---|
| `batch.json` | 首次导入的完整批量 JSON（政策、科目、两个事项） |
| `add.json` | 新增事项增量（带 `effectivePeriod`） |
| `update.json` | 金额变更增量（带 `effectivePeriod`） |

## 复验命令

从安装包根目录执行（`<skill>` 为安装后的 `enterprise-month-end` 目录；`STATE` 为
临时状态根，必须在安装目录之外）：

```sh
# 1. 首次导入：保存依据 + 计算 2026-01 + 建议凭证（1 次调用）
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-01 --input <skill>/references/periodic-batch-example/batch.json \
    --save-basis --state "$STATE" --out /tmp/efs07-out-2026-01
# EFS-07 accrue: period=2026-01 status=computed voucher=candidate items=2 total=2100.00

# 2. 次月续算：只给期间与状态根
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-02 --state "$STATE" --out /tmp/efs07-out-2026-02
# EFS-07 accrue: period=2026-02 status=computed voucher=candidate items=2 total=1200.00

# 3. 新增事项（2026-12 起生效）
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action add --state "$STATE" \
    --input <skill>/references/periodic-batch-example/add.json

# 4. 金额变更（2026-04 起生效）
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action update --state "$STATE" \
    --input <skill>/references/periodic-batch-example/update.json

# 5. 变更后计算 2026-05：累计 = 3×1200 + 2×1500 = 6600.00
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2026-05 --state "$STATE" --out /tmp/efs07-out-2026-05
# EFS-07 accrue: period=2026-05 status=computed voucher=candidate items=2 total=1500.00

# 6. 查看已记依据
python3 -I -B -S <skill>/scripts/periodic_accrual.py basis \
    --action show --state "$STATE"

# 7. 全部到期后仍可连续查询（三个事项均 expired，无候选凭证）
python3 -I -B -S <skill>/scripts/periodic_accrual.py accrue \
    --period 2027-07 --state "$STATE" --out /tmp/efs07-out-2027-07
# EFS-07 accrue: period=2027-07 status=computed voucher=no_accrual items=3 total=0.00
```

## 预期结果（虚构样例）

| 期间 | 本期计提合计 | 说明 |
|---|---|---|
| `2026-01` | `2100.00` | 租金 `1200.00` + 季度保险 `900.00`；凭证借 `6602` / 贷 `2241` |
| `2026-02` | `1200.00` | 保险非发生月份，`not-scheduled`、当期 `0.00`、累计 `900.00` |
| `2026-05`（变更后） | `1500.00` | 租金累计 `6600.00`；`pkg-001` 尚未生效，列入 `notEffectiveItemIds` |
| `2027-07`（全部到期后） | `0.00` | 三个事项均 `expired`、`voucherStatus=no_accrual`、无候选凭证 |

每期输出：`periodic-batch-result.json`、`summary.md`、`details.csv`；科目齐全且无阻断时
另有 `voucher.json`（`efs/voucher/v1`、`status=candidate`、借贷精确平衡、无零额分录）。
该公共凭证文件按冻结 schema **不含** `posted` 字段；未入账由批量结果顶层
`posted=false` 与凭证 `status=candidate` 共同表达。

候选凭证只是建议，不代表已入账；正式过账由外部财务系统完成。
