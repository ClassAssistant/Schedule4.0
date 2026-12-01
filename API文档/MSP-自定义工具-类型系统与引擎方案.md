# MSP 自定义工具：类型系统与统一执行引擎（方案）

> 状态：**设计稿（未实现）**
> 适用：电子课表 Schedule4.0 的 MSP 节点（`schedule4`）
> 相关文件：`msp_bridge.py`、`msp_catalog.py`、`schedule_settings.py`（MSP 设置页）

---

## 1. 背景与问题

MSP 设置页现在支持用户**新增 / 编辑 / 删除**「对外接口（工具）」和「对外信号」，但自定义工具只是**占位**：
能被对端看见、能被调用，但固定返回：

```json
{"status": "err", "message": "该工具是课表设置里新增的占位项，尚未实现"}
```

要让用户真正定义可用的工具，必须回答两个问题：

1. **用户只填名称，类型从哪来？** —— 需要一套显式的参数 / 返回类型定义；
2. **不同类型的工具如何统一执行？** —— 不可能让用户写 Python，需要一套受限、可校验、
   可解释执行的机制，让课表在运行时处理任意用户定义的工具。

本文给出方案：**把自定义工具定义成「声明式函数」= 签名（输入/输出 schema）+ 受限表达式实现**。

---

## 2. 设计目标

| 目标 | 说明 |
|---|---|
| 零代码 | 用户不写 Python / JS，只填表 + 写表达式 |
| 类型安全 | 输入强校验、输出按 schema 组装，调用方永远拿到稳定结构 |
| 可解释 | 保存前编译校验，错误带位置提示；运行时统一错误返回 |
| 安全 | 只读数据源、函数白名单、超时，禁止文件/网络/系统操作 |
| 可演进 | 内置工具与自定义工具对调用方等价，后续可平滑扩展表达式能力 |
| 触摸友好 | 编辑器控件 ≥44px，单屏完成，适配教室一体机 |

**非目标**：图灵完备；允许写脚本；自定义工具修改配置或发布信号（信号走事件系统）；跨节点编排。

---

## 3. 类型系统（v1）

### 3.1 支持的类型

| 类型 | JSON Schema 片段 | 运行时 | 说明 |
|---|---|---|---|
| `string` | `{"type": "string"}` | `str` | 默认类型，未标注时使用 |
| `int` | `{"type": "integer"}` | `int` | 可带 `min` / `max` |
| `number` | `{"type": "number"}` | `float` | 小数 |
| `bool` | `{"type": "boolean"}` | `bool` | |
| `enum` | `{"type": "string", "enum": [...]}` | `str` | 下拉选择，值 / 显示名可分开 |
| `date` | `{"type": "string", "format": "date"}` | `date` | `YYYY-MM-DD` |
| `time` | `{"type": "string", "format": "time"}` | `time` | `HH:MM[:SS]` |
| `datetime` | `{"type": "string", "format": "date-time"}` | `datetime` | ISO 8601 |
| `list` | `{"type": "array", "items": T}` | `list` | v1 只支持简单元素 |
| `object` | `{"type": "object", "properties": {...}}` | `dict` | **仅用于输出** |
| `any` | `{}` | `Any` | 兜底，不推荐，编辑器中放在末尾 |

### 3.2 类型规则

1. **未标注默认 `string`** —— 不强迫用户理解类型；
2. **输入：严格校验 + 宽松强制转换**
   - `"1" → 1`、`"true" → True`、`"08:00" → time(8,0)`
   - 转换失败返回 `status=err`，并**指出具体是哪个参数**
3. **输出：按 schema 强制组装**
   - 缺字段填默认值（`""` / `0` / `false` / `[]`）
   - 多余字段丢弃
   - 类型不匹配尝试转换，失败则整条返回 `err`（不返回半成品）
4. **枚举**：`values` 存 id，`labels` 可选存中文显示名
5. **必填 + 默认值**：`required=false` 且给了 `default` 时，缺省用默认值

---

## 4. 工具定义格式（catalog v2）

存储：`Config/msp/catalog.json`

```jsonc
{
  "schema": 2,
  "tools": [
    {
      "name": "get-next-class",
      "desc": "查询下一节课",
      "kind": "declarative",          // builtin = 代码实现；declarative = 用户定义
      "enabled": true,
      "inputs": [
        {
          "name": "day",
          "type": "enum",
          "values": ["Monday", "Tuesday", "Wednesday", "Thursday",
                     "Friday", "Saturday", "Sunday"],
          "labels": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
          "required": false,
          "default": "",
          "desc": "星期，留空表示今天"
        },
        {
          "name": "offset",
          "type": "int",
          "required": false,
          "default": 1,
          "min": 0,
          "max": 10,
          "desc": "往后第几节"
        }
      ],
      "output": [
        {"name": "subject",     "type": "string", "desc": "科目"},
        {"name": "startTime",   "type": "time",   "desc": "开始时间"},
        {"name": "leftMinutes", "type": "int",    "desc": "距开始还有几分钟"}
      ],
      "impl": {
        "steps": [
          {"let": "lessons", "expr": "schedule.lessons(args.day)"},
          {"let": "idx",
           "expr": "indexWhere(lessons, l => l.start > schedule.now.time) + args.offset - 1"},
          {"let": "hit", "expr": "lessons[idx]"}
        ],
        "return": {
          "subject":     "hit.subject",
          "startTime":   "hit.startTime",
          "leftMinutes": "minutesBetween(schedule.now.time, hit.start)"
        }
      },
      "errorMessage": "没有找到符合条件的课时"
    }
  ],
  "signals": [
    // 与现有结构一致，不在此文范围
  ]
}
```

### 与 v1 的兼容

| 旧字段 | v2 处理 |
|---|---|
| 无 `kind` | 内置项（`builtin: true`）→ `kind: "builtin"`；自定义项 → `declarative` 但无 `impl`，视为占位 |
| 无 `inputs` / `output` | 补空数组；输出默认为 `[]`（返回 `{"status":"ok"}`） |
| 用户改过说明 / 停用 | 保留 |

保存时统一升级为 v2；**解析失败拒绝保存**，不写入半成品。

---

## 5. 执行引擎

### 5.1 四层流水线

```
定义(JSON) → 编译(校验) → 执行(受限解释器) → 回填(按 output schema)
```

| 阶段 | 输入 | 输出 | 失败处理 |
|---|---|---|---|
| 编译 | 工具定义 | 校验后的 AST / Schema | 保存时拒绝；运行时返回 `err` 带原因 |
| 执行 | AST + args + 数据源 | 原始结果 dict | 超时 / 异常 → `err` |
| 回填 | 原始结果 + output schema | 标准化结果 | 类型错误 → `err` |

### 5.2 只读数据源

| 命名空间 | 内容 |
|---|---|
| `schedule` | `now`（date/time/datetime/weekday）、`today`、`lessons(day?)`、`current()`、`next(offset?)`、`timetable`、`curriculum(day?)` |
| `lesson` | 单节课对象：`period`、`key`、`subject`、`start`、`end`、`minutes` |
| `config` | 只读配置：`language`、`week_parity`、`theme` 等（**不含路径、账号等敏感项**） |
| `args` | 调用方传入、已类型化的参数 |
| `fx` | 白名单函数：`fmt`、`parseTime`、`minutesBetween`、`addDays`、`len`、`round`、`upper`、`lower`、`coalesce` |

集合函数（挂在全局）：`map`、`filter`、`indexWhere`、`sum`、`len`、`first`、`last`。

### 5.3 表达式语言（v1 最小集）

| 能力 | 示例 |
|---|---|
| 取值 | `args.day`、`hit.subject`、`lessons[0].subject` |
| 字面量 | `1`、`"语文"`、`true`、`null`、`[1,2]` |
| 算术 / 比较 / 逻辑 | `a + 1`、`a > b`、`a && b`、`!a`、`a ? b : c` |
| 集合 | `filter(lessons, l => l.subject == "语文")` |
| 函数 | `minutesBetween(now.time, hit.start)` |

**明确禁止**：赋值语句、`for` / `while`、`import`、`eval`、属性写入、
文件/网络/进程/时间副作用、访问 Python 对象私有属性。

### 5.4 运行时保障

| 保障 | 做法 |
|---|---|
| 编译期 | 语法、未知标识符、函数白名单、类型粗检，报错带行号 |
| 超时 | 单次执行 200ms（可配置），超时返回 `err` |
| 只读 | 传给引擎的是数据源副本，禁止改课表状态 |
| 输出 | 强制按 schema 组装 |
| 异常 | 统一包装：`{"status": "err", "message": "..."}` |
| 日志 | 记录工具名、耗时、参数摘要、错误（不记敏感值） |

### 5.5 与内置工具共存

- `kind` 区分实现来源，对调用方**无差别**（manifest 里都是 tool + JSON Schema）；
- **同名冲突时内置优先**，并在编辑器中提示用户改名；
- `enabled=false` 的工具不注册；
- 占位工具（无 `impl`）继续返回「尚未实现」，界面上标注。

---

## 6. 编辑器（一体机适配）

分 4 步，单屏完成，所有可点控件高度 ≥ 44px：

| 步骤 | 控件 |
|---|---|
| ① 基本信息 | 名称（44px 输入框）、说明、启用开关 |
| ② 输入参数 | 表格：名称 / 类型（下拉 48px）/ 必填（开关）/ 默认值 / 说明 / 删除；底部「＋ 添加参数」 |
| ③ 输出字段 | 同上，去掉「必填」 |
| ④ 实现与试运行 | 表达式编辑框（等宽、行号）、右侧「数据源速查」点击插入、「试运行」按钮 |

**试运行面板**：按 inputs 渲染参数输入 → 执行 → 显示输出 JSON 或错误（含行号）。

**保存规则**：保存前强制执行一次编译；编译失败不允许保存，错误直接标在对应行。

---

## 7. 示例

### 例 1：查下一节课

```
name   : get-next-class
inputs : offset:int(0..10, 默认 1)
output : subject:string, startTime:time, leftMinutes:int
```

```jsonc
"impl": {
  "steps": [
    {"let": "lessons", "expr": "schedule.lessons()"},
    {"let": "idx", "expr": "indexWhere(lessons, l => l.start > schedule.now.time) + args.offset - 1"},
    {"let": "hit", "expr": "lessons[idx]"}
  ],
  "return": {
    "subject": "hit.subject",
    "startTime": "hit.startTime",
    "leftMinutes": "minutesBetween(schedule.now.time, hit.start)"
  }
}
```

### 例 2：统计某天某科目的节数与总时长

```
name   : count-classes
inputs : day:enum(Monday..Sunday), subject:string（可选，留空表示全部）
output : count:int, minutes:int
```

```jsonc
"impl": {
  "steps": [
    {"let": "lessons", "expr": "schedule.lessons(args.day)"},
    {"let": "hits", "expr": "args.subject == \"\" ? lessons : filter(lessons, l => l.subject == args.subject)"}
  ],
  "return": {
    "count": "len(hits)",
    "minutes": "sum(hits, l => l.minutes)"
  }
}
```

---

## 8. 分期实施

| 阶段 | 内容 | 预估 |
|---|---|---|
| **P1** | catalog v2、类型校验、输出组装、编辑器前三步（实现先支持常量取值） | 1–2 天 |
| **P2** | 表达式引擎 v1（取值 / 运算 / 白名单函数 / 集合）+ 试运行 | 2–3 天 |
| **P3** | 数据源速查、错误定位、v1 数据迁移、文档与示例 | 1–2 天 |

建议先上 P1：让「自定义工具」从占位变成**可声明、可校验、可返回固定结构**，
再逐步加上表达式能力，降低一次性引入解释器的风险。

---

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 表达式能力有限，复杂逻辑做不了 | 明确边界，复杂需求引导做内置工具；不追求图灵完备 |
| 安全（用户表达式） | 白名单函数 + 只读上下文 + 超时，禁用 eval / import；无文件与网络能力 |
| 性能 | 编译结果缓存；单次执行 < 200ms |
| 数据兼容 | v1 catalog 自动升级；解析失败拒绝保存 |
| 调试困难 | 试运行面板 + 编译期错误定位 + 调用日志 |

---

## 10. 待定问题

1. 表达式是否需要支持 `if/else` 语句块（目前只有三元运算）；
2. 是否需要「输出嵌套对象」（v1 暂定输出为扁平字段表）；
3. 工具分组 / 权限（`grants` 里按工具名授权）是否在本方案内一并实现；
4. 是否需要"导入/导出工具定义"（JSON 文件），方便同学之间共享。
