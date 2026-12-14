# 变更记录（enterprise-finance-skills）

## 2.1.0 — 2026-12-14

EFS-A04 最终产品/安装包集成。向后兼容新增，不修改业务计算、`efs_core`、冻结公共
契约与快照/防重/证据机制；不重打已发布的 `2.0.0` 制品。

### 新增 / 接入

- `enterprise-month-end` 安装包接入 EFS-A03 只读结果交付/展示层
  `references/delivery/`：标准输出、七种展示状态、明细/候选/异常/证据模板、
  确定性转换器、独立核对器、反例回归与目标系统适配边界。
- `SKILL.md` 精简入口新增“结果交付（只读，EFS-A03）”一节，并在“按需加载”表中
  接入标准输出、展示状态/模板、转换核对与适配边界四个入口。
- 包内 `references/README.md` 补齐共用索引：`actions/`（EFS-A01）、`intake/`
  （EFS-A02）、`delivery/`（EFS-A03）。

### 版本

- Skill 版本 `2.0.0` → `2.1.0`：`tools/build_package.py` 默认版本、`SKILL.md`
  版本段、`references/` 内的版本引用同步更新。
- 结果交付层 `1.3.0`；模块版本、`efs_core 1.0.0` 与契约 `v1` 不变。
- `manifest.json` 的 `skillVersion` 随构建写入 `2.1.0`；旧单模块字段与 `modules`
  数组保持，契约闭包仍为 7 份。

### 修正

- `references/delivery/evidence-index-template.md` §2 示例表头为 5 列而示例行
  仅 4 个单元格：补上缺失的 `role` 单元格并对齐分隔行（A03 Verifier 非阻断
  观察 4，局部修复，未改动模板语义）。
- 安装包文档中仅存在于源码工作树的路径，改为包内相对路径或明确标注“不随包安装”：
  `references/actions/*` 的 `dist/2.0.0/...`、`tools/build_package.py`、
  `examples/assets/v1`、`../../../../docs/...`、`contracts/v1`；
  `references/delivery/` 的 `skills/enterprise-month-end/...`；
  `references/payroll-accrual.md`、`references/amortization/README.md`、
  `references/periodic_accrual.md`，以及 `references/*-example/README.md` 与
  `references/intake/examples/missing/README.md` 的 `skills/enterprise-month-end/...`。

### 未改

- 五个入口 `scripts/*.py`、`month_end_assembly.py` / `month_end_result.py` /
  `month_end_snapshot.py`、`efs_core/`、`contracts/v1/` 与计算/历史/防重/证据机制。
- `docs/` 下 EFS-01 冻结文档与 EFS-A01 历史记录（其中的 `2.0.0` 标注为当时状态）。
- 测试与 fixture 数据。

### 工程层验证

- 全量既有回归、离线 Schema、EFS-01 只读 CLI、安装包 build/verify/selfcheck、
  包内资源闭包、从无关 cwd 使用独立安装目录运行五个入口；原始日志与指纹见
  `enterprise-finance-skills/.cache/a04-evidence/`（gitignored）。

### 边界与未验

- 真实宿主行为（T01–T12）由独立 Verifier 准备虚构资料并独立预期，主控安排
  DSH + DeepSeek 实际受测会话验证；本变更说明不声明其通过。
