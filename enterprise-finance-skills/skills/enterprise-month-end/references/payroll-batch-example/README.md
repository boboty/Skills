# payroll-batch 虚构样例

本目录是工资批量主路径 `accrue` / `basis` 的**完全虚构**示例。企业、部门、科目、
金额均为虚构，不对应任何真实企业、员工或工资数据。

- `payroll-2026-12.json`：一份完整的首次批量文档（政策、科目、映射、4 个部门/费用
  性质行），用于 1 次调用完成首次导入。字段说明见 `../batch-payroll-accrual.md`。
- `payroll-2027-01.json`：次月工资表样例（仅演示按月提供数据；真实使用时替换为
  该月真实汇总，不得直接把上月金额当作本月事实）。
- `basis-update-2027-02.json`：可复用科目映射与费用归属的变更样例，生效期间为
  `2027-02`；生效前的期间不受影响。
- `payroll-2027-02.json`：变更生效后的当月工资表样例，复用已保存的政策与映射，
  因此不再重复给出 `policy` / `accountMapping`。
- `reuse-2027-03.json`：一份**完整可运行**的 JSON 沿用文档（含账套身份、期间与
  `reusePreviousStandard`，不含本期工资行），通过 `--input` 传入。

在安装包根目录（`<skill>` 为安装后的 `enterprise-month-end` 目录）依次执行：

```sh
# 1) 首次导入：记住依据 + 计算 2026-12 + 输出建议凭证（1 次调用）
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2026-12 \
    --input <skill>/references/payroll-batch-example/payroll-2026-12.json \
    --save-basis --state /tmp/efs-payroll-state --out /tmp/efs-payroll-2026-12

# 2) 次月：提供该月工资表
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-01 \
    --input <skill>/references/payroll-batch-example/payroll-2027-01.json \
    --state /tmp/efs-payroll-state --out /tmp/efs-payroll-2027-01

# 3) 变更可复用参数（带生效期间）
python3 -I -B -S <skill>/scripts/payroll_accrual.py basis \
    --action update --state /tmp/efs-payroll-state \
    --input <skill>/references/payroll-batch-example/basis-update-2027-02.json

# 4) 生效期起使用新配置（工资表复用已保存政策 / 映射）
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-02 \
    --input <skill>/references/payroll-batch-example/payroll-2027-02.json \
    --state /tmp/efs-payroll-state --out /tmp/efs-payroll-2027-02

# 5) 没有 2027-03 工资表时：通过完整 JSON 文档显式沿用 2027-02
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-03 \
    --input <skill>/references/payroll-batch-example/reuse-2027-03.json \
    --state /tmp/efs-payroll-state --out /tmp/efs-payroll-2027-03

# 6) 查看已保存依据与期间
python3 -I -B -S <skill>/scripts/payroll_accrual.py basis \
    --action show --state /tmp/efs-payroll-state
```

没有本月工资表时，只能显式声明沿用上月：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py accrue \
    --period 2027-03 --state /tmp/efs-payroll-state \
    --reuse-previous-standard --reuse-declaration "本月沿用上月标准且无变化" \
    --out /tmp/efs-payroll-2027-03
```

说明：

- 次月必须提供该月工资汇总表，或明确声明“本月沿用上月标准且无变化”；程序不会
  自动沿用上月金额。
- “上月”严格指紧邻的上一自然月：该期没有记录时程序拒绝，需提供该期数据或在声明中
  显式给出 `previousPeriodId`，不会自动回退更早月份。
- `accrue` 文档中的 `effectivePeriod` 不得晚于 `--period`；未来生效的变更请用
  `basis --action update` 记录，不要在当月调用里提前生效。
- 首次导入后，任何政策 / 映射 / 归属**变更**都必须显式 `effectivePeriod`
  （`basis --action update` 也只接受显式 `effectivePeriod`，不能用 `periodId` 代替）；
  只重发未变化的内容不需要。
- 阻断 / 部分阻断只输出诊断，不会写或覆盖 state 中的 `basis.json` 与期间记录。
- 输出目录中 `payroll-batch-result.json` 是完整结果，`summary.md` 是人读摘要，
  `details.csv` 是逐组件明细。有候选凭证时写出 `voucher.json` / `vouchers.json`
  （模块契约 `efs/payroll-batch-voucher/v1`，含 `posted=false`）以及
  `voucher-v1.json` / `vouchers-v1.json`（冻结 `efs/voucher/v1` 导出，供公共解析器）。
- 所有凭证都是 `candidate` 且 `posted=false`，仅用于外部复核，不会自动入账。
