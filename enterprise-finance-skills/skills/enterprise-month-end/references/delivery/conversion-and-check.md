# 转换与核对指引（EFS-A03）

本文件说明如何把五个入口的真实输出转成只读交付展示，并如何独立核对。转换与
核对都不调用模型、不联网、不访问数据库，只使用 Python 3.9+ 标准库。

## 1. 流水线

```text
五个入口 run / verify
        │  原始 JSON（month-end-result、专业证据、execution-record、voucher、payload）
        ▼
delivery-manifest.json       任务、身份、运行清单、不适用动作、外部权威证据、对账配置
        │
        ├── delivery_convert.py ──▶ delivery-pack.json
        │                         ├─ delivery-report.md
        │                         └─ evidence-index.json
        ▼
delivery_check.py ──▶ checks.json / checks.txt（PASS / FAIL）
```

- **转换器**：只搬移字段、计数、推导展示状态；**不做金额运算**。
- **核对器**：允许十进制验算（借贷平衡、尾差、明细与 slot 合计），重新读取原始
  文件，不信任转换器的结论。

## 2. 交付清单 `efs/delivery-manifest/v1`

| 字段 | 说明 |
|---|---|
| `schemaVersion` | `efs/delivery-manifest/v1` |
| `task` | `taskId`、`taskNumber`、`title`、`baseline`、`scope`、`disclaimer` |
| `identity` | `companyId`、`ledgerId`、`currency`、`periodId` |
| `scope` | 期间、运行数、模块清单、说明 |
| `runs[]` | 每次运行：`runId`、`module`、`label`、`actionIds`、`entryPoint`、`pattern`、`raw`、`resultFile`、`professionalFile`、`materials`、`objectId`、`expectation`、**`rawFiles`**（显式 role+path 清单，覆盖该运行全部原始文件） |
| `authoritativeConfirmations[]` | 本地确认，仅作**提交复核材料**；离线转换器不使用、不抬升（本样例为空） |
| `reconciliation` | 外部调整表路径 + 参与对账的运行 |
| `notApplicable[]` | 无引擎/外部职责动作 |

`pattern` 取值：

- `month-end`：`raw` 是目录（含 `month-end-result.json` 与可选专业证据），或单文件；
- `profit-close-payload`：`raw` 是 `{"monthEndResult": ..., "balanceVerification": ...}`。

`expectation` 是自检期望（如 `已生成候选`、`阻断`、`已计算`、`待复核`）。
转换器若不匹配会拒绝生成，避免“结果变了但报告没说”。

## 3. 命令

在 `<skill>/references/delivery/` 下（`<skill>` 为安装后的 `enterprise-month-end`
目录；源码工作树中为 `skills/enterprise-month-end/`）：

```sh
# 生成交付包、报告、证据索引
python3 -I -B -S tools/delivery_convert.py \
    --manifest sample/delivery-manifest.json \
    --out sample

# 独立核对
python3 -I -B -S tools/delivery_check.py \
    --manifest sample/delivery-manifest.json \
    --pack sample/delivery-pack.json \
    --out sample

# 反例回归（合法确认、错绑、缺项、篡改包）
python3 -I -B -S tools/delivery_regression.py
```

输出：

- `delivery-pack.json`（`efs/delivery-pack/v1`）
- `delivery-report.md`
- `evidence-index.json`（`efs/delivery-evidence-index/v1`）
- `checks.json` / `checks.txt`（`efs/delivery-check/v1`）

## 4. 新增一次运行

1. 用真实入口跑出原始 JSON，放进 `sample/raw/<name>/`；
2. 在 `delivery-manifest.json` 的 `runs` 增加一条，填 `module`、`raw`、`materials`、
   `expectation`；
3. 重新运行转换器；
4. 重新运行核对器；
5. 若 `expectation` 不匹配，先查清原因，**不要**改期望值来迁就结果。

## 5. 转换器的“不重算”保证

- 代码中**没有** `Decimal`，没有金额加减乘除；
- 金额、明细、候选、证据全部原样复制；
- 汇总只引用引擎自己的字段；
- 本地确认**不参与**状态推导；转换器不读取、不校验、不比较其布尔/状态/摘要。
- 离线转换器**永不**产生“已确认入账”；最高为“已生成候选”等六态之一。
- 可审计：

```sh
grep -n "Decimal(" tools/delivery_convert.py   # 应无输出（无十进制算术）
grep -n "float(" tools/delivery_convert.py     # 应无输出
```

## 6. 核对器检查什么

| 组 | 检查 |
|---|---|
| 身份 | 执行/候选/专业证据的企业、账套、期间、币种与清单一致 |
| 金额 | 十进制串、政策 scale、`roundingDelta = amount − rawAmount`、候选借贷相等且为正 |
| 方向 | `side` 合法；损益结转方向与分类 `closingEntrySide` 一致 |
| 科目 | 候选科目在当期科目表存在、启用、可记账 |
| 来源 | `sourceSystem`/`sourceId` 非空且执行记录、候选凭证、pack 一致；证据含 `source` 角色且齐全、唯一、有序、`opening`/`previous` 互斥、摘要 64-hex |
| 投影 | 交付包渲染的整个 execution/identity/source/professionalStatus/summary/differences/pending/displayState/stateBasis/details/candidates/rawFiles 与独立重算的期望投影逐字段相等 |
| 工件 | standalone `execution-record.json`/`voucher.json`/`summary.txt`/`snapshot-draft.json` 与内嵌结果逐项一致 |
| 清单 | `runs[].rawFiles` 与该运行 raw 目录实际文件集合一致；路径唯一；不扫描未声明的目录 |
| 状态 | `blocked` 无候选；候选恒 `candidate`；无正式凭证号、无 `posted`；展示状态与事实一致 |
| 权威边界 | 交付包不得含“已确认入账”运行；`postingPolicy.offlineDisplayClaimsPosted=false`；`reviewMaterials.appliedToDisplay=false`；任何 posted 声明判 FAIL；不得含 `authority` 字段 |
| 对账 | 四个模块候选行与独立外部调整表逐行一致（多集相等） |
| 边界 | 不适用动作确无引擎；交付包声明不导入/不登账/不重算/未知字段阻断 |
| 完整性 | 每个已声明原始文件重新计算 sha256；`evidenceIndex` 与全部声明文件逐项一致（样例 23 个） |

核对器输出 `verdict=PASS/FAIL`；任一失败退出码为 `1`，并逐项列出失败 ID。

## 7. 样例如何产生（可复现）

样例来自基线 `d10e88d` 上五个入口的真实运行，输入是仓库测试支持里构造的虚构
联合案例（同企业 `demo-joint-01`、同账套 `ledger-joint-001`、同本位币 `CNY`、
同期 `2026-12`）。`sample/materials/` 已包含全部显式输入，`sample/raw/` 是入口
原样写出的产物。可用包内 `scripts/` 重跑复现，例如：

```sh
S=scripts
M=references/delivery/sample/materials

# 折旧
python3 -I -B -S $S/enterprise_month_end.py run \
  --materials $M/depreciation --store /tmp/a03-store-dep --out /tmp/a03-out-dep \
  --opening $M/depreciation/opening-snapshot.json \
  --opening-confirmation $M/depreciation/opening-confirmation.json \
  --execution-id 00000000-0000-4000-8000-000000000201 \
  --started-at 2026-12-31T10:00:00Z

# 摊销
python3 -I -B -S $S/amortization_cli.py run \
  --materials $M/amortization --store /tmp/a03-store-am --out /tmp/a03-out-am \
  --opening $M/amortization/opening-snapshot.json \
  --opening-confirmation $M/amortization/opening-confirmation.json \
  --execution-id 00000000-0000-4000-8000-000000000202 \
  --started-at 2026-12-31T10:00:00Z

# 周期计提
python3 -I -B -S $S/periodic_accrual.py run \
  --materials $M/periodic-accrual --store /tmp/a03-store-pe --out /tmp/a03-out-pe \
  --opening $M/periodic-accrual/opening-snapshot.json \
  --opening-confirmation $M/periodic-accrual/opening-confirmation.json \
  --execution-id 00000000-0000-4000-8000-000000000204 \
  --started-at 2026-12-31T10:00:00Z

# 工资
python3 -I -B -S $S/payroll_accrual.py \
  --input $M/payroll --output /tmp/a03-payroll.json \
  --execution-id 00000000-0000-4000-8000-000000000203 \
  --started-at 2026-12-31T10:00:00Z

# 损益结转（正常 / 阻断 / 零余额）
python3 -I -B -S $S/profit_close.py --bundle $M/profit-close/bundle.json \
  --execution-id 00000000-0000-4000-8000-000000000205 \
  --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/profit_close.py --bundle $M/profit-close/bundle-negative.json \
  --execution-id 00000000-0000-4000-8000-000000000206 \
  --started-at 2026-12-31T10:00:00Z
python3 -I -B -S $S/profit_close.py --bundle $M/profit-close/bundle-zero.json \
  --execution-id 00000000-0000-4000-8000-000000000208 \
  --started-at 2026-12-31T10:00:00Z

# 工资量化到零
python3 -I -B -S $S/payroll_accrual.py \
  --input $M/payroll-zero --output /tmp/a03-payroll-zero.json \
  --execution-id 00000000-0000-4000-8000-000000000209 \
  --started-at 2026-12-31T10:00:00Z
```

重跑得到的原始 JSON 应与 `sample/raw/` **逐字节一致**（执行 ID、开始时间固定）。
`payroll-zero/result.json` 与 `profit_close/zero-balance.json` 直接拷贝入口写出的
字节，不用 `sort`/重新序列化代替；8/8 场景逐字节一致（R4 证据）。
`sample/raw/` 共 23 个原始文件，全部由 manifest `rawFiles` 显式声明并进入索引。
`sample/` 不发布 `store/` 与中间状态；`run` 会从显式期初自动播种受控状态目录。

## 8. 已知限制

- 转换器只覆盖五个已验收入口；08–11、13–14 与外部职责只列为“不适用”。
- 样例没有“已确认入账”运行：离线工具永不产生；本地确认不抬升，篡改包 posted
  声明一律 FAIL。由 `tools/delivery_regression.py` 覆盖。
- 样例没有真实“无需处理”运行；由 regression 中**明确标注为虚构合成**的规则覆盖
  用例验证（`currentStatus=expired` 且无候选）。
- 核对器是**开发/交付核对**，不是独立验收；独立验收由全新 Verifier 执行。
- 自测原始输出（运行日志、反例回归、逐字节复现、检查结果）归档在本 worktree 的
  gitignored `.cache/a03-evidence-r4/`，不随包发布；这是源码工作树的本地证据，
  不是安装包路径。
