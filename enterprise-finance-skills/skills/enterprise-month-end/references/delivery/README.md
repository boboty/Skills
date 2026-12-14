# 月末结果交付层（EFS-A03）

2026-12-14 · EFS-A03 · 基线 `d10e88d023f177f0d5ec6aa19c12588cca7f334d`

本目录是 `enterprise-month-end` 安装包的**只读结果交付与展示层**。它消费五个已验收
入口（折旧、摊销、工资、周期计提、损益结转）的**真实输出**，生成可复核的交付包、
展示报告、候选/异常/证据模板与未来系统适配边界。

**硬边界（R3）**：离线转换器/核对器**永不生成、核准或渲染“已确认入账”**。本地
确认文件、manifest 布尔、重算摘要、另传文件或完全匹配都只是**提交复核的材料**，
不能抬升状态。“已确认入账”只能由宿主在另行取得授权的独立权威来源确认后，按
`posting-evidence-template.md` 自行组织展示。

它**不是**记账系统、**不**导入、**不**登账、**不**审核、**不**结账、**不**重算金额。
候选凭证恒为 `status=candidate`；预测余额与快照都不是正式账簿事实。

> 本目录只新增文档、模板、一个确定性展示转换器、一个独立核对器与一个反例回归。
> 它不修改 `SKILL.md`、`references/` 共用索引、`references/actions/`、
> 公共契约（源码 `contracts/v1/`，包内 `references/contracts/`）、`efs_core/`、
> 计算引擎、快照/防重/证据机制或打包器。打包器已递归收录 `references/`，因此本
> 目录会随包发布。

## 1. 目录

| 路径 | 作用 |
|---|---|
| `README.md` | 本文件；交付层入口与 A04 关联契约 |
| `standard-output.md` | 标准输出：五个入口的产物、Schema 版本、字段来源、交付包结构 |
| `display-model.md` | 展示状态、推导优先级、冻结状态与“已确认入账”的宿主边界 |
| `detail-and-summary-template.md` | 五模块明细与汇总模板 |
| `candidate-voucher-template.md` | 通用候选凭证模板 |
| `exception-and-pending-template.md` | 异常 / 待确认模板 |
| `evidence-index-template.md` | 全部已声明原始文件的证据索引 + 宿主外部证据索引的边界 |
| `posting-evidence-template.md` | 宿主“已确认入账”证据模板与填写规则（不由工具生成） |
| `templates/host-posting-evidence.json` | 上述模板的可填写 JSON 占位 |
| `adapter-interface.md` | 未来目标系统适配输出接口及边界；未知字段/辅助核算阻断 |
| `conversion-and-check.md` | 转换与核对指引（含命令、反例回归、逐字节复现） |
| `tools/delivery_convert.py` | 确定性展示转换器：原始 JSON → 交付包 + 报告；不重算、不抬升入账 |
| `tools/delivery_check.py` | 独立核对器：身份/金额/方向/科目/来源/状态/边界；拒绝任何 posted 声明 |
| `tools/delivery_regression.py` | 反例回归：本地确认不抬升、篡改包 FAIL、无需处理合成覆盖 |
| `sample/` | 从五入口真实执行输出派生的虚构样例（原始 JSON + 证据 + 派生展示） |
| `sample/delivery-manifest.json` | 样例的任务、身份、运行清单、边界与不适用动作 |
| `sample/delivery-pack.json` | 由转换器生成的机器可读交付包 |
| `sample/delivery-report.md` | 由转换器生成的只读展示报告 |
| `sample/evidence-index.json` | 原始文件 sha256 索引（只含 raw 文件） |
| `sample/checks.json` / `sample/checks.txt` | 独立核对器的逐项结果 |
| `sample/README.md` | 样例来源、运行命令与限制 |

## 2. 七种展示状态（摘要）

| 状态 | 一句话 |
|---|---|
| 已计算 | 引擎算完且产出结果，但本次没有候选需要交付 |
| 待复核 | 有 warning、尾差或未决事项，须人工复核 |
| 已生成候选 | 有 `status=candidate` 的候选，等待外部复核 |
| 已确认入账 | **仅宿主**在另行取得授权的独立权威来源确认后组织展示；离线工具永不产生 |
| 无需处理 | 引擎明确判定本期无需计提/无发生，且无候选 |
| 阻断 | 有 blocking 问题或 conflict/rejected，候选必须为空 |
| 不适用 | 包内没有该动作的可执行引擎（外部职责或未实现） |

完整定义、推导优先级与反例见 `display-model.md`。

## 3. 使用（只读）

```sh
cd <skill>/references/delivery   # <skill> 为安装后的 enterprise-month-end 目录

# 1) 从原始输出生成交付包与报告（不重算、不抬升入账）
python3 -I -B -S tools/delivery_convert.py \
    --manifest sample/delivery-manifest.json \
    --out sample

# 2) 独立核对（身份/金额/方向/科目/来源/状态/边界）
python3 -I -B -S tools/delivery_check.py \
    --manifest sample/delivery-manifest.json \
    --pack sample/delivery-pack.json \
    --out sample

# 3) 反例回归（本地确认不抬升、篡改包 FAIL、无需处理合成覆盖）
python3 -I -B -S tools/delivery_regression.py
```

`delivery_check.py` 退出码 `0` 表示全部核对通过；`1` 表示存在失败项，逐项列在
`checks.txt`。任何交付包若声明某运行为“已确认入账”，核对器一律判失败。

## 4. 与 A04 最终入口的关联契约

A04 可以把本目录作为“结果展示与交付”的稳定落点。约定如下：

- 稳定入口：`<skill>/references/delivery/README.md`（本文件）。
- 机器可读结构：`efs/delivery-pack/v1`（见 `standard-output.md` 第 4 节与
  `sample/delivery-pack.json`）。
- 展示状态是**派生展示词汇**，不是引擎状态；A04 不得把它写回
  `executionRecord.status` 或候选 `status`。
- 离线交付包**不包含**“已确认入账”运行；A04 不得把任何本地确认当作该状态的依据。
  若宿主另行取得授权权威来源，使用 `posting-evidence-template.md` 组织展示。
- A04 引用样例时，应保留 `sample/delivery-manifest.json` 中的
  `task` / `identity` / `boundary`，不得把虚构样例描述成真实企业数据。
- A04 不得把本目录的模板当作新 Schema，也不得据此新增公共契约或引擎字段。
- A04 不得把 `已确认入账` 当作工具已证明的外部事实。

## 5. 权威与边界（必须保持）

1. **候选不是正式凭证**：`status=candidate` 恒不变，不出现正式凭证号。
2. **预测余额不是事实**：`snapshot-draft.json` 只是本期待确认的承接内容，不是总账。
3. **离线工具不核准入账**：本地确认只作为提交复核材料；只有宿主另行取得授权的
   独立权威来源确认后，才可组织“已确认入账”展示。
4. **未知目标字段或辅助核算一律阻断**：不猜、不补零、不换汇、不改期间；不得宣称
   “可安全导入”。见 `adapter-interface.md`。
5. **不做正式导入、登账、审核、结账**。
6. **展示格式不重复计算**：金额与状态引用引擎输出；转换器不含金额运算。
7. **来源与头部不可篡改**：核对器校验 `sourceSystem`/`sourceId`、证据，
   并对报告渲染的整个 execution/identity/source/status/summary/明细/候选做
   完整投影比较；`sample/raw/` 全部 23 个原始文件都进入证据索引。

## 6. 样例覆盖

`sample/` 共 8 次真实运行，全部原始 JSON 由入口重跑逐字节一致；`sample/raw/`
共 **23 个原始文件**（含 `execution-record.json`、`voucher.json`、`summary.txt`）
全部由 manifest 显式声明并进入证据索引：

| 运行 | 展示状态 |
|---|---|
| 折旧 / 摊销 / 工资 / 周期计提 / 损益结转（2026-12） | 已生成候选 |
| 损益结转（未确认调整） | 阻断 |
| 损益结转（零余额） | 已计算 |
| 工资（量化到零） | 待复核 |

样例**没有“已确认入账”运行**（离线工具永不产生），也没有真实的“无需处理”运行。
“无需处理”由 `tools/delivery_regression.py` 中**明确标注为虚构合成**的规则覆盖用例
验证（`currentStatus=expired` 且无候选），不伪装成真实入口执行。

## 7. 版本

- 交付层版本：`1.3.0`
- 随 Skill：`2.1.0`（随 `references/` 递归打包；已发布的 `2.0.0` 制品不重打，
  故 `2.0.0` 安装包不含本目录）
- 交付包：`efs/delivery-pack/v1`
- 交付清单：`efs/delivery-manifest/v1`
- 核对结果：`efs/delivery-check/v1`（toolVersion 1.3.0）
- 宿主过账证据模板：`efs/host-posting-evidence/v1`
- 依赖：Python 3.9+ 标准库；不联网、不调用模型、不访问数据库。
