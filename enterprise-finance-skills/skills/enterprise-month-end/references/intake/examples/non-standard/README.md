# 非标准资料 → 五个模块的有效输入（虚构）

本示例用五份**形式不统一**的中文资料构造出五个模块的契约输入，并用**实际入口**验证。
资料不是输入格式：有手写体式卡片、中文表格、合同摘要、系统导出文本、空白格与
"约/预计"措辞；结构化输入由映射后构造。

## 资料（`source/`）

| 文件 | 内容 | 非标准之处 |
|---|---|---|
| `01-会计政策与核算口径.md` | 方法、起算、残值率、科目映射、分类规则 | 自然语言条款 |
| `02-固定资产与无形资产卡片.md` | 两张卡片 | 中文标签、空白格、"由系统计算"、备注换算 |
| `03-2026年12月工资汇总.md` | 工资五金额 + 实发 | 混用"约 26.8 万元"与精确值；实发是干扰项 |
| `04-办公场地租赁合同摘要.md` | 租期、年租金、季付、摊销 | 年/季/月三种口径并存 |
| `05-2026年12月调整后余额表.md` | 已确认余额表 | 中文列名、"借/贷"、千分位 |

## 独立映射（`intake-map.json`）

把每个被采用的字段记成一条：`module`、`target`（文件 + JSON Pointer）、`value`、
`class`（七类之一）、`locator`（资料位置）、`alias`、`rule`、`policyRef`、`note`。
另有 `notAdopted`（实发、价税合计、导出批次、空白项、近似值）与 `openQuestions`
（推测项）。**该文件不属于任何 Schema，引擎不读取。**

映射覆盖：`user_fact`、`authorized_query`、`confirmed_policy`、`derivation`；
`missing` 与 `inference` 在 `notAdopted` / `openQuestions` 中处理；`conflict` 见 `../conflict/`。

## 构造出的输入（`constructed/`）

| 目录 | 模块 | 关键结果（虚构） |
|---|---|---|
| `efs-02-fixed-asset/` | 固定折旧 | 月折旧 1,187.50，`dep-production`，5101 借 / 1602 贷 |
| `efs-03-amortization/` | 摊销 | 月摊销 3,000.00，`amort-operations`，6602 借 / 1702 贷 |
| `efs-04-payroll/` | 工资 | `wages` 268,000.00 + `employer` 64,320.00；个人承担只在明细 |
| `efs-05-periodic/` | 周期计提 | 12 月计提 3,000.00，累计 36,000.00，`accrual` |
| `efs-06-profit-close/` | 损益结转 | 5 张候选；收入 820,000.00 转 4103，费用 650,000.00 转 4103 |

每个模块目录都包含完整公共上下文与 `review`/`review-evidence`/`history`；折旧、
摊销、周期计提另含 `opening-snapshot.json` 与 `opening-confirmation.json`（虚构期初基线）。

## 复现（在本 Skill/安装包根目录；源码树中即 `skills/enterprise-month-end/`）

```sh
S=scripts
C=references/intake/examples/non-standard/constructed
E="${TMPDIR:-/tmp}/efs-a02-repro"   # 本地一次性输出目录，可删除；不属于安装包内容
rm -rf "$E" && mkdir -p "$E/s2" "$E/s3" "$E/s5" "$E/o2" "$E/o3" "$E/o5"

# 1) 固定资产折旧：run 播种期初、生成候选；再 verify 核对记录结果
python3 -I -B -S $S/enterprise_month_end.py run \
    --materials $C/efs-02-fixed-asset --store $E/s2 --out $E/o2 \
    --opening $C/efs-02-fixed-asset/opening-snapshot.json \
    --opening-confirmation $C/efs-02-fixed-asset/opening-confirmation.json \
    --execution-id 00000000-0000-4000-8000-000000000201 --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/enterprise_month_end.py verify \
    --materials $C/efs-02-fixed-asset --store $E/s2

# 2) 摊销
python3 -I -B -S $S/amortization_cli.py run \
    --materials $C/efs-03-amortization --store $E/s3 --out $E/o3 \
    --opening $C/efs-03-amortization/opening-snapshot.json \
    --opening-confirmation $C/efs-03-amortization/opening-confirmation.json \
    --execution-id 00000000-0000-4000-8000-000000000202 --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/amortization_cli.py verify --materials $C/efs-03-amortization --store $E/s3

# 3) 工资
python3 -I -B -S $S/payroll_accrual.py --input $C/efs-04-payroll --output $E/payroll.json \
    --execution-id 00000000-0000-4000-8000-000000000204 --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/payroll_accrual.py --input $C/efs-04-payroll --verify $C/efs-04-payroll/result.json

# 4) 周期计提
python3 -I -B -S $S/periodic_accrual.py run \
    --materials $C/efs-05-periodic --store $E/s5 --out $E/o5 \
    --opening $C/efs-05-periodic/opening-snapshot.json \
    --opening-confirmation $C/efs-05-periodic/opening-confirmation.json \
    --execution-id 00000000-0000-4000-8000-000000000205 --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/periodic_accrual.py verify --materials $C/efs-05-periodic --store $E/s5

# 5) 损益结转
python3 -I -B -S $S/profit_close.py --bundle $C/efs-06-profit-close/bundle.json
```

> 折旧/摊销/周期计提的 `verify` 依赖同一次 `run` 播种的 `--store`；store 是一次性的，
> 不要复用其他模块或别的月份。`verify` 通过只表示材料能复现记录结果，不表示已入账。

## 本示例证明什么

- 松散资料可以构造出**既有契约**的有效输入，且五个真实入口都接受；
- 已提供的事实直接采用（不重复追问）；单位、方向、千分位只做显式规范化；
- 空白不等于零（空白项列入 `notAdopted`，不进入输入）；
- 工资的应发/实发/个人/单位四类口径没有混用；
- 关键事实定位在独立映射中，没有污染契约对象。
