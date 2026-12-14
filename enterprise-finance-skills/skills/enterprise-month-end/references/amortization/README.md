# 通用摊销模块（EFS-03，amortization）

本目录是 `enterprise-month-end` 包内 **EFS-03 通用摊销引擎** 的专属参考资料。
所有企业、科目、金额和来源均为**虚构**，仅用于说明字段与边界。

## 批量摊销主路径（推荐，先读这里）

普通月度批量摊销请使用**批量入口**，只读
[`../batch-amortization.md`](../batch-amortization.md) 即可完成首次导入、次月续算、
新增/变更与建议凭证；不需要 `review.json` / `history.json` / 确认书等治理材料，
也不要求宿主读源码或手算内部标识/摘要。

```sh
# 首次导入：一次调用完成 记住依据 + 计算当月 + 建议凭证
python3 -I -B -S <skill>/scripts/amortization_cli.py amortize \
    --period 2026-11 --input batch.json --save-basis --state <state_root> --out <out_dir>

# 次月续算：同一 state/company/ledger，不重传清单
python3 -I -B -S <skill>/scripts/amortization_cli.py amortize \
    --period 2026-12 --state <state_root> --company <id> --ledger <id> --out <out_dir>

# 已存账套的新增/变更
python3 -I -B -S <skill>/scripts/amortization_cli.py basis \
    --action add|update|show --state <state_root> [--input delta.json] \
    [--company <id> --ledger <id>]
```

下文 `run / verify / publish` 是**旧单对象入口**（材料目录 + 快照存储 + 审计治理材料），
仍保留且行为不变，但**不是普通批量摊销的默认路径**。批量入口与它共用同一套直线法
计算核（`amortization.straight_line_month` / `amortization.monthly_amount`）。

## 能力与边界

- ✅ 单对象、单自然月、单账套、单本位币的直线法摊销。
- ✅ 显式认定的两类可摊销对象：`INTANGIBLE_ASSET`（无形资产）与
  `LONG_TERM_DEFERRED_EXPENSE`（长期待摊费用）。
- ✅ 显式期限政策：起算规则（启用当月 / 启用次月）、期限月数、到期规则
  （到期当月 / 到期前一月）与可选的显式到期日，并交叉核对期限与到期日。
- ✅ 期初接入与跨期承接：必须提供经确认的期初或前期快照；支持期中接入和
  12 月 → 次年 1 月。
- ✅ 按期计提、尾期精确清零（最后一期用「可摊销基数 − 已累计」补齐，累计恰好
  等于基数）与到期停止（到期后不再计提）。
- ✅ 显式科目映射（借方费用科目、贷方累计摊销/待摊科目）。
- ✅ 复用已验收的月末装配与快照机制：未确认、错链、跳月、多有效版本、已入账
  变更均阻断；重跑不新增候选；更正须显式授权并保留旧版本。
- ❌ 提前终止：**不自行处理，直接阻断**（`EFS_AMORTIZATION_TERMINATION_UNSUPPORTED`）。
- ❌ 缺政策、政策版本不符、用途无映射、无效或不一致的期限：**阻断**，不猜测、
  不使用默认政策。
- ❌ 双倍余额递减、年数总和、减值、税会差异、辅助核算维度、红字凭证、外币折算、
  正式记账/过账/关账/申报、通用规则引擎。

## 与折旧模块的独立性

本模块只导入 `efs_core`、`month_end_assembly`、`month_end_snapshot` 与
`month_end_result`，**不导入** `depreciation.py`。折旧与摊销是两个独立的专业
模块，仅共用公共层与月末装配/快照机制。

## 材料清单（run / verify / publish 共用，全部显式）

| 文件 | 必需 | 说明 |
|---|---|---|
| `workspace-binding.json` | 是 | `{companyId, ledgerId, currency}`，外部建立，程序只读 |
| `company.json` | 是 | 企业身份与显示名 |
| `accounting-policy.json` | 是 | 精度 `scale` 与舍入 `rounding`（`HALF_UP` / `HALF_EVEN`） |
| `chart-of-accounts.json` | 是 | 当期科目快照；摊销费用与贷方科目须存在、启用且可记账 |
| `accounting-period.json` | 是 | 自然月首尾日与 `open` 状态；关账期间不得生成候选 |
| `amortization-ledger.json` | 是 | 单对象、单版本台账；显式认定类别、期限与金额 |
| `amortization-policy.json` | 是 | 单版本摊销政策；与台账引用的版本须逐字一致 |
| `review.json` / `review-evidence.json` | 是 | 显式复核依据与引用表；缺依据不能承接 |
| `history.json` | 是 | 显式历史数组；同月重算时必须列出原结果及原材料 |
| 期初快照 + 期初确认 | 首次/期中 | 经确认的期初基线，显式传入，缺失即阻断 |

## 命令

本模块提供独立入口 `scripts/amortization_cli.py`（与共享入口的正式接线属于
EFS-07 联合任务）。以下命令在安装包根目录执行（`<skill>` 为安装后的
`enterprise-month-end` 目录）：

```sh
# 试算并写出候选结果（不发布）
python3 -I -B -S <skill>/scripts/amortization_cli.py run \
    --materials <材料目录> --store <受控状态目录> --out <输出目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# 复算并核对已记录结果（只读材料与状态）
python3 -I -B -S <skill>/scripts/amortization_cli.py verify \
    --materials <材料目录> --store <受控状态目录>

# 凭显式外部确认原子发布本月快照
python3 -I -B -S <skill>/scripts/amortization_cli.py publish \
    --materials <材料目录> --store <受控状态目录> --confirmation <期末确认文件> \
    [--confirmation-evidence <外部过账/调整证据表>] [--result <待发布结果>]
```

退出码：入口/材料错误返回 `2`，并在标准错误输出 `EFS_VERIFY_FAILED code=...`；
业务阻断仍返回 `0` 且结果 `status=blocked`，调用方必须读取 `status`/`decision`。

## 虚构样例

`example/` 是可直接 `verify` 的完整虚构材料与期初快照存储：

```sh
python3 -I -B -S <skill>/scripts/amortization_cli.py verify \
    --materials <skill>/references/amortization/example \
    --store <skill>/references/amortization/example/snapshot-store
```

样例对象为 36,000.00 元、36 个月的虚构软件著作权，2026-01-15 启用，启用次月起摊，
2026-12 为第 11 期。

## 安全边界

- 不读取真实企业资料、不联网、不写企业默认政策。
- `verify` 只读；`run` 只写 `--out`；`publish` 只写受控 `--store`。
- 材料通过 `verify` 只表示内部一致，**不代表已确认或已记账**。
