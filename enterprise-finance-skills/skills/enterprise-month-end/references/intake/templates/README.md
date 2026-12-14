# 中文参考模板（可选）

本目录给出五个模块的**中文参考模板**，只说明字段长什么样：中文名、内部字段、必选、
类型·单位·精度、说明与虚构示例。

> 模板**可选**，不是必填集合，也不是固定表头或运行时解析格式。包内没有"模板解析器"：
> 引擎只接受契约对象；资料可以来自任何格式，由宿主/适配层映射后构造。
> 不要把示例里的 `executionId`、摘要、科目编码当作固定值复用。

| 模板 | 模块 | 入口 | 说明 |
|---|---|---|---|
| `01-fixed-asset-depreciation.template.md` | `fixed-asset-depreciation` | `scripts/enterprise_month_end.py` | 资产台账 + 折旧政策 |
| `02-amortization.template.md` | `generic-amortization` | `scripts/amortization_cli.py` | 摊销台账 + 摊销政策 |
| `03-payroll-accrual.template.md` | `payroll-accrual` | `scripts/payroll_accrual.py` | 工资汇总 + 外部确认 |
| `04-periodic-accrual.template.md` | `periodic-expense-accrual` | `scripts/periodic_accrual.py` | 费用事项 + 模块配置 |
| `05-profit-close.template.md` | `profit-close` | `scripts/profit_close.py` | 已确认余额表 + 科目分类 |

相关：字段别名、条件必填、允许推导与禁猜规则见 `../field-dictionary.md`；
非标准资料的映射与缺失/冲突示例见 `../examples/`。
