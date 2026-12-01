# MSP 自定义工具与信号：类型系统与统一执行引擎（方案 v2）

> 状态：**设计稿（未实现）**
> 适用：电子课表 Schedule4.0 的 MSP 节点（`schedule4`）
> 相关文件：`msp_bridge.py`、`msp_catalog.py`、`schedule_settings.py`（MSP 设置页）
> 变更：v2 起把「广播」和「功能」放到同一套引擎下，并加入工具定义的导入导出

---

## 1. 背景

课表的对外能力只有两类，且都围绕**课程表**和**时间表**：

| 能力 | 本质 | 例子 |
|---|---|---|
| **广播（信号）** | 到某个时间点/状态切换时，主动推送一条带数据的消息 | 上课了、下课了、眼保健操时间到 |
| **功能（工具）** | 别的插件来**询问数据**，只读、不产生副作用 | 下一节是什么课、今天有几节课 |

现在的实现：内置 3 个工具 + 2 个上下课信号在代码里写死；用户在 MSP 设置页新增的
只是**占位项**（工具返回「尚未实现」，信号只在配了 `HH:MM` 时发一个 `{event, triggerTime}`）。

本方案要解决：**让用户能定义真正可用的工具和信号，且类型可控、执行统一**。

---

## 2. 设计目标

| 目标 | 说明 |
|---|---|
| 零代码 | 用户只填表 + 写表达式，不写 Python / JS |
| 类型安全 | 输入强校验、输出按 schema 组装，调用方永远拿到稳定结构 |
| 事件驱动 | 广播由「触发器」驱动（上/下课、固定时间点），携带按表达式算出的数据 |
| 查询优先 | 工具以只读查询为主，天然无副作用 |
| 可解释 | 保存前编译校验，错误带行号；运行时统一错误返回 |
| 安全 | 只读数据源、函数白名单、超时，禁止文件/网络/系统操作 |
| 可共享 | 工具与信号定义可导出为 JSON、导入到另一台机器 |
| 触摸友好 | 编辑器控件 ≥44px，单屏完成，适配教室一体机 |

**非目标**：图灵完备；允许写脚本；自定义工具修改配置或发布信号；跨节点编排。

---

## 3. 数据模型（引擎的地基）

所有查询与事件都建立在这三个对象上：

### 3.1 时间表（timetable）

```jsonc
{"lesson_1": ["08:00:00", "08:40:00"], "dividerline_1": "-", "lesson_2": ["08:50:00", "09:30:00"]}
```

### 3.2 课程表（curriculum）

```jsonc
{"Monday": {"lesson_1": "语文", "lesson_2": "数学"}}
```

### 3.3 课时对象（lesson）

引擎把上面两份数据合成统一对象，供表达式使用：

| 字段 | 类型 | 说明 |
|---|---|---|
| `key` | string | `lesson_1` |
| `period` | int | 第几节（从 1 开始） |
| `subject` | string | 科目名 |
| `start` / `end` | time | 起止时间 |
| `minutes` | int | 时长（分钟） |
| `day` | string | `Monday`…`Sunday` |
| `is_current` | bool | 是否正在上这节课 |
| `is_done` | bool | 今天是否已经上完 |

**分隔线**（`dividerline_N`）不参与课时列表，只影响界面显示。

---

## 4. 类型系统（v1）

| 类型 | JSON Schema | 运行时 | 说明 |
|---|---|---|---|
| `string` | `{"type":"string"}` | str | 默认类型 |
| `int` | `{"type":"integer"}` | int | 可带 min/max |
| `number` | `{"type":"number"}` | float | |
| `bool` | `{"type":"boolean"}` | bool | |
| `enum` | `{"type":"string","enum":[...]}` | str | 下拉，值/中文标签分开 |
| `date` | `{"type":"string","format":"date"}` | date | `YYYY-MM-DD` |
| `time` | `{"type":"string","format":"time"}` | time | `HH:MM[:SS]` |
| `datetime` | `{"type":"string","format":"date-time"}` | datetime | |
| `list` | `{"type":"array","items":T}` | list | 简单元素 |
| `object` | `{"type":"object","properties":{...}}` | dict | **仅输出** |
| `any` | `{}` | Any | 兜底，放末尾 |

规则：

1. 未标注默认 `string`；
2. 输入**严格校验 + 宽松强转**（`"1"→1`、`"08:00"→time`），失败返回 `err` 并指出参数；
3. 输出**按 schema 组装**：缺字段填默认，多余丢弃，类型不符尝试转换；
4. `enum` 的 `values` 存 id，`labels` 存中文显示名。

---

## 5. 定义格式（catalog v2）

存储：`Config/msp/catalog.json`

```jsonc
{
  "schema": 2,
  "tools":   [ /* 见 5.1 */ ],
  "signals": [ /* 见 5.2 */ ]
}
```

### 5.1 工具（被调用 → 返回数据）

```jsonc
{
  "name": "get-next-class",
  "desc": "查询下一节课",
  "kind": "declarative",          // builtin = 代码实现；declarative = 用户定义
  "enabled": true,
  "inputs": [
    {"name": "offset", "type": "int", "required": false, "default": 1,
     "min": 0, "max": 10, "desc": "往后第几节"}
  ],
  "output": [
    {"name": "subject",     "type": "string", "desc": "科目"},
    {"name": "startTime",   "type": "time",   "desc": "开始时间"},
    {"name": "leftMinutes", "type": "int",    "desc": "还有几分钟"}
  ],
  "impl": {
    "steps": [
      {"let": "lessons", "expr": "schedule.lessons()"},
      {"let": "hit",     "expr": "schedule.next(args.offset)"}
    ],
    "return": {
      "subject":     "hit.subject",
      "startTime":   "hit.startTime",
      "leftMinutes": "minutesBetween(schedule.now.time, hit.start)"
    }
  },
  "errorMessage": "没有找到符合条件的课时"
}
```

### 5.2 信号（时间驱动 → 主动广播）

```jsonc
{
  "name": "onEyerobics",
  "desc": "眼保健操提醒",
  "kind": "declarative",
  "enabled": true,
  "trigger": {"type": "at_time", "time": "10:15"},   // 见 5.3
  "payload": [
    {"name": "subject",     "type": "string", "desc": "当前科目"},
    {"name": "nextSubject", "type": "string", "desc": "下一节科目"},
    {"name": "leftMinutes", "type": "int",    "desc": "距下一节还有几分钟"}
  ],
  "impl": {
    "return": {
      "subject":     "schedule.current().subject ?? \"\"",
      "nextSubject": "schedule.next(1).subject ?? \"\"",
      "leftMinutes": "minutesBetween(schedule.now.time, schedule.next(1).start)"
    }
  }
}
```

发布路径：`schedule.event.<name>`（内置的仍是 `schedule.class.start` / `schedule.class.end`）。

### 5.3 触发器类型（v1）

| type | 参数 | 触发时机 |
|---|---|---|
| `at_time` | `time: "HH:MM"` | 每天到点触发一次 |
| `class_start` | — | 进入上课状态（沿用现有状态机） |
| `class_end` | — | 离开上课状态（课间或放学） |
| `lesson_start` | `period: int`（可选） | 指定/任意一节课开始 |
| `lesson_end` | `period: int`（可选） | 指定/任意一节课结束 |
| `day_start` | `time: "HH:MM"` | 每天首次 tick 且已过该时刻（补发一次） |

多个信号同一时刻触发时，按定义顺序依次发布。

---

## 6. 统一执行引擎

### 6.1 两条流水线，共用一套内核

```
工具：调用(args)   → 合并参数 → 执行 impl → 按 output 组装 → 返回
信号：触发器命中    → 构造事件上下文 → 执行 impl → 按 payload 组装 → publish
```

两者共用：**编译校验、表达式解释器、数据源、类型转换、超时与日志**。

### 6.2 只读数据源（围绕课程表）

| 命名空间 | 内容 |
|---|---|
| `schedule` | `now`（date/time/datetime/weekday）、`today`、`lessons(day?)`、`current()`、`next(n?)`、`previous()`、`dayOf(date?)`、`state`（`in_class` / `break` / `after_school`） |
| `lesson` | 3.3 的课时对象 |
| `config` | `language`、`week_parity`、`theme`（不含路径、账号） |
| `args` | 工具入参（已类型化） |
| `event` | 仅信号可用：`type`、`trigger_time`、`lesson`、`next`（事件上下文） |

**查询辅助函数**（都只读）：

| 函数 | 说明 |
|---|---|
| `lessons(day?)` | 当天（或指定星期）的课时列表，按时间排序 |
| `current()` / `next(n=1)` / `previous()` | 当前、后 n 节、上一节 |
| `between(t1, t2)` | 某时间区间内的课时 |
| `filter(list, l => ...)` / `map` / `sortBy` | 集合操作 |
| `count(list)` / `sum(list, l => l.minutes)` / `avg` | 聚合 |
| `fmt(value, format)` / `parseTime` / `minutesBetween` | 格式化与时间计算 |
| `coalesce(a, b, ...)` / `len` / `upper` / `lower` | 杂项 |

### 6.3 表达式语言（v1 最小集）

| 能力 | 示例 |
|---|---|
| 取值 | `args.day`、`hit.subject`、`lessons[0].subject` |
| 空安全 | `a?.b`、`coalesce(a.b, "—")` |
| 字面量 | `1`、`"语文"`、`true`、`null`、`[1,2]` |
| 运算 | `a + 1`、`a > b`、`a && b`、`!a`、`a ? b : c` |
| 集合 | `filter(lessons, l => l.subject == "语文")` |

**禁止**：赋值、`for`/`while`、`import`、`eval`、属性写入、文件/网络/进程/时间副作用。

### 6.4 运行时保障

| 保障 | 做法 |
|---|---|
| 编译期 | 语法、未知标识符、函数白名单、类型粗检，报错带行号 |
| 超时 | 单次执行 200ms，超时 `err` |
| 只读 | 传入数据源副本 |
| 输出 | 强制按 schema 组装 |
| 异常 | `{"status":"err","message":"..."}` |
| 日志 | 工具名/信号名、耗时、参数摘要、错误 |

### 6.5 与内置项共存

- `kind` 区分来源，对调用方无差别；
- **同名冲突时内置优先**，编辑器提示改名；
- `enabled=false` 不注册；
- 无 `impl` 的自定义项继续占位（工具返回未实现、信号不发）。

---

## 7. 导入 / 导出

### 7.1 文件格式（单一 bundle）

```jsonc
{
  "schema": "ca-msp-tools/1",
  "exportedAt": "2026-12-01T22:00:00",
  "source": {"app": "Schedule4.0", "version": "4.1.7", "node": "schedule4"},
  "tools":   [ /* 同 5.1 结构 */ ],
  "signals": [ /* 同 5.2 结构 */ ]
}
```

- 扩展名 `.msptools.json`，本质是 JSON；
- **只导出用户自定义项**（`builtin: false`），内置项导出无意义；
- 导出前若某项编译不通过，跳过并在结果里列出。

### 7.2 导出

| 方式 | 说明 |
|---|---|
| 导出全部 | 打包所有自定义工具 + 信号 |
| 导出单项 | 只含一个条目，便于单独分享 |
| 文件名 | `<node>_<日期>.msptools.json` |

### 7.3 导入

```
选文件 → 解析 & 校验（schema/名称/类型/编译） → 预览列表 → 选择要导入的项 → 冲突处理 → 写入
```

| 冲突 | 处理 |
|---|---|
| 名称与本机内置相同 | 禁止导入，提示改名 |
| 名称与本机自定义相同 | 每项可选：**跳过 / 覆盖 / 重命名（自动加 `_2`）** |
| 名称非法或编译失败 | 该项标红，不可勾选 |

- 预览窗口按工具/信号分组，每行一个勾选框（默认全选合法项）；
- 导入完成后刷新 MSP 页并提示「导入 3 项，跳过 1 项」。

### 7.4 安全

- 只接受本方案定义的字段，未知字段忽略；
- 不执行文件里的任何代码，只做编译校验；
- 导入大小限制（如 256 KB）与条目数限制（如 200 条）。

---

## 8. 编辑器：点选优先（一体机适配）

> 核心原则：**凡是能"点"出来的，一律不让人打字。**
> 教室里是一体机（触摸屏 + 屏幕键盘），打一个英文标识符的成本远高于点两下。

### 8.1 原则

| 原则 | 说明 |
|---|---|
| 选择优于输入 | 字段、类型、函数、时间、科目、星期全部用可点选的控件 |
| 输入框只留三种 | 工具名称、说明文字、自定义常量值（如 `"眼保健操"`） |
| 实时预览 | 每次点选后立刻显示"将返回/将广播"的 JSON 预览 |
| 文本兜底 | 高级用户可切到文本表达式，手写的表达式也可被点选改回 |

### 8.2 三块点选面板（常驻编辑器右侧）

**① 数据源树**（点一下插入字段）

```
schedule
 ├ now            → now.time / now.date / now.weekday
 ├ state          → in_class / break / after_school
 ├ lessons(day)   → 列表
 ├ current()      → 当前课时
 ├ next(n)        → 下一节
 └ dayOf(date)
lesson（当前课时对象）
 ├ subject / period / start / end / minutes / day / is_current / is_done
config
 └ language / week_parity
args（工具参数，自动列出）
event（信号上下文：type / trigger_time / lesson / next）
```

点一个字段，就在表达式末尾插入 `schedule.next(1).subject` 这样的片段，光标定位到可继续点选的位置。

**② 函数面板**（点一下套一层）

```
查询： lessons(day) · current() · next(n) · previous() · between(a,b)
集合： filter · map · sortBy · count · sum · avg · first · last
时间： minutesBetween(a,b) · fmt(v,"HH:mm") · parseTime(s) · addDays(d,n)
杂项： coalesce(a,b) · len · upper · lower
```

点 `filter` → 自动生成 `filter(lessons, l => ____ )`，光标落在空白处继续点字段。

**③ 值选择器**（按类型自动切换控件）

| 类型 | 控件 |
|---|---|
| `enum` | 下拉（科目、星期等**从当前课表自动生成选项**） |
| `time` | 时间轮 + 预设按钮（08:00 / 10:15 / 12:00 / 18:00 / 23:00） |
| `date` | 日期轮（今天 / 明天 / 本周一…快捷键） |
| `int` | 数字键盘 + 步进按钮（±1） |
| `bool` | 开关 |

**科目下拉的来源**：直接读 `Config/subject_config.json` 的科目分类，
不用用户手输"语文""数学"——避免拼写不一致导致的匹配失败。

### 8.3 工具编辑（4 步，几乎全点选）

| 步骤 | 点选 | 仍需输入 |
|---|---|---|
| ① 基本信息 | 启用开关 | 名称（自动转小写、校验格式）、说明 |
| ② 输入参数 | 「＋ 添加参数」→ 选类型、必填开关、默认值 | 参数名 |
| ③ 输出字段 | 「＋ 添加字段」→ 选类型 | 字段名 |
| ④ 实现与试运行 | 点字段/函数拼表达式；点「试运行」 | 无（复杂逻辑可切文本） |

**输出字段的一键生成**：若返回的是课时对象，可点「用整节课时」
自动铺开 `subject / startTime / endTime` 三个字段，不用逐个加。

### 8.4 信号编辑（4 步，几乎全点选）

| 步骤 | 点选 | 仍需输入 |
|---|---|---|
| ① 基本信息 | 启用开关 | 名称、说明 |
| ② 触发条件 | 类型下拉；`at_time` 时点时间预设 | 无 |
| ③ 消息数据 | 「＋ 添加字段」→ 选类型；点「用整节课时」铺字段 | 字段名 |
| ④ 实现与试运行 | 点字段拼载荷；点「模拟触发」看将广播的 JSON | 无 |

### 8.5 表达式构造器：两种模式

| 模式 | 交互 | 存储 |
|---|---|---|
| **可视化**（默认） | 每次点选追加一个片段，片段以"胶囊"形式显示，可点 × 删除、点 ↑↓ 调整 | 生成文本 |
| **文本**（高级） | 直接编辑文本，带语法高亮与行号 | 同一份文本 |

- 两种模式共用同一份表达式文本，随时切换；
- 可视化模式只覆盖"取值 + 单层函数调用"这类常见组合；
  嵌套较深时提示切换文本模式；
- 文本模式下点选面板仍可用（往光标处插入片段）。

### 8.6 键盘只用于这三处

1. 工具/信号/参数/字段的**名称**（短标识符，提供 `get-` `count-` 前缀按钮）；
2. **说明**文字（可留空）；
3. 自定义常量（如广播标题 `"眼保健操"`，提供常用文案下拉：眼保健操 / 上课提醒 / 放学提醒）。

### 8.7 一体机适配

- 所有可点控件 ≥44px，下拉展开项 ≥48px；
- 编辑器占满窗口，点选面板与主区域左右分栏（窄屏时面板改为底部抽屉）；
- 按钮文案用中文，避免英文缩写；
- 保存/取消固定在底部，48px 高。

## 9. 示例

### 例 1：上课/下课（内置，作对照）

```
信号 schedule.class.start  → 载荷 {event, period, subject, startTime, endTime}
信号 schedule.class.end    → 载荷 {event, nextPeriod, nextSubject, nextStartTime, leftTime}
```

### 例 2：眼保健操（自定义信号，固定时间点）

```jsonc
{
  "name": "onEyerobics", "desc": "眼保健操提醒", "kind": "declarative", "enabled": true,
  "trigger": {"type": "at_time", "time": "10:15"},
  "payload": [
    {"name": "title",   "type": "string", "desc": "提示标题"},
    {"name": "subject", "type": "string", "desc": "当前科目"},
    {"name": "next",    "type": "string", "desc": "下一节科目"}
  ],
  "impl": {
    "return": {
      "title":   "\"眼保健操\"",
      "subject": "schedule.current()?.subject ?? \"\"",
      "next":    "schedule.next(1)?.subject ?? \"\""
    }
  }
}
```

### 例 3：查询某天某科目的节数与总时长（工具）

```jsonc
{
  "name": "count-classes", "desc": "统计某天某科目的节数与总时长",
  "kind": "declarative", "enabled": true,
  "inputs": [
    {"name": "day", "type": "enum", "values": ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"],
     "labels": ["周一","周二","周三","周四","周五","周六","周日"],
     "required": false, "default": "", "desc": "留空表示今天"},
    {"name": "subject", "type": "string", "required": false, "default": "", "desc": "留空表示全部科目"}
  ],
  "output": [
    {"name": "count",   "type": "int", "desc": "节数"},
    {"name": "minutes", "type": "int", "desc": "总时长（分钟）"}
  ],
  "impl": {
    "steps": [
      {"let": "lessons", "expr": "schedule.lessons(args.day)"},
      {"let": "hits",    "expr": "args.subject == \"\" ? lessons : filter(lessons, l => l.subject == args.subject)"}
    ],
    "return": {"count": "count(hits)", "minutes": "sum(hits, l => l.minutes)"}
  }
}
```

### 例 4：明天第几节是什么课（工具，带日期偏移）

```jsonc
{
  "name": "get-class-of-date",
  "desc": "查询指定日期第几节的科目",
  "inputs": [
    {"name": "date", "type": "date", "required": true, "desc": "日期"},
    {"name": "period", "type": "int", "required": true, "min": 1, "max": 20, "desc": "第几节"}
  ],
  "output": [
    {"name": "subject", "type": "string"},
    {"name": "startTime", "type": "time"}
  ],
  "impl": {
    "steps": [
      {"let": "day", "expr": "schedule.dayOf(args.date)"},
      {"let": "hit", "expr": "schedule.lessons(day)[args.period - 1]"}
    ],
    "return": {"subject": "hit?.subject ?? \"\"", "startTime": "hit?.startTime ?? \"\""}
  }
}
```

---

## 10. 分期实施

| 阶段 | 内容 | 预估 |
|---|---|---|
| **P1** | catalog v2（tools+signals 新字段）、类型校验、输出组装、导入导出、**字段/函数点选面板 + 可视化表达式拼接**（实现先支持常量与简单取值） | 3–4 天 |
| **P2** | 表达式引擎 v1（取值/空安全/运算/集合/白名单函数）+ 工具试运行 + 信号模拟触发 | 2–3 天 |
| **P3** | 触发器类型补齐（lesson_start/end、day_start）、点选面板检索/收藏、v1 数据迁移、文档与示例 | 1–2 天 |

导入导出放 P1，因为它不依赖表达式引擎——先把「定义可分享」跑通，用户之间就能互相交换工具模板。

---

## 11. 风险与对策

| 风险 | 对策 |
|---|---|
| 表达式能力有限 | 明确边界，复杂逻辑引导做内置工具 |
| 安全 | 白名单 + 只读 + 超时；导入只做编译校验，不执行 |
| 性能 | 编译缓存；单次 <200ms；触发时如有多信号同刻，顺序执行并限总时 |
| 数据兼容 | v1 catalog 自动升级；解析失败拒绝保存 |
| 调试困难 | 试运行 / 模拟触发 + 编译错误定位 + 调用日志 |
| 导入冲突 | 逐项选择跳过/覆盖/重命名，预览里标出非法项 |

---

## 12. 待定问题

1. 信号是否允许「只在某个时间段内触发」（如只在周一至周五）；
2. 是否需要「触发后延迟 N 分钟再发」（课前提醒）：
   倾向用 `at_time` 配合表达式算时间，不做延迟队列；
3. 导入的 bundle 是否需要签名/校验和（防止手改坏文件）；
4. 是否需要把内置工具的说明也纳入导入导出（目前只导出自定义项）。
