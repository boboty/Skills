# 缺项示例：不猜、不补零、不执行相关动作

## 资料

`source-note.md`：固定资产残值率/残值金额空白，注明"待确认"。

## 分类结果

| 事实 | 分类 | 处理 |
|---|---|---|
| 残值率 / 残值金额 | `missing` | 必填缺失 → 阻断固定资产折旧；不取 0、不取默认 5% |
| 原值、启用日、年限、用途 | `user_fact` | 已提供，直接采用 |
| 方法、起算、科目映射 | `confirmed_policy` | 已提供，直接采用 |
| 工资/摊销/损益结转资料 | 完整 | 不受影响，照常执行 |

## 两种"缺"的实际入口表现

`attempt-efs-02/` 把残值写成空字符串 `""`（空白格经映射后的形态）：

```text
$ python3 -I -B -S skills/enterprise-month-end/scripts/enterprise_month_end.py run \
    --materials .../missing/attempt-efs-02 ... 
EFS_VERIFY_FAILED code=EFS_AMOUNT_FORMAT path=/assetLedger/residualValue \
  message=amount has an unsupported lexical form
decision=rejected
```

`attempt-efs-02-omitted/` 直接不写该字段：

```text
EFS_VERIFY_FAILED code=EFS_STRUCT_MISSING_FIELD path=/assetLedger/residualValue \
  message=required field is missing
decision=rejected
```

两次都是**入口拒绝（退出码 2）**，没有生成候选。这正是"缺项不执行"：
宿主应在调用前就停下并追问，而不是"先算一个试试"；即使误调用，引擎也会拒绝。

## 集中追问（示例）

```text
- 期望字段：残值（residualValue）或残值率（用于推导）
- 现状：缺失（卡片空白，补充说明"待确认"）
- 来源建议：固定资产卡片/财务负责人确认的残值政策
- 影响：阻断"固定资产折旧"一个动作；不影响工资、摊销、周期计提、损益结转
- 是否必填：必填
```

## 独立动作不受影响

同一天的工资、摊销、损益结转资料完整，仍按各自入口执行并交付（见
`../non-standard/` 与 `../local-block/`）。不因一个动作缺项而停掉全部。
