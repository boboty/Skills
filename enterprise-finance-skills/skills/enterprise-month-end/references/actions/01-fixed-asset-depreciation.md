# EFS-ACT-01 固定资产折旧（fixed-asset-depreciation）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-01` |
| 动作键 | `fixed-asset-depreciation` |
| 所属模块 | `fixed-asset-depreciation` |
| 包内入口 | `scripts/enterprise_month_end.py` |
| 模块版本 | `1.0.0` |
| 契约版本 | `v1`（公共）+ 模块自有对象 `efs/asset-ledger/v1`、`efs/depreciation-policy/v1` |
| 能力状态 | **已实现** |
| 分类标注 | `Compute` |
| 交付阶段 | EFS-02（已验收） |

## 2 目的与适用条件

**目的**：对单个固定资产、单个自然月，按显式折旧政策计算本期折旧额，生成一条
折旧候选凭证，并给出可复算的专业证据与跨月承接状态。

**适用**：

- 单资产、单账套、单本位币、单自然月；
- 年限平均法（`STRAIGHT_LINE`）；
- 有显式、版本化资产台账与折旧政策，且政策覆盖当期；
- 首次建档或期中接入时，能提供经确认的期初快照；
- 常规跨月时，存在紧邻上期、唯一有效、已确认的前序版本。

**不适用**（命中即阻断，不降级处理）：

- 双倍余额递减、年数总和、工作量法等非直线法；
- 减值、税会差异、辅助核算维度、红字凭证、外币折算；
- 同一资产一期内多次变更、部分月份、跨月补提；
- 无政策、政策版本不符、用途无科目映射。

## 3 输入契约

### 3.1 公共上下文（`references/contracts/`，全部必选）

| 文件 | 关键字段 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|
| `workspace-binding.json` | `companyId`、`ledgerId`、`currency` | 外部工作区显式建立 | 外部绑定 | 币种代码 | 无（不含期间） |
| `company.json` | `companyId`、`ledgerId`、`name`、`currency` | 外部 | 企业主数据 | 本位币 | — |
| `accounting-policy.json` | `policyId`、`revision`、`validFrom`、`validTo`、`scale`、`rounding` | 外部确认的会计政策 | 企业会计政策 | 小数位 / 舍入模式 | 闭区间须覆盖整月 |
| `chart-of-accounts.json` | `chartId`、`revision`、`periodId`、`accounts[]`（`code`、`name`、`enabled`、`postable`） | 外部当期科目快照 | 账套科目表 | — | 当期 |
| `accounting-period.json` | `periodId`、`startDate`、`endDate`、`status` | 外部期间状态 | 总账期间 | — | 当期，须为自然月首尾日 |

### 3.2 专业对象（模块自有，无公共 Schema）

`asset-ledger.json`（`efs/asset-ledger/v1`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `assetId` | 单段 ID，跨执行稳定 | 是 | 固定资产台账 | 资产主数据 | — | — |
| `revision` | 正整数 | 是 | 台账版本 | 资产主数据 | — | — |
| `assetName` | 文本，仅显示，不进指纹 | 是 | 台账 | — | — | — |
| `usage` | 用途键，须存在于政策 `usageAccounts` | 是 | 台账 | 企业科目映射 | — | — |
| `depreciationPolicyId` / `depreciationPolicyRevision` | 须与随附政策逐字一致 | 是 | 台账 | 企业折旧政策 | — | — |
| `originalCost` | 非负金额，小数位 = `scale` | 是 | 台账 | 资产原值 | 本位币 | — |
| `residualValue` | 非负金额，须小于原值 | 是 | 台账 | 企业政策 | 本位币 | — |
| `usefulLifeMonths` | 正整数 | 是 | 台账 | 企业政策 | 月 | — |
| `inServiceDate` | `YYYY-MM-DD`，真实日历 | 是 | 台账 | 资产启用事实 | — | — |
| `disposalDate` | 可选，`YYYY-MM-DD` | 否 | 台账 | 处置事实 | — | 止月规则用 |

`depreciation-policy.json`（`efs/depreciation-policy/v1`）

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `policyId` / `revision` | 与台账引用一致 | 是 | 企业政策 | 企业会计政策 | — | 版本化 |
| `depreciationMethod` | 仅 `STRAIGHT_LINE` | 是 | 企业政策 | 企业会计政策 | — | — |
| `startRule` | `MONTH_AFTER_IN_SERVICE` / `IN_SERVICE_MONTH` | 是 | 企业政策 | 企业会计政策 | — | — |
| `endRule` | `DISPOSAL_MONTH` / `MONTH_BEFORE_DISPOSAL` | 是 | 企业政策 | 企业会计政策 | — | — |
| `usageAccounts[]` | 非空、按 `usage` 升序唯一 | 是 | 企业政策 | 科目映射 | — | — |
| `usageAccounts[].expenseAccountCode` | 借方费用科目 | 是 | 企业政策 | 科目映射 | — | 当期 |
| `usageAccounts[].accumulatedDepreciationCode` | 贷方累计折旧科目 | 是 | 企业政策 | 科目映射 | — | 当期 |

### 3.3 月末材料（必选）

| 文件 | 作用 |
|---|---|
| `review.json` | 本期复核依据（`asOf`、`validUntil`、`basisRef`、`financialStatus`、`historyExecutions`、`withdrawals`） |
| `review-evidence.json` | 复核引用表，`id → 依据对象` |
| `history.json` | 同业务显式历史；首次为 `[]` |
| `--opening` + `--opening-confirmation` | 首次建档 / 期中接入的经确认期初基线 |
| `month-end-result.json`、`execution-record.json`、`voucher.json`、`depreciation-result.json` | 仅 `verify` 时用于与已记录结果逐项核对 |

## 4 处理步骤

1. 从脚本自身目录加载 `scripts/efs_core/`，不依赖 Git 根、`PYTHONPATH` 或网络。
2. 严格加载全部材料（UTF-8、拒绝重复键/未知字段/非整数字面量），解析公共上下文与专业对象。
3. 核对 `workspace-binding` 与 `company` 的 `(companyId, ledgerId, currency)`；核对台账/政策的 `module` 与身份字段。
4. 核对期间为自然月首尾日且 `status=open`；政策有效期覆盖整月。
5. 由台账 + 政策构造 `source` 投影（`efs/asset-source/v1`），排除 `assetName` 等显示字段。
6. 解析前序快照：常规跨月取紧邻上期唯一有效版本；首次/期中要求显式期初。
7. 计算：`base = originalCost − residualValue`；`monthly = quantize(base / usefulLifeMonths)`；按起止月规则推导应计期数与 `monthsDepreciated`；末期用 `base − 已累计` 补齐尾差。
8. 构造候选凭证：借 `expenseAccountCode`、贷 `accumulatedDepreciationCode`，金额为当期折旧额，`slot = "dep-" + usage`。
9. 装配 `month-end-result`：明细、候选、`issues`、执行记录；按历史与指纹判定 `new`/`duplicate`/`conflict`/`replace`/`rejected`。
10. 写输出（`run`）或只读复算（`verify`）；`publish` 在显式外部确认下原子发布快照。

## 5 规则与判定

**起止月**

- 起月 `MONTH_AFTER_IN_SERVICE`：自启用次月；`IN_SERVICE_MONTH`：自启用当月。
- 止月 `DISPOSAL_MONTH`：含处置当月；`MONTH_BEFORE_DISPOSAL`：止于处置前一月。
- 未到起月、或已过止月（含处置/提足后）的月份输出 `no-depreciation`（零额，不生成分录）；已提足但未到最后一期视为期限不自洽。

**金额**

- 每月定额按政策 `scale`/`rounding` 量化；
- 最后一期金额 = 折旧基数 − 已累计折旧，累计恰好等于基数，且不越过残值；
- 若中途 `cumulative == base` 但未到最后一期，视为期限不自洽并阻断；
- 原值、残值的小数位必须等于 `scale`。

**科目**

- 两个科目必须在当期科目表中存在、`enabled` 且 `postable`；
- 不按编码前缀推测可记账性，不改写方向、不退回普通科目。

**阻断码**

| 代码 | 含义 |
|---|---|
| `EFS_ASSET_POLICY_MISSING` | 缺折旧政策或版本不符 |
| `EFS_ASSET_MAPPING_MISSING` | 用途无科目映射 / 映射重复或未排序 |
| `EFS_ASSET_TERM_INVALID` | 期限、基数、精度或累计越界 |
| `EFS_ASSET_PRIOR_MISMATCH` | 前序缺失或内容与台账不符 |
| `EFS_ASSET_SCHEDULE_MISMATCH` | 前序期数与推导计划不一致 |
| `EFS_ASSET_STATE_INVALID` | 身份、币种、模块或状态错配 |
| `EFS_SNAPSHOT_*` | 跳月、断链、多版本、并发、未确认、更正非法 |
| `EFS_PERIOD_CLOSED` | 期间已关闭 |
| `EFS_STRUCT_*` / `EFS_VALUE_*` / `EFS_FILE_MISSING` | 结构、取值、文件错误（入口拒绝，退出码 2） |

## 6 输出

`run` 写 `--out` 目录：

| 文件 | 内容 |
|---|---|
| `month-end-result.json` | `efs/month-end-result/v1` 完整结果 |
| `execution-record.json` | 单次执行记录 |
| `voucher.json` | 有候选时的第一张候选凭证（本动作恰一张） |
| `depreciation-result.json` | 专业证据（`efs/depreciation-result/v1`）：计划、月度定额、累计、净值、尾差 |
| `snapshot-draft.json` | 待显式确认的月末快照草稿 |
| `summary.txt` | `status`/`decision`/`businessId`/`executionId`/`candidates`/`snapshotDraft` |

明细 `detailId` 为单行（如 `d1`），`slot = dep-<usage>`，`voucherId = <executionId>/dep-<usage>`。
证据角色：`chart`、`company`、`period`、`policy`、`review`、`source`，需要前序时加
`opening` 或 `previous`（互斥）。

`publish` 只写受控 `--store`：
`<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json` 与
`vNNNNNN.confirmation.json`；临时文件与遗留锁不作为状态。

## 7 历史、防重与重跑

- 业务身份 `businessId = H(["efs-key-v1", companyId, ledgerId, periodId, module, sourceSystem, sourceId])`，`sourceId = assetId`。
- 同指纹重跑 → `duplicate`：不产生新明细/候选，只保留一条指向
  `/executionRecord/previousExecutionId` 的复核警告。
- 指纹变化且末版已 `posted` → `conflict`，`blocked`，不重发全额。
- 已入账金额变化需显式更正授权与调整确认；旧版本保留，新版以 `supersedes` 指向旧版。
- 重算从同一确认起点重算，禁止在上次试算余额上累加。

## 8 不支持范围与未来接入

不支持：非直线法、减值、税会差异、辅助核算维度、红字凭证、外币折算、月内多次变动、
部分月份、正式记账/过账/关账/申报、通用规则引擎、任务调度。

未来接入：若需减值或税会差异，须新增模块自有对象与 `schemaVersion`，不得修改公共
契约；若需与账务系统对接，由工程外适配器完成字段与科目映射。

## 9 自检

```sh
# 安装包内用随包虚构样例试算（<skill> 为安装后的 enterprise-month-end 目录）
OUT=$(mktemp -d)
python3 -I -B -S <skill>/scripts/enterprise_month_end.py run \
    --materials <skill>/references/delivery/sample/materials/depreciation \
    --store "$OUT/store" --out "$OUT/out" \
    --opening <skill>/references/delivery/sample/materials/depreciation/opening-snapshot.json \
    --opening-confirmation <skill>/references/delivery/sample/materials/depreciation/opening-confirmation.json \
    --execution-id 00000000-0000-4000-8000-000000000201 \
    --started-at 2026-12-31T10:00:00Z
cat "$OUT/out/summary.txt"   # 预期 status=success decision=new candidates=1

# 构建与核对安装包属于子工程源码命令（tools/ 与 dist/ 不随包安装）
python3 -I -B -S tools/build_package.py build
python3 -I -B -S tools/build_package.py verify --package dist/<skillVersion>/enterprise-month-end
```
