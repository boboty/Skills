# EFS-01 架构基线 v1.1 差异报告

2026-12-13 · v1.0 → v1.1 · 实施前基线勘误

正式目录为 `/Users/yanbo/GitHub/Skills/enterprise-finance-skills`，由 Skills 统一管理版本。勘误前的 Skills HEAD 为 `0815d1e57576086e7529e2e493b3455c80943ca2`，仅用于定位工作起点。以下四份文档按内容摘要冻结；差异报告随同提交，Git 提交号标识完整基线。架构基线版本与首次公开数据契约 v1 独立管理。

| 文件 | 相对架构基线 v1.0 的修订 |
|---|---|
| [架构方案](EFS-01-architecture.md) | 六项 Skill 保留长期产品规划；恢复 enterprise-month-end 的 EFS-01～10 路线，保留 EFS-02 提前验证独立安装、打包与跨月快照。明确账套身份，并限本次启动 EFS-01 |
| [数据契约](EFS-01-contracts.md) | 在共同上下文、业务键、候选与执行中加入 ledgerId，定义外部工作区绑定及错配处理。固化月末复核输入、历史与依据引用、当前版本、撤回、替代及五种决定。明确三类校验职责、专业科目属性位置、辅助核算与红字的阻断边界，重算冻结样例 |
| [DeepSeek 实施任务书](EFS-01-deepseek.md) | 增补显式绑定和月末材料文件、验证入口、自测、aboard 记录及冻结边界。Worker 不修改冻结文档、不自行提交；独立 PASS 后由主控封装 |
| [独立验收清单](EFS-01-acceptance.md) | B15 明确账套错配输入，B10、B16、B17 细化历史、已过账、撤回与替代的验证；B20、B21 验证原始加载与首版凭证边界。区分独立技术 PASS 和 Git 接受提交 |

## 核验边界

保留架构的 Skill 划分、独立交付、公共层与月末层分离、跨月确认条件及文件契约。当前准入复验覆盖文档链接、版本、样例 JSON、账套绑定、复核判定、证据和标识重算。B01～B21 在稳定工程交付后独立复验；本报告不预记工程结果。

独立确认本基线后提交五份文档，通过 Paseo + aboard 启动 DSH + DeepSeek 实施，并另行安排独立验收。其他阶段及 Skill 不随本次启动。

## 冻结文件 SHA-256

在子工程 docs/ 下执行 `shasum -a 256 EFS-01-{acceptance,architecture,contracts,deepseek}.md` 可逐项对照。

```text
4d3f297246caad9e07e8e4168223080ed6aa151ffe850ad03d47865d9f1b449c  EFS-01-acceptance.md
24127004fd9a71229c9e7d966dd8eca3b001b11f01849140b46a3755693e9766  EFS-01-architecture.md
5424858c347ef709f8866cc74882142d2d341f3c384093ba519206d8ffd32236  EFS-01-contracts.md
d264b5b203d4c1521953247896c49508b2defce923ffc30c6cdc70b49083fdfc  EFS-01-deepseek.md
```
