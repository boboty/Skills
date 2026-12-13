---
name: enterprise-month-end
description: 企业月末处理技能包（当前实现 EFS-02 固定资产折旧引擎）。当用户要求按单个稳定固定资产和自然月做直线法折旧的月末试算、复算、跨月承接或确认发布时调用；材料必须显式传入且为虚构数据，程序只生成候选凭证与月末快照，不记账、不关账、不申报、不联网。
---

# 企业月末处理 Skill（enterprise-month-end）

本包是 `enterprise-finance-skills` 子工程的**首个可独立安装的业务 Skill**。当前版本只
实现 EFS-02 **固定资产折旧引擎**：按一个稳定资产、一个自然月、一套账，使用显式的
版本化资产台账、折旧政策和经确认的前序快照，计算直线法折旧并生成候选凭证与待确认
的月末快照。摊销、工资、费用计提、损益结转等后续阶段不在本包内。

所有企业、科目、金额、来源编号和期间都是**虚构样例**。程序不扫描目录、不读取真实
账簿、不推导身份、不连接数据库或 Web、不产生任何正式记账、关账、申报或支付动作。

## 能力边界

- ✅ 单资产、单月份、单账套、单本位币的直线法折旧；年限平均法；显式起止月规则
  （`MONTH_AFTER_IN_SERVICE` / `IN_SERVICE_MONTH`，`DISPOSAL_MONTH` /
  `MONTH_BEFORE_DISPOSAL`）；尾期补齐且不越过残值；提足停止；处置；期中接入。
- ✅ 跨月快照的版本化读取、前序摘要链、显式确认后的原子发布、版本替代、并发与
  中断防护；同一月重算不累加、历史不重复发候选。
- ❌ 双倍余额递减、年数总和、减值、税会差异、辅助核算维度、红字凭证、外币折算、
  正式记账/过账/关账/申报、通用规则引擎或任务调度。缺企业会计政策、折旧政策或
  用途科目映射时**阻断**，不猜测、不使用默认政策。

## 运行环境

- Python **3.9+**，仅标准库；建议以 `python3 -I -B -S` 隔离用户站点包运行。
- 包内自带固定版本的 `scripts/efs_core/`，入口只从自身目录加载，不依赖 Git 根、
  `PYTHONPATH`、软链接、联网下载或另一个 Skill。

## 命令

以下命令均以本包目录为基准。`<skill>` 指包内 `enterprise-month-end/` 目录。

```sh
# 1. 试算并写出候选结果（不发布）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py run \
    --materials <材料目录> --store <受控状态目录> --out <输出目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>] \
    [--execution-id <UUID>] [--started-at <UTC时间>]

# 2. 复算并核对已记录结果（只读材料与状态）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py verify \
    --materials <材料目录> --store <受控状态目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>]

# 3. 凭显式外部确认原子发布本月快照
python3 -I -B -S <skill>/scripts/enterprise_month_end.py publish \
    --materials <材料目录> --store <受控状态目录> \
    --confirmation <期末确认文件> \
    [--confirmation-evidence <外部过账/调整证据表>] \
    [--result <待发布结果，默认 materials/month-end-result.json>] \
    [--out <输出目录>]

# 4. 显式授权的版本更正/替代（保留旧版本）
python3 -I -B -S <skill>/scripts/enterprise_month_end.py publish \
    --materials <材料目录> --store <受控状态目录> \
    --confirmation <新确认文件> --confirmation-evidence <新证据表> \
    --result <新结果> \
    --correction-authorization <更正授权文件> \
    --correct-current-version <预期当前版本> \
    --correct-current-sha256 <预期当前摘要>
```

退出码契约：入口/材料错误返回 `2`，并在标准错误输出稳定的
`EFS_VERIFY_FAILED code=... path=...` 与 `decision=rejected`，不回显被拒绝的原始值。
业务阻断（如 `blocked` 结果）不视为入口错误：`run` 仍返回 `0` 并写出
`status=blocked` 的结果与问题列表，调用方**必须**读取 `status`/`decision` 而不能只看
退出码。

## 材料目录（全部显式，缺一即阻断）

| 文件 | 说明 |
|---|---|
| `workspace-binding.json` | 外部工作区绑定 `(companyId, ledgerId, currency)` |
| `company.json` / `accounting-policy.json` / `chart-of-accounts.json` / `accounting-period.json` | EFS-01 公共上下文 |
| `asset-ledger.json` | 版本化资产台账（原值、残值、年限、启用日、用途、政策引用） |
| `depreciation-policy.json` | 版本化折旧政策（方法、起止月规则、用途→科目映射） |
| `review.json` / `review-evidence.json` / `history.json` | 月末复核依据、引用表与显式历史 |
| `month-end-result.json` / `execution-record.json` / `voucher.json` / `depreciation-result.json` | `verify` 时与已记录结果逐项核对 |

`run` 首次建档或期中接入必须显式给出 `--opening` 与 `--opening-confirmation`；找不到
前序不能被解释为零。`run` 只写 `--out`，`verify` 不写任何材料，`publish` 只写
`--store`（以及可选的 `--out`）。

## 跨月与确认

- 状态按 `<store>/<companyId>/<ledgerId>/<module>/<objectId>/<periodId>/vNNNNNN.json`
  定位，只把完整原子改名后的 `vNNNNNN.json` 当作前序；临时文件与遗留发布锁不作为状态。
- 连续月份必须紧邻且链上摘要一致；跳月、错链、旧版失效、歧义多版本、未确认、
  中断残留一律阻断并保留证据。
- 发布只能由**显式外部确认**触发：确认须匹配企业、账套、币种、模块、对象、期间、
  内容摘要与结果摘要，`unresolvedMatters` 为空；确认不改变原执行、候选或复核。
- `posted`：确认须携带完整正式过账投影（确认内 `posting`，或经
  `--confirmation-evidence` 提供同摘要投影），并按原执行 ID、账套、期间、币种与
  `slot`/科目/方向/金额逐项核对；无候选或投影不符一律拒绝。
- `notRequired`：只适用于**没有候选凭证**且确无应入账金额的结果，并须有非空理由；
  有候选的月份不能以 `notRequired` 推进，也不能靠把复核改成 `posted` 重跑 `new` 来
  获得确认。
- 更正/替代必须经 `--correction-authorization` 显式授权，并给出预期当前版本与摘要；
  旧版本文件与身份保留，新版本以 `supersedes` 指向旧版，旧前序的后继随即失效。
  已入账金额发生变化时，还须提供明确的调整确认（`adjustment` 证据）；程序不自动
  冲销、不反关账。期间关闭时阻断发布与更正。
- 同一月重算从同一确认起点重算，不在上次试算余额上累加；同指纹重跑判 `duplicate`，
  不重复生成候选；旧版本被替代后不再作为前序。

## 版本

- Skill 版本：`1.0.0`
- 模块：`fixed-asset-depreciation`，模块版本：`1.0.0`
- 公共层：`efs_core` `1.0.0`
- 契约版本：`v1`
- 版本摘要写入包内 `manifest.json` 与 `SHA256SUMS`，可独立核对。

## 包内目录

```text
enterprise-month-end/
├── SKILL.md                 本说明
├── manifest.json            版本、入口与逐文件摘要
├── SHA256SUMS               逐文件 SHA-256
├── scripts/                 入口、折旧模块、月末组合与快照机制、efs_core 副本
└── references/              契约闭包（contracts/）与模块说明、输入模板
```

## 限制

- 材料一致性通过**不等于**业务状态已确认，也不表示已记账。
- 摘要、ID 与布尔声明不能证明操作者身份或跨设备唯一；外部复核人负责确认账簿事实、
  撤回与授权的真实性。
- 本包不包含真实企业资料；禁止向企业默认政策写入任何内容。
