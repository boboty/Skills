# payroll-accrual 虚构样例

本目录是 `payroll-accrual` 模块的**完全虚构**示例，仅用于演示输入格式与离线复验。企业、部门、账号、金额和确认人均为虚构，不对应任何真实企业、员工或工资数据。

> 这是**旧显式材料入口**（`--input/--output/--verify`）的样例，继续可用。普通月度
> 批量计提（单份批量 JSON、账套记忆、跨月续算）的样例见
> `../payroll-batch-example/`，说明见 `../batch-payroll-accrual.md`。

- 输入文件共 10 个，字段说明见上一层 `../payroll-accrual.md`。
- `result.json` 由模块以固定 `executionId`/`startedAt` 生成，是候选结果，不是已入账凭证。
- 复验命令（在安装包根目录执行，`<skill>` 为安装后的 `enterprise-month-end` 目录）：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <skill>/references/payroll-accrual-example \
    --verify <skill>/references/payroll-accrual-example/result.json
```

重新生成候选（会覆盖 `result.json`，仅用于开发）：

```sh
python3 -I -B -S <skill>/scripts/payroll_accrual.py \
    --input <skill>/references/payroll-accrual-example \
    --output /tmp/payroll-result.json \
    --execution-id 00000000-0000-4000-8000-000000000101 \
    --started-at 2026-12-31T10:00:00Z
```

`review.json` 中的 `basisRef`、`payroll-source.json` 中的 `confirmationRef` 和 `payroll-evidence.json` 的摘要相互绑定；手工改动任一金额、科目或版本都会导致复验失败，这是预期行为。
