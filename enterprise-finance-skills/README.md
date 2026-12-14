# enterprise-finance-skills — EFS-01 公共数据契约与工程基线

本目录是 Skills 仓库中的企业财务技能体系子工程。当前处于 **EFS-01：公共数据
契约与工程基线**，交付公共数据契约、严格运行时、月末组合结果离线校验器与测试。
它不是已发布的业务 Skill，不提供可触发的记账、关账或申报入口。

冻结架构基线 v1.1 的四份文档保存在 `docs/`，本实现不改动其中任何一份。
EFS-02 至 EFS-10、企业税务（enterprise-tax）与库存台账均不在本轮范围内。

## 1. 范围与边界

- 单次执行只处理一个企业、一套账、一种本位币、一个自然月和一个可独立重算的
  业务单元。调用者显式传入全部材料，程序不扫描目录、不记住上次选择、不从路径
  或显示名推导身份。
- 只读本地 UTF-8 JSON 虚构样例；不连接数据库、Web、MCP、外部财务系统或税票
  接口，不读取真实企业资料，不提供真实记账、报税、开票、自动关账或支付能力。
- 月末复核的历史、撤回、替代、正式过账投影与财务状态全部由调用者显式提供。
  程序只校验这些材料的内部一致性；散列、ID 和布尔声明都不能证明操作者身份、
  实际过账或全局唯一性。
- 公共层（`efs_core/`）不依赖任何业务 Skill，也不引入通用规则引擎、统一任务
  调度框架、事件总线或公共服务平台。专业计算、尾差归属和调整业务留给后续模块。

## 2. 目录

```text
enterprise-finance-skills/
├── README.md
├── .gitignore
├── docs/                       冻结的 EFS-01 架构 v1.1 文档（不修改）
├── contracts/v1/               七份 JSON Schema（Draft 2020-12）
├── examples/v1/                七份正例 + 绑定、来源、复核、复核依据、历史
├── efs_core/                   严格 JSON、上下文、金额、标识、候选与执行记录
├── month_end_result.py         月末组合结果离线校验入口
├── tests/                      标准库 unittest 测试
├── schema_tests/               独立 Schema 验证与模型一致性测试
└── requirements-dev.txt        仅 Schema 开发测试使用的固定开发依赖
```

## 3. 运行环境

- 实测：CPython **3.9.6**（macOS arm64），下文三条命令全部通过。
- 最低支持：Python **3.9**（使用标准库 `dataclasses`、`zoneinfo` 之外的能力均
  为 3.9 可用特性；不依赖第三方运行时）。
- 运行时只使用标准库。系统时间、路径、区域设置和用户站点包均不参与身份推导。

## 4. 命令

以下命令均在子工程根目录执行。

```sh
# 1. 运行时完整测试（标准库；隔离模式，不加载用户站点包）
python3 -I -B -S -m unittest discover -s tests -t . -v

# 2. 校验一个显式虚构材料目录（只读，不写入）
python3 -I -B -S month_end_result.py --verify examples/v1

# 3. Schema 开发测试（需要先安装第 5 节的开发依赖）
python3 -I -B -m unittest discover -s schema_tests -t . -v
```

第二条命令从脚本自身位置加载随附 `efs_core/`，因此可以把
`efs_core/`、`month_end_result.py` 和 `examples/v1/` 复制到任意目录，并从无关
工作目录用绝对路径运行；它只读取该目录中约定的文件，不写入安装目录。

成功时输出简短验证结果并返回 `0`；失败时返回非零，输出稳定错误码与字段路径，
不回显被拒绝的输入值。验证成功只表示材料内部一致，**不表示业务状态已确认**，
也不表示已经记账。
失败时另在标准输出标注 `decision=rejected`，表示记录中的判定不被本验证接受；
这不是一次新的月末执行结果。

## 5. 离线开发依赖

仅 `schema_tests/` 需要第三方 Schema 引擎；运行包与第一条命令不需要。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --no-index --find-links <离线轮子目录> \
    -r requirements-dev.txt
.venv/bin/python -I -B -m unittest discover -s schema_tests -t . -v
```

`requirements-dev.txt` 固定了 `jsonschema`、`referencing`、`rpds-py`、`attrs`、
`jsonschema-specifications` 与 `typing_extensions` 的实测版本。缺失依赖时
`schema_tests/` 会明确导入失败，不允许以“跳过验证器”代替验证。

## 6. 契约与样例

`contracts/v1/` 与 `examples/v1/` 一一对应：

| 对象 | Schema | 正例 |
|---|---|---|
| Company | `company.schema.json` | `company.json` |
| AccountingPolicy | `accounting-policy.schema.json` | `accounting-policy.json` |
| ChartOfAccounts | `chart-of-accounts.schema.json` | `chart-of-accounts.json` |
| AccountingPeriod | `accounting-period.schema.json` | `accounting-period.json` |
| Voucher | `voucher.schema.json` | `voucher.json` |
| ExecutionRecord | `execution-record.schema.json` | `execution-record.json` |
| MonthEndResult | `month-end-result.schema.json` | `month-end-result.json` |

同一目录另含 `workspace-binding.json`、`source.json`、`review.json`、
`review-evidence.json` 与 `history.json`。来源、复核与历史是月末侧输入，不新增
公共 Schema，由 `month_end_result.py` 严格校验。

规范 JSON 与摘要：`json.dumps(sort_keys=True, ensure_ascii=False,
separators=(',', ':'), allow_nan=False)` 的 UTF-8 字节（无末尾换行）取 SHA-256。
`businessId = H(["efs-key-v1", companyId, ledgerId, periodId, module,
sourceSystem, sourceId])`；`voucherId = executionId + "/" + slot`；
`inputSha256` 覆盖除 `company`、`review` 外的全部证据；`outputSha256` 覆盖
`[details, candidateVouchers, issues]`，不含执行记录自身。

三层校验职责必须分开：

1. **原始 JSON 加载器**：UTF-8、语法、重复键、非有限数、非整数数值字面量
   （`2.0`、`2e0`）。这些在解析为普通对象之前完成。
2. **JSON Schema**：仅校验已解析实例的单件结构、类型、常量、枚举与字符串格式。
   它无法恢复原始词法，也不承担跨对象语义。
3. **Python 运行时**：真实日历、键唯一与数组排序、有效期、精度、借贷平衡、
   跨对象引用、摘要、历史链与状态。不得用 Schema 单独证明这些。

## 7. 金额、舍入与尾差

- 金额只从十进制字符串构造 `Decimal`；不存在经 `float` 的金额路径，也不使用
  进程默认精度做关键运算。超出支持范围（文本长度或有效位数上限）时明确报
  能力限制，不静默丢位。
- 词法严格：非负金额 `^(0|[1-9][0-9]*)(\.[0-9]+)?$`；拒绝指数、千分位、空格、
  加号、前导零、负零与非有限值。最终金额小数位严格等于政策 `scale`。
- `scale`、`rounding` 来自政策；首版支持 `HALF_UP` 与 `HALF_EVEN`，分别显式
  映射到 `Decimal` 同名模式。其他精度不被改写为两位。
- `roundingDelta = amount − rawAmount`，保留精确差值，零为 `"0"`。合计差额只
  报告，不默认塞给末行，也不生成补平科目；缺少外部归属规则时阻断。
- 借贷平衡要求精确相等，不设容差；量化为零的明细可保留，但不得生成零额分录。

## 8. 月末判定边界（EFS-01 只校验，不记账）

`review`、`review-evidence`（依据引用表）与 `history` 显式传入。程序检查：
工作区绑定、业务身份、证据角色与摘要、依据有效期、历史链、当前版本、撤回、
替代授权、正式过账投影净额与财务状态。

判定顺序要点：入口身份与必需证据无法建立时在生成记录前拒绝；已可建立记录但
历史缺件、依据坏损或自相矛盾时输出 `rejected` / `blocked`。有效判定包括
`new`、`duplicate`、`conflict`、`replace` 与 `rejected`；只有 `new` / `replace`
且执行成功或警告的记录成为版本节点。`duplicate` 不产生新明细或候选；警告的
重复只保留一条指向 `/executionRecord/previousExecutionId` 的复核警告。
`blocked` 必须没有候选凭证。`conflict` 与 `rejected` 不生成候选，也不得全额重发。

`financialStatus` 独立于执行状态：`unknown` 一律拒绝；`unposted` 要求
`inTransit: false`；`posted` 必须提供正式过账投影并与原候选按
`(slot, accountCode, side)` 精确加总一致；`notRequired` 必须有非空理由且不能
沿用已有候选的版本判重。

历史中的成功替代节点必须保留其自身的撤回与替代授权依据。程序按该节点原始的
复核材料逐项核验旧执行、撤回时点、授权时点、替代的新输入指纹与引用，不使用
当前复核的证据补全历史，也不以当前资料复算历史财务事实。

**明确不实现**：正式记账、过账、差额计算与调整凭证、反结账、跨月快照与结转、
持久化状态机、锁服务、审批或账簿查询。差额复核只按契约规定处理边界，书面推演
由后续模块或人工完成。样例中的 `fixture-check-01` 只模拟外部核查，不是真实证据。

## 9. 数据隔离与脱敏

- 企业映射、路径和显示名不充当身份；`(companyId, ledgerId, currency)` 由外部
  工作区显式提供并逐项核对。账套错配、缺绑定和跨企业材料在入口或证据层拒绝。
- 迁移路径或更名沿用原绑定与历史；空目录不能绕过防重。程序不根据目录是否为空
  推断“首次处理”。
- 错误码与字段路径是稳定接口；错误文本不回显原始值。测试只使用临时目录与虚构
  样例，样例中不含真实企业、账号、税号或个人信息。
- 所有上下文对象不可变；只读核验不会修改传入的历史、复核或结果材料。

## 10. 测试组织与已知限制

- `tests/`：标准库 `unittest`，覆盖原始 JSON、金额与舍入、日历与账套隔离、
  凭证平衡与往返、标识稳定性、历史/撤回/替代/过账判定、结果状态、离线复制运行。
- `schema_tests/`：用开发依赖验证七份 Schema 自身与七份正例，验证本地引用闭包，
  并用同一批反例对照“Schema 拒绝”与“运行模型拒绝”。
- Schema 不可能检查的项由运行时承担：科目排序与编码唯一、借贷平衡、政策 scale、
  跨对象账套/期间/币种、原始键重复与数值词法。相关测试明确记录这一分工。
- EFS-01 不验证跨月快照内容、相邻关系、并发或版本回滚；这些从 EFS-02 起另行
  验收。也不存在“已发布 Skill 包”的入口、资源闭包或升级回滚验证。
- `month_end_result.py --verify` 的结论只覆盖材料一致性；它不改变期间状态、不
  生成执行记录、不输出候选凭证，也不确认财务处理状态。

## 11. 版本

- 契约版本：`v1`（`schemaVersion` 固定字符串，读取端不认识即拒绝，无隐式升级）。
- 公共层版本：`1.0.0`（`efs_core.__version__`）。
- 样例计算实现版本：`moduleVersion` 为 `1.0.0`，仅用于虚构校验样例。

## 12. EFS-02 固定资产折旧（首个可独立安装包）

第 1–11 节描述已验收的 EFS-01 公共基线与样例，保持原样；本节只记录 EFS-02
新增的能力。EFS-02 不修改 `docs/`、`contracts/v1/` 或 `efs_core/`。

- **专业模块**：`skills/enterprise-month-end/scripts/depreciation.py` 实现单资产、
  单自然月、年限平均法的折旧计算、起止月规则、尾期补齐、提足停止、处置与期中接入。
- **共享机制**：`month_end_snapshot.py`（版本化快照、前序摘要链、显式确认、原子发布、
  并发锁与版本替代）、`month_end_assembly.py`（材料加载与组合）、
  `month_end_result.py` 新增可选计算钩子。EFS-01 不传钩子时行为不变。
- **Skill 包**：`skills/enterprise-month-end/` 含 `SKILL.md`、入口
  `scripts/enterprise_month_end.py` 与 `references/` 模块说明、输入模板。
- **命令**（均在子工程根执行；材料全部为虚构）：

```sh
# 运行、复算与凭显式确认发布
python3 -I -B -S skills/enterprise-month-end/scripts/enterprise_month_end.py run \
    --materials <材料目录> --store <受控状态目录> --out <输出目录> \
    [--opening <期初快照> --opening-confirmation <期初确认>]
python3 -I -B -S skills/enterprise-month-end/scripts/enterprise_month_end.py verify \
    --materials <材料目录> --store <受控状态目录>
python3 -I -B -S skills/enterprise-month-end/scripts/enterprise_month_end.py publish \
    --materials <材料目录> --store <受控状态目录> --confirmation <期末确认> \
    [--confirmation-evidence <外部过账/调整证据>] [--result <待发布结果>] \
    [--correction-authorization <更正授权> \
     --correct-current-version <预期版本> --correct-current-sha256 <预期摘要>]

# 构建、校验与自检独立安装包（输出在 .gitignore 排除的 dist/）
python3 -I -B -S tools/build_package.py build
python3 -I -B -S tools/build_package.py verify --package dist/<skillVersion>/enterprise-month-end
python3 -I -B -S tools/build_package.py selfcheck
```

- **打包**：`tools/build_package.py` 把入口、`efs_core` 副本、模块与共享代码复制进
  `scripts/`，把契约闭包与模块说明复制进 `references/`，并生成含 Skill／模块／公共层／
  契约版本与逐文件 SHA-256 的 `manifest.json` 和 `SHA256SUMS`。包按版本目录保存，
  同名同版本幂等，不允许覆盖不同内容的旧包，旧包可独立运行。
- **测试**：`tests/test_asset_computation.py`、`test_asset_cross_month.py`、
  `test_asset_confirmation.py`、`test_asset_published.py`、`test_asset_package.py`。
  完整测试仍为：

```sh
python3 -I -B -S -m unittest discover -s tests -t . -v
```

- **样例**：`examples/assets/v1/` 为虚构折旧材料与期初快照存储；`verify` 只读，
  `run` 只写 `--out`，`publish` 只写受控 `--store`。成功只表示材料内部一致，
  不等于业务状态已确认或已记账。
- **确认与退出码**：`posted` 确认必须携带完整正式过账投影并逐项匹配原候选；
  `notRequired` 只用于无候选的结果。更正/替代须显式授权并声明预期当前版本与摘要，
  已入账金额变化须另附调整确认。入口/材料错误返回 `2`；业务阻断返回 `0` 但结果
  `status=blocked`，调用方必须读取 `status`/`decision`。

## 13. EFS-02～06 联合安装包（仅薄接线，独立入口）

本轮把已分别验收的 EFS-02/03/04/05/06 装入同一个 `enterprise-month-end/`
本地安装包。`2.1.0` 为已发布基线；第一批整改源码线由 `tools/build_package.py`
默认构建 Skill 版本 `2.2.0-rc1`（正式 `2.1.0` 包保持发布不变），`scripts/`
内保留五个专业入口，**不新增统一派发、统一工作流、自动过账/关账或检查**：

| 模块 | 入口 | 模块版本 |
|---|---|---|
| `fixed-asset-depreciation` | `scripts/enterprise_month_end.py` | `1.0.0`（`2.1.0` 基线；含批量模块时为 `1.1.0`，见第 14 节） |
| `generic-amortization` | `scripts/amortization_cli.py` | `1.0.0` |
| `payroll-accrual` | `scripts/payroll_accrual.py` | `1.0.0` |
| `periodic-expense-accrual` | `scripts/periodic_accrual.py` | `1.0.0` |
| `profit-close` | `scripts/profit_close.py` | `1.1.0` |

- `manifest.json` 保留旧单模块字段（折旧）供既有消费者使用，并新增 `modules`
  数组逐项记录五个模块的 `module`/`moduleVersion`/`entryPoint`；
  `contractClosure` 仍为 7 份 v1 契约，`scripts/` 与 `references/` 构成闭包。
- 包按版本目录保存：`dist/<skillVersion>/enterprise-month-end`。既有的 `1.0.0`
  折旧包不会被不同内容覆盖且仍可单独运行；已发布的联合包为独立版本 `2.1.0`
  （`2.0.0` 制品不重打，变更详见 `CHANGELOG.md`），第一批整改源码线见第 14 节。
- `references/delivery/`（EFS-A03）为随包发布的**只读**结果交付/展示参考：标准输出、
  七态、模板、转换/核对/回归工具与适配边界；不改五个入口、`efs_core` 或公共契约。
- `tests/test_joint_month_end.py`：同一虚构企业/账套/CNY/2026-12 逐模块独立
  运行，四个专业候选逐项对账到**静态模拟外部调整表**；EFS-06 只消费**静态
  已确认调整后余额表**，未确认调整（摘要不符或未确认）被阻断且无结转候选。
- `tests/test_joint_package.py`：从无关 cwd 用安装包的五个入口跑同一用例，
  校验逐模块版本、资源闭包、同版本不覆盖与旧版本保留。

## 14. 第一批整改（T3）：真实业务交付、宿主主路径与开发测试包

第 1–13 节保持不变；本节记录 T3 对交付物、宿主文档与构建方式的变化。

- **凭证摘要清理**：`depreciation.py`、`amortization.py`、`periodic_accrual_engine.py`、
  `profit_close.py` 的 4 处凭证摘要去掉开发期“虚构”前缀，改为专业中文业务语言
  （如 `固定资产折旧计提 <资产编号>`）。受 `outputSha256` 影响的固定样例
  （`examples/assets/v1/`、`references/*example*/`、`references/delivery/sample/`）已用
  真实入口重跑刷新；样例企业名与脱敏数据保留，未进入任何真实资料。
- **宿主主路径**：固定资产首次导入用**一次**
  `depreciate --input <batch.json> --save-basis --state ... --out ...`
  完成“记住账套依据 + 算当月折旧 + 输出建议凭证 + 外部复核”；次月及以后只用
  `depreciate --state ... --period ...`，不重传清单；已存账套的新增/变更仍用
  `basis --action add|update`。`basis --action init` 仅用于只建档或排错（分步会丢当次
  外部复核），不是首次主路径。宿主按原始工作簿提取**一份**批量 JSON；不先
  `basis init`、不拆成多次调用、不读源码、不手算或核对内部字段/哈希、不伪造治理材料。
  批量输入契约：`schemaVersion=efs/asset-basis/v1`，必填 `periodId`；宿主字段为
  `monthsDepreciated` + `monthsBasis`/`monthsPeriod`（`baselineMonthsDepreciated`
  仅为 `basis.json` 持久字段），`residualRate` 为百分数（5% 写 `5`）。字段、七项业务
  口径与原表“已计提期限”换算见
  `skills/enterprise-month-end/references/batch-basis-and-depreciation.md`；旧的
  单资产 `run / verify / publish` 下沉为底层兼容说明（签名与退出码不变）。
- **真实资料边界**：授权环境内可处理真实企业资料；真实资料**禁止进入 Git、公开包与
  公共夹具**，本仓库仍只含虚构样例。所有输出为未入账建议凭证（`status="candidate"`），
  正式过账由外部财务系统完成。
- **轻量业务记忆**：账套记忆是**独立持久状态**
  （`<state>/<companyId>/<ledgerId>/fixed-asset-depreciation/basis.json` 与
  `runs/<periodId>.json`），安装包升级时保留；计算始终从已确认基线正向推算，重算同月
  幂等、**绝不重复累加**，`runs/` 绝不作为下月累加底数；每项资产标注
  `openingBasis=book_confirmed|projected`，导入新的外部账面累计即更新基线。
- **版本**：目标测试包为 `2.2.0-rc1`（`build`/`selfcheck` 的默认版本；也可显式
  `--version`）；`efs_core`
  保持 `1.0.0`、契约 `v1` 冻结。`fixed-asset-depreciation` 在存在批量模块
  `scripts/depreciation_batch.py` 时按它暴露的 `MODULE_VERSION`（`1.1.0`）打包；不含该
  模块的源码分支保持 `1.0.0`，旧回放与旧样例继续有效。
- **开发测试包**：`tools/build_package.py` 新增 `--dev` 选项，输出去向隔离的开发目录
  （默认 `build/dev/`，已被 `.gitignore` 排除），支持同版本安全覆写重建；正式
  `dist/<version>/` 的不可变规则不变，开发构建拒绝写入正式 `dist/` 根。源码目录
  `skills/enterprise-month-end/` 与独立安装包自包含目录是两个概念，装入宿主时使用
  安装包而非源码树。

```sh
# 开发测试包（可重复运行；与正式 dist 隔离）
python3 -I -B -S tools/build_package.py build --dev
python3 -I -B -S tools/build_package.py selfcheck --dev

# 目标测试包构建与校验（不覆盖 dist/2.1.0）
python3 -I -B -S tools/build_package.py build --version 2.2.0-rc1
python3 -I -B -S tools/build_package.py verify \
    --package dist/2.2.0-rc1/enterprise-month-end
```

- **自验口径**：全量运行时测试、离线 Schema 测试、`references/delivery/tools/` 的
  `delivery_convert.py` / `delivery_check.py` / `delivery_regression.py` 与
  `build_package.py selfcheck` 均应通过。已发布的 `dist/2.1.0/enterprise-month-end`
  保持原样，不重打、不覆盖。
