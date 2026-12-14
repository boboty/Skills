# EFS-ACT-12 差额调整 / 凭证更正（difference-adjustment / voucher-correction）

## 1 标识与能力状态

| 项 | 值 |
|---|---|
| 动作 ID | `EFS-ACT-12` |
| 动作键 | `difference-adjustment` / `voucher-correction` |
| 所属模块 | 共享机制（`month_end_snapshot.py`）+ 契约边界（`EFS-01-contracts.md` 5.3） |
| 包内入口 | `scripts/enterprise_month_end.py publish`（折旧）与 `scripts/amortization_cli.py publish`（摊销）；**周期计提入口没有更正参数** |
| 模块版本 | 依赖各模块自身版本 |
| 契约版本 | `v1` + `efs/month-end-snapshot/v1` |
| 能力状态 | **部分实现** |
| 分类标注 | `Transform` + `Verify` |
| 交付阶段 | EFS-02/03/05 内随共享机制交付 |

**已覆盖子集**：
1. **折旧与摊销入口**对已发布快照的**显式授权更正/替代**（保留旧版本、`supersedes`、
   旧前序后继失效）；
2. 已入账金额变化时必须提供**调整确认**（`adjustment` 证据）才允许更正；
3. 差额的**边界规则**：只报告 `roundingDelta` 与净额差额，不做归属、不生成补平科目；
4. 已 `posted` 后指纹变化一律 `conflict`，不重发全额。

**未覆盖（无入口、明确排除）**：
1. **周期计提入口的已发布版本更正**：`periodic_accrual.py publish` 没有
   `--correction-authorization` / `--correct-current-version` /
   `--correct-current-sha256`，其 `store.publish` 也不传 `correction`；同一期间
   已有不同确认版本时只会得到 `EFS_SNAPSHOT_CONFLICT`（内容相同则幂等返回）。
2. 差额计算业务（新应计额 vs 正式账簿净额的系统性比较）——**没有差额引擎**；
3. **调整凭证生成**（adjustment voucher）；
4. 跨期调整、以前年度损益调整、反结账；
5. 对已 `posted` 结果自动冲销或自动反冲。

> 三种"改"必须分开：历史层撤回/候选替代（五个入口都有，`replace` 判定）、
> `publish` 快照授权更正（仅折旧/摊销）、已入账后内容变化（一律阻断、无差额引擎）。

## 2 目的与适用条件

**目的（已实现部分）**：当已发布的月末承接状态需要修正时，**在折旧或摊销入口**、
显式授权下保留旧版本、发布新版本，并让旧前序的后继失效；当差额涉及已入账金额时，
要求另附调整确认，避免用"更正"掩盖账实差异。

**适用**：

- 已存在一个已确认、已发布的快照版本（`currentVersion` + `currentSha256` 明确）；
- 入口是 `enterprise_month_end.py`（折旧）或 `amortization_cli.py`（摊销）——
  周期计提入口不适用（无参数，见 §1"未覆盖"）；
- 外部给出更正授权，且授权指向同一企业/账套/模块/对象/期间与当前版本；
- 若旧版已 `posted` 且金额变化，另附 `adjustment` 确认。

**不适用**：周期计提入口；期间已关闭；无当前版本；授权与当前版本不符；
试图用更正代替差额调整。

## 3 输入契约

| 字段 | 类型 / 约束 | 必选 | 来源 | 权威 | 单位 | 期间 |
|---|---|---|---|---|---|---|
| `--correction-authorization` | 授权对象：`companyId`、`ledgerId`、`module`、`objectId`、`periodId`、`currentVersion`、`currentSha256`、授权时间/人 | 是（更正时） | 外部授权 | 财务负责人 | — | 当期 |
| `--correct-current-version` | 预期当前版本号（正整数） | 是（更正时） | 外部 | 状态目录实际版本 | — | — |
| `--correct-current-sha256` | 预期当前版本整份摘要 | 是（更正时） | 外部 | 状态目录实际摘要 | — | — |
| `--confirmation` | 新的期末确认（`posted` 须带完整过账投影，或经 `--confirmation-evidence` 提供同摘要投影） | 是 | 外部 | 外部确认 | — | 当期 |
| `--confirmation-evidence` | 外部过账/调整证据表 | `posted` 时 | 外部 | 外部确认 | — | 当期 |
| 调整确认（`adjustment`） | 旧版已 `posted` 且金额变化时的调整依据 | 是（该情形） | 外部 | 财务负责人 | 本位币 | 调整期间 |

## 4 处理步骤

1. 重新装配材料并复算；传入的 `--result` 必须与复算结果逐字节一致
   （`EFS_RESULT_INCONSISTENT`）。
2. 三个更正参数必须同时提供；缺一即 `EFS_INPUT_REQUIRED`。
3. 在持锁状态下读取当前有效版本，核对授权与 `currentVersion`/`currentSha256`
   逐项一致；不一致 → `EFS_SNAPSHOT_CORRECTION_INVALID`。
4. 校验新确认满足发布条件（身份、期间、币种、模块、对象、`contentSha256`、
   `resultSha256`、`unresolvedMatters` 为空）。
5. 旧版 `posted` 且新旧投影金额不同 → 必须有调整确认，否则
   `EFS_SNAPSHOT_CORRECTION_INVALID`。
6. 分配下一版本号，写 `supersedes` 指向旧版；旧版本文件与身份保留。
7. 原子发布；旧前序的后继随即失效（依赖它的后续月份停止承接）。
8. 打印 `EFS-02 publish: OK` 与 `periodId`/`version`/`snapshot` 摘要。

## 5 规则与判定

- **入口范围**：更正/替代参数只在折旧（`enterprise_month_end.py`）与摊销
  （`amortization_cli.py`）的 `publish` 上存在；周期计提（`periodic_accrual.py`）
  的 `publish` 不接受这些参数，调用会因未识别参数返回 `rc=2`，源码也不传
  `correction`，因此不能对已发布版本做授权更正。
- **不混淆三种机制**：历史层撤回/候选替代（`replace` 判定，五个入口都有）≠
  `publish` 快照更正（仅折旧/摊销）≠ 已入账差额处理（无引擎，一律阻断）。
- **只报告差额**：`roundingDelta = amount − rawAmount` 精确保留；
  `posted` 投影与原候选按 `(slot, accountCode, side)` 精确加总比较；
  差额为零保留复核依据、不生成凭证；差额非零须另经授权。
- **不自动补平**：不把差额塞给末行、不生成补平科目、不自动冲销。
- **不反结账**：期间关闭时阻断发布与更正；已关账期间转人工。
- **不重发全额**：指纹变化且已入账 → `conflict`，不生成全额新候选；
  **不计算应计差额**（没有差额引擎），只保留证据并交人工/后续动作。

**阻断码**

| 代码 | 含义 |
|---|---|
| `EFS_SNAPSHOT_CORRECTION_INVALID` | 无当前版本、授权不符、缺调整确认 |
| `EFS_SNAPSHOT_CONFLICT` | 不同内容且未声明替代 |
| `EFS_SNAPSHOT_UNCONFIRMED` | 无确认或确认不可发布 |
| `EFS_SNAPSHOT_BUSY` | 并发发布 |
| `EFS_RESULT_INCONSISTENT` | 传入结果与复算不一致 |
| `EFS_INPUT_REQUIRED` | 更正参数不完整 |
| `EFS_PERIOD_CLOSED` | 期间已关闭 |

## 6 输出

- 新版本快照文件 `vNNNNNN.json` + `vNNNNNN.confirmation.json`；
- 旧版本保留，新版本 `supersedes` 指向旧版；
- **不产生**调整凭证、不产生冲销分录、不改变已过账账簿。

## 7 历史、防重与重跑

- 每次更正都是新版本，旧版本不删除；历史链检查后继是否失效。
- 更正后重新执行时，从新的确认起点重算，不在旧试算余额上累加。
- 同内容重复发布幂等，返回既有版本，不新增版本号。

## 8 不支持范围与未来接入

不支持：差额计算业务、调整凭证生成、跨期调整、以前年度损益调整、反结账、自动冲销。

未来接入（缺口 G5）：需要新增"调整动作"契约与模块自有对象（调整单号、原业务、
原执行、正式凭证、差额依据、调整期间），仍不得覆盖原账或自动反结账。

## 9 自检

```sh
# 折旧与摊销入口：publish --help 应列出三个更正参数
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/enterprise_month_end.py publish --help \
    | grep -c 'correction'
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/amortization_cli.py publish --help \
    | grep -c 'correction'

# 周期计提入口：没有这三个参数（预期输出 0）
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/periodic_accrual.py publish --help \
    | grep -c 'correction'

# 用未识别参数调用周期计提更正，预期 rc=2
python3 -I -B -S dist/2.0.0/enterprise-month-end/scripts/periodic_accrual.py publish \
    --materials /dev/null --store /dev/null --confirmation /dev/null \
    --correction-authorization /dev/null --correct-current-version 1 \
    --correct-current-sha256 deadbeef; echo "rc=$?"
```
