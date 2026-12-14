# EFS-A01 附加架构裁决

2026-12-14 · EFS-A01 · 适用于 `enterprise-finance-skills` 子工程

本文件记录 EFS-A01 期间确立、并被当前实现遵循的架构裁决（ADR）。裁决是**约束**，
不是建议：后续阶段若要偏离，必须显式提出并重新裁决，不得在实现中悄然绕过。

每条裁决给出：背景、裁决、后果（必须 / 禁止）、可核验证据（代码或文档位置）。
证据位置相对 `enterprise-finance-skills/`。

---

## ADR-A01-01 柔性宿主输入，刚性内部契约

**背景**：宿主是自然语言入口，输入天然松散、缺项、带模板；而财务计算不能容忍歧义
与隐式补齐。若把两者混为一层，就会出现"运行时猜字段""示例当契约"。

**裁决**：柔性只允许存在于宿主层与适配层；进入运行时后，一切对象按契约刚性校验。
两层之间的转换必须显式、可追溯，并由适配器而不是引擎完成。

**后果**

- 必须：每个进入计算的字段可指出来源与版本；缺项回到宿主提问。
- 必须：运行时拒绝未知字段、缺失字段、类型强转、重复键、非有限数、非整数数值。
- 禁止：在引擎内设置默认值、按字段名猜语义、按目录/文件名推断身份。
- 禁止：把 `references/input-templates/` 或示例 JSON 当作必填格式。

**证据**：`efs_core/jsonstrict.py`（原始 JSON 加载器）、`efs_core/fields.py`
（`check_fields` 关闭额外字段）、`contracts/v1/*.schema.json`
（`additionalProperties: false`）、`docs/EFS-01-contracts.md` 第 1 节。

---

## ADR-A01-02 确定性计算闭环

**背景**：财务金额必须可复算、可审计、跨进程稳定。浮点、进程默认精度、运行时间
或模型推理都会破坏可复算性。

**裁决**：计算只使用十进制字符串构造的 `Decimal` 与显式 `scale`/`rounding`；
同样的输入必须得到同样的输出、同样的 `inputSha256`/`outputSha256`。模型不参与
任何金额、科目、方向或期间的判定。

**后果**

- 必须：金额只从字符串构造 `Decimal`，不用 `float`，不继承全局精度。
- 必须：每一步量化显式指定 `scale` 与 `rounding`（`HALF_UP`/`HALF_EVEN`）。
- 必须：执行时间、执行 ID 由调用者显式给出或在入口生成，不参与业务身份。
- 禁止：指数、千分位、空格、加号、前导零、负零、`NaN`/`Infinity` 作为金额。
- 禁止：任何模型 API 调用、任何"智能兜底"数值。

**证据**：`efs_core/amounts.py`（`parse_amount_text` / `quantize_amount` /
`rounding_delta`）、`efs_core/ids.py`、`docs/EFS-01-contracts.md` 第 3 节与
"精度与尾差"。

---

## ADR-A01-03 标准输出：单一结果载体

**背景**：五个模块若各自定义输出格式，宿主无法统一消费，也无法统一判定状态。

**裁决**：任何产生候选的动作都输出 `efs/month-end-result/v1`，结果状态唯一来源是
`executionRecord.status`；错误通过 `issues`（`code`/`severity`/`path`/`message`）
与入口的 `EFS_VERIFY_FAILED code=... path=...` 表达。

**后果**

- 必须：候选凭证 `status` 恒为 `candidate`，绝不出现 `posted` 或正式凭证号。
- 必须：`blocked` 结果的 `candidateVouchers` 必须为空。
- 必须：错误码与字段路径稳定，不回显被拒绝的原始值。
- 禁止：新增平行结果格式；模块专业证据只能作为**附加**文件
  （`depreciation-result.json`、`amortization-result.json`、
  `periodic-accrual-result.json`、`balanceVerification`）。

**证据**：`contracts/v1/month-end-result.schema.json`、`month_end_result.py`
（`Detail` / `Issue` / 结果构造）、`efs_core/errors.py`。

---

## ADR-A01-04 事实溯源：三层事实互不替代

**背景**：最常见的错误是把"生成了候选"当成"已经入账"，或把导入成功当成账簿事实。

**裁决**：正式账务事实、业务计算依据、Skill 执行事实是三类独立事实，各有权威来源，
任一都不能替代另一类。

**后果**

- 必须：`posted` 只能由外部正式过账投影证明，并与原候选按
  `(slot, accountCode, side)` 逐项核对。
- 必须：`unknown` 一律拒绝承接；`unposted` 要求 `inTransit: false`。
- 禁止：用摘要、ID、布尔声明证明操作者身份或实际入账。
- 禁止：把 `fixture-check-01` 之类虚构依据当作真实证据。

**证据**：`docs/EFS-01-architecture.md` 第 2 节"事实 / 权威来源"、
`docs/EFS-01-contracts.md` 第 5 节、`month_end_result.py` 的 `_analyze`
与 posting 校验。

---

## ADR-A01-05 快照不是主数据

**背景**：跨月承接需要状态，但状态容易被误当作"下月账簿余额"。

**裁决**：`efs/month-end-snapshot/v1` 只表达**经确认的月末承接内容**，按
`(companyId, ledgerId, module, objectId, periodId)` 定位，随前序摘要链。它是承接
证据，不是总账，不是主数据，不进入公共 Schema。

**后果**

- 必须：首次建档/期中接入显式提供经确认期初；缺失即阻断，不解释为零。
- 必须：只接受紧邻上期、唯一有效、已确认、摘要链一致的前序；跳月/错链/多版本阻断。
- 必须：旧版本保留，更正版本以 `supersedes` 指向旧版。
- 禁止：用快照反推正式账簿事实；禁止用最近修改时间挑选前序。
- 禁止：把快照内容提升为第七份公共主数据契约。

**证据**：`month_end_snapshot.py`（`E_SNAPSHOT_*`）、
`references/month-end-snapshot.md`、`docs/EFS-01-architecture.md` 第 4 节。

---

## ADR-A01-06 授权查询优先，缺项集中提问

**背景**：月末材料往往一次缺失多项；逐个试错会产生大量无效运行，也容易诱发猜测。

**裁决**：身份、政策、期间、科目、前序、确认等事实，优先向权威来源或用户查询；
一次缺失多项时，集中给出问题清单（每项含期望字段、来源、影响），而不是逐项试错
或用默认值先跑一遍。

**后果**

- 必须：宿主在调用前汇总缺失项，说明"缺什么、从哪来、缺了会阻断哪一步"。
- 必须：确认、授权、撤回、替代等**外部授权**必须先取到证据再执行。
- 禁止：以"先算一个试试"代替提问；禁止用模板默认值补齐政策、科目、期间。

**证据**：`SKILL.md`"材料目录（全部显式，缺一即阻断）"、
`references/actions/README.md` 第 5 节、`efs_core/errors.py` 的
`E_STRUCT_MISSING_FIELD` / `E_FILE_MISSING`。

---

## ADR-A01-07 模板仅参考

**背景**：`input-templates/` 与 `example/` 降低了上手成本，但容易被误当成强 schema。

**裁决**：模板与示例只说明"字段长什么样"，不定义必填集合、不定义取值约束；唯一
契约是 `contracts/v1/` 与模块自有对象解析器。

**后果**

- 必须：文档明确标注示例为虚构且非契约。
- 禁止：以模板字段数量或顺序推断契约；禁止在模板中放真实企业资料。
- 禁止：把示例的 `executionId`、摘要、科目编码当作固定值复用。

**证据**：`references/README.md`；带说明的示例仅
`references/payroll-accrual-example/README.md` 与
`references/periodic_accrual-example/README.md` 两处——`references/amortization/example/`、
`examples/assets/v1/`、`examples/v1/` 没有 README，只有数据与输入模板；
`references/input-templates/`。

---

## ADR-A01-08 优先复用业务系统原生处理，允许确定性补充

**背景**：月末既有"系统能直接给出"的事实（如已确认余额表），也有"需要按政策算"
的金额（如折旧）。

**裁决**：能从权威系统取得的事实，优先复用其原生结果，Skill 只做校验与承接；
只有在政策显式、输入显式、可复算时，才做确定性补充计算。

**后果**

- 必须：损益结转只消费**外部已确认**的调整后余额表，不自行调整。
- 必须：工资只消费外部已确认的汇总行，不算费率、不算个税。
- 禁止：Skill 自行生成本应由业务系统产生的主数据或业务事实。
- 禁止：用"确定性"为名，替外部系统做税务、成本、库存计算。

**证据**：`profit_close.py`（`materialKind`/`origin`/`confirmation` 校验）、
`payroll_source.py`（`confirmationRef`）、`references/actions/external-boundaries.md`。

---

## ADR-A01-09 能力状态四分类，未实现没有可执行能力

**背景**：动作目录容易把"设计过"写成"已支持"，导致宿主调用不存在的入口。

**裁决**：每个动作标注四种状态之一：已实现、部分实现、仅定义未实现、应调外部系统。
状态以源码、入口、契约与输出结构为证据；"仅定义未实现"意味着**没有**任何可执行
路径。

**后果**

- 必须：目录与动作文件逐条声明能力状态，并给出判定依据。
- 必须：部分实现必须同时列出"已覆盖子集"和"明确阻断的不支持分支"。
- 禁止：把计划能力写成已实现；禁止为未实现动作提供"占位入口"。

**证据**：`references/actions/README.md` 第 1–2 节、本目录 14 个动作文件的
"标识与能力状态"节、`manifest.json` 的 `modules` 数组。

---

## ADR-A01-10 不新增公共 Schema，冻结层不变

**背景**：公共契约与 `efs_core` 已被多个模块依赖并独立验收，改动会波及全部模块。

**裁决**：`contracts/v1/` 七份 Schema、`efs_core/`、`month_end_result.py` 的公共
行为、冻结的 `docs/EFS-01-*.md` 均不修改。模块自有对象（台账、政策、来源、专业
结果）由模块维护，只通过 `source` 证据进入公共指纹。

**后果**

- 必须：新增字段先判断归属——公共对象字段需要新版本契约，不能就地加。
- 必须：模块自有对象在 `source` 投影中覆盖全部影响金额的字段。
- 禁止：在公共对象上加"辅助核算""红字""余额方向"等专业字段。
- 禁止：修改冻结文档或回写生成物。

**证据**：`contracts/v1/`、`efs_core/`、`docs/EFS-01-*.md` 未被本轮修改
（`git diff --stat 04e0f03` 可核验）。

---

## ADR-A01-11 跨模块不自动串联

**背景**：五个模块同包安装，容易产生"自动串起来跑完一个月末"的诱惑。

**裁决**：五个入口独立运行，互不导入对方专业计算，不自动把某模块候选写入另一模块
的输入或确认。包本身不提供统一派发、统一工作流或自动结转。

**后果**

- 必须：调用者显式选择模块与对象；跨模块数据只能通过外部确认材料交接。
- 必须：EFS-06 只读外部显式确认的调整后余额表，不读其他模块的候选。
- 禁止：新增"总入口"、自动编排、自动过账/关账/检查。
- 禁止：模块间共享可变状态或临时输出。

**证据**：`SKILL.md`"模块与独立入口"、`docs/EFS-01-architecture.md` 第 5 节、
各 `*_cli.py` / `*_accrual.py` 的导入列表（只导入 `efs_core`、
`month_end_*`）。

---

## ADR-A01-12 差额只报告；更正必须显式授权，且仅折旧/摊销入口具备

**背景**：尾差与已入账差额最容易触发"自动补平"，从而掩盖业务问题。同时，"能判
`replace`"、"能给已发布快照做授权更正"、"能处理已入账差额"是三件不同的事，能力
范围不同，混写会误报支持。

**裁决**：

1. 公共层只报告 `roundingDelta` 与差额，不默认归属、不生成补平科目；
2. **已发布快照**的更正/替代必须显式授权并声明预期当前版本与摘要，金额变化还须
   另附调整确认——该能力**仅由折旧与摊销入口的 `publish` 提供**；
3. 周期计提入口的 `publish` 不接受 `--correction-*`，也不向 `store.publish` 传
   `correction`，因此**不能**更正已发布版本（不同内容 → `EFS_SNAPSHOT_CONFLICT`）；
4. 已入账（`posted`）后的内容变化一律 `conflict` + `blocked`；**没有差额引擎**，
   不计算应计差额、不生成调整凭证。

**后果**

- 必须：差额非零时进入复核；缺少外部归属规则且要求按总额分配时阻断。
- 必须：折旧/摊销入口的 `publish --correction-authorization` 同时提供授权、
  预期版本、预期摘要（缺一即 `EFS_INPUT_REQUIRED`）；旧版本与身份保留。
- 必须：文档在写"更正/替代"时标明入口范围，不得把周期计提算入。
- 必须：区分历史层撤回/候选替代（五个入口都有）与快照更正（仅两个入口）。
- 禁止：自动冲销、自动反结账、重发全额、覆盖原账。
- 禁止：把 `replace` 判定、快照更正、差额调整三者互相替代表述。

**证据**：`docs/EFS-01-contracts.md`"精度与尾差"与"差额复核"；
`month_end_snapshot.py`（`E_SNAPSHOT_CORRECTION`、`E_SNAPSHOT_CONFLICT`
"an explicit correction is required"）；`enterprise_month_end.py:303-330` 与
`amortization_cli.py:294-321` 构造并传入 `correction=`；
`periodic_accrual.py` 的 `_shell_publish` 调用 `store.publish(...)` 时不传
`correction`，其 `publish` 子命令也没有这三个参数。

---

## ADR-A01-13 无模型绑定，标准库离线

**背景**：技能需要能在任意宿主（Claude Code / Codex / DSH 等）中运行，且不得把
企业资料送出本机。

**裁决**：实现只依赖 Python 3.9+ 标准库；不调用模型 API、不含 Agent Runtime、
不联网、不下载、不依赖 `PYTHONPATH` 或软链接；包内自带固定版本 `efs_core` 副本。

**后果**

- 必须：入口从自身目录加载资源，包内相对路径；`-I -B -S` 可运行。
- 必须：模型选择、推理参数、宿主差异不进入任何计算或指纹。
- 禁止：引入第三方运行时依赖（`schema_tests/` 的开发依赖除外，且不在运行包内）。
- 禁止：网络请求、遥测、外部命令调用。

**证据**：`requirements-dev.txt`（仅开发）、`tools/build_package.py`
（复制 `efs_core` 到包内）、`tests/test_asset_package.py`（从无关 cwd 运行）。

---

## ADR-A01-14 数据隔离：绑定即身份

**背景**：企业、账套、期间、币种一旦错配，候选凭证会记到错误的账上。

**裁决**：`(companyId, ledgerId, currency)` 由外部 `workspace-binding.json` 显式
提供并逐项核对；身份不由显示名、路径、文件名或目录是否为空推导；输出、证据、快照
不得跨账套复用。

**后果**

- 必须：所有上下文、凭证、执行记录、复核、历史逐项匹配企业、账套、币种。
- 必须：迁移路径或更名沿用原绑定与历史；空目录不能绕过防重。
- 禁止：在错误文本、日志、包或测试中放真实数据、个人信息、绝对业务路径。
- 禁止：以"目录为空"推断首次处理。

**证据**：`efs_core/contexts.py`（`WorkspaceBinding`）、
`efs_core/identity.py`、`tests/test_isolation.py`、
`references/actions/README.md` 第 4.5 节。
