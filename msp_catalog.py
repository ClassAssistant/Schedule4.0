"""MSP 对外清单 v2：用户可增删改的「工具」和「信号」。

存放：`<启动器>/.msp/schedule/catalog.json`（独立运行时 `<课表>/.msp/catalog.json`）

    {
      "schema": 2,
      "tools": [
        {"name": "get-lesson-state", "kind": "builtin", "enabled": true,
         "desc": "...", "inputs": [...], "output": [...], "impl": {...}}
      ],
      "signals": [
        {"name": "schedule.class.start", "kind": "builtin",
         "trigger": {"type": "class_start"}, "payload": [...], "impl": {...}}
      ]
    }

- `kind: builtin` 由代码实现（3 个工具 + 2 个信号），可改说明、可停用，不能改名；
- `kind: declarative` 是用户定义的，引擎按 `impl` 里的表达式求值；
- 旧版（v1）清单会在读取时自动迁移到 v2。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR: Path = Path(__file__).resolve().parent

def _catalog_path() -> Path:
    """清单路径：启动器里放 <启动器>/.msp/schedule/catalog.json，
    独立运行放课表自己的 .msp/catalog.json（旧位置会自动迁移）。"""
    from msp_storage import catalog_path

    return catalog_path()

SCHEMA_VERSION: int = 2
BUNDLE_SCHEMA: str = 'ca-msp-tools/1'
BUNDLE_MAX_BYTES: int = 256 * 1024
BUNDLE_MAX_ITEMS: int = 200

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$')
TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')

TRIGGER_TYPES: Tuple[str, ...] = ('at_time', 'class_start', 'class_end',
                                  'lesson_start', 'lesson_end', 'lesson_before',
                                  'day_start')
TRIGGER_LABELS: Dict[str, str] = {
    'at_time': '每天固定时间',
    'class_start': '上课时',
    'class_end': '下课时',
    'lesson_start': '某节课开始',
    'lesson_end': '某节课结束',
    'lesson_before': '某节课开始前 N 分钟',
    'day_start': '每天首次运行后',
}
TYPE_LABELS: Dict[str, str] = {
    'string': '文本',
    'int': '整数',
    'number': '小数',
    'bool': '开关',
    'enum': '单选',
    'date': '日期',
    'time': '时间',
    'datetime': '日期时间',
    'list': '列表',
    'object': '对象',
    'any': '任意',
}


# ==================== 默认清单 ====================

def default_catalog() -> Dict[str, List[Dict[str, Any]]]:
    """内置 3 个工具 + 2 个信号（v2 结构，带输入/输出/载荷定义）。"""
    return {
        'schema': SCHEMA_VERSION,
        'tools': [
            {
                'name': 'get-lesson-state',
                'kind': 'builtin',
                'enabled': True,
                'desc': '查询当前实时上课状态',
                'inputs': [],
                'output': [
                    {'name': 'status', 'type': 'string', 'desc': '状态标识'},
                    {'name': 'isInClass', 'type': 'bool', 'desc': '是否在上课'},
                    {'name': 'isBreak', 'type': 'bool', 'desc': '是否在课间'},
                    {'name': 'currentPeriod', 'type': 'int', 'desc': '当前第几节'},
                    {'name': 'currentSubject', 'type': 'string', 'desc': '当前科目'},
                    {'name': 'currentStartTime', 'type': 'time', 'desc': '本节开始'},
                    {'name': 'currentEndTime', 'type': 'time', 'desc': '本节结束'},
                    {'name': 'remainingTime', 'type': 'int', 'desc': '本节剩余分钟'},
                    {'name': 'nextPeriod', 'type': 'int', 'desc': '下一节序号'},
                    {'name': 'nextSubject', 'type': 'string', 'desc': '下一节科目'},
                    {'name': 'nextStartTime', 'type': 'time', 'desc': '下一节开始'},
                ],
            },
            {
                'name': 'get-today-schedule',
                'kind': 'builtin',
                'enabled': True,
                'desc': '获取当天或指定星期的完整课表',
                'inputs': [
                    {'name': 'day', 'type': 'enum', 'required': False, 'default': '',
                     'values': ['Monday', 'Tuesday', 'Wednesday', 'Thursday',
                                'Friday', 'Saturday', 'Sunday'],
                     'labels': ['周一', '周二', '周三', '周四', '周五', '周六', '周日'],
                     'desc': '星期，留空取当天'},
                ],
                'output': [
                    {'name': 'status', 'type': 'string', 'desc': '状态标识'},
                    {'name': 'day', 'type': 'string', 'desc': '实际查询的星期'},
                    {'name': 'lessons', 'type': 'list', 'desc': '课时列表'},
                    {'name': 'dividerIndices', 'type': 'list', 'desc': '分隔线位置'},
                    {'name': 'totalPeriods', 'type': 'int', 'desc': '总节数'},
                ],
            },
            {
                'name': 'swap-course',
                'kind': 'builtin',
                'enabled': True,
                'desc': '临时换课（写入换课记录，当天生效）',
                'inputs': [
                    {'name': 'day_name', 'type': 'string', 'required': True,
                     'desc': '星期名，如 Monday'},
                    {'name': 'lesson_key', 'type': 'string', 'required': True,
                     'desc': '课时键，如 lesson_1'},
                    {'name': 'old_subject', 'type': 'string', 'required': True,
                     'desc': '原科目'},
                    {'name': 'new_subject', 'type': 'string', 'required': True,
                     'desc': '新科目'},
                    {'name': 'swap_date', 'type': 'date', 'required': False, 'default': '',
                     'desc': '换课日期，默认今天'},
                ],
                'output': [
                    {'name': 'status', 'type': 'string', 'desc': '状态标识'},
                    {'name': 'swap_date', 'type': 'date', 'desc': '生效日期'},
                ],
            },
        ],
        'signals': [
            {
                'name': 'schedule.class.start',
                'kind': 'builtin',
                'enabled': True,
                'desc': '上课事件（非上课 → 上课时发布一次）',
                'trigger': {'type': 'class_start'},
                'payload': [
                    {'name': 'event', 'type': 'string', 'desc': '事件名'},
                    {'name': 'period', 'type': 'int', 'desc': '第几节'},
                    {'name': 'subject', 'type': 'string', 'desc': '科目'},
                    {'name': 'startTime', 'type': 'time', 'desc': '开始时间'},
                    {'name': 'endTime', 'type': 'time', 'desc': '结束时间'},
                ],
                'impl': {},
            },
            {
                'name': 'schedule.class.end',
                'kind': 'builtin',
                'enabled': True,
                'desc': '下课事件（进入课间时发布一次）',
                'trigger': {'type': 'class_end'},
                'payload': [
                    {'name': 'event', 'type': 'string', 'desc': '事件名'},
                    {'name': 'nextPeriod', 'type': 'int', 'desc': '下一节序号'},
                    {'name': 'nextSubject', 'type': 'string', 'desc': '下一节科目'},
                    {'name': 'nextStartTime', 'type': 'time', 'desc': '下一节开始'},
                    {'name': 'leftTime', 'type': 'int', 'desc': '距下一节分钟'},
                ],
                'impl': {},
            },
        ],
    }


# ==================== 规范化 / 迁移 ====================

def _fix_fields(raw: Any) -> List[Dict[str, Any]]:
    """把输入/输出/载荷字段表整理成统一结构。"""
    out: List[Dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if not name or not NAME_RE.match(name):
            continue
        field: Dict[str, Any] = {
            'name': name,
            'type': str(item.get('type') or 'string').strip().lower(),
            'desc': str(item.get('desc') or ''),
        }
        if field['type'] not in TYPE_LABELS:
            field['type'] = 'string'
        if field['type'] == 'enum':
            field['values'] = [str(v) for v in (item.get('values') or [])]
            labels = item.get('labels') or []
            if labels:
                field['labels'] = [str(v) for v in labels]
        if item.get('required'):
            field['required'] = True
        if 'default' in item and item.get('default') not in (None, ''):
            field['default'] = item['default']
        for key in ('min', 'max'):
            if isinstance(item.get(key), int):
                field[key] = item[key]
        out.append(field)
    return out


def _fix_impl(raw: Any) -> Dict[str, Any]:
    impl = raw if isinstance(raw, dict) else {}
    steps = []
    for step in impl.get('steps') or []:
        if not isinstance(step, dict):
            continue
        name = str(step.get('let') or '').strip()
        expr = str(step.get('expr') or '').strip()
        if name and expr:
            steps.append({'let': name, 'expr': expr})
    returns = {}
    for key, expr in (impl.get('return') or {}).items():
        text = str(expr or '').strip()
        if text:
            returns[str(key)] = text
    out: Dict[str, Any] = {}
    if steps:
        out['steps'] = steps
    if returns:
        out['return'] = returns
    return out


def _migrate_tool(item: Dict[str, Any], builtin: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 v1 的工具条目升级成 v2。"""
    if builtin is not None:
        merged = dict(builtin)
        merged['desc'] = str(item.get('desc') or merged.get('desc') or '')
        merged['enabled'] = bool(item.get('enabled', True))
        return merged

    name = str(item.get('name') or '').strip()
    params = str(item.get('params') or '').strip()
    returns = str(item.get('returns') or '').strip()
    inputs: List[Dict[str, Any]] = []
    for line in params.splitlines():
        text = line.strip()
        if not text or text in ('无参数', '-'):
            continue
        head = re.split(r'[：:，,\s]', text, maxsplit=1)[0].strip()
        if head and NAME_RE.match(head):
            inputs.append({'name': head, 'type': 'string', 'desc': text})
    output: List[Dict[str, Any]] = []
    for line in returns.splitlines():
        text = line.strip()
        if not text:
            continue
        head = re.split(r'[：:，,\s]', text, maxsplit=1)[0].strip()
        if head and NAME_RE.match(head):
            output.append({'name': head, 'type': 'string', 'desc': text})

    return {
        'name': name,
        'kind': str(item.get('kind') or 'declarative'),
        'enabled': bool(item.get('enabled', True)),
        'desc': str(item.get('desc') or ''),
        'inputs': _fix_fields(item.get('inputs')) or inputs,
        'output': _fix_fields(item.get('output')) or output,
        'impl': _fix_impl(item.get('impl')),
    }


def _migrate_signal(item: Dict[str, Any],
                    builtin: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 v1 的信号条目升级成 v2（v1 只有 name/desc/payload/trigger 文本）。"""
    if builtin is not None:
        merged = dict(builtin)
        merged['desc'] = str(item.get('desc') or merged.get('desc') or '')
        merged['enabled'] = bool(item.get('enabled', True))
        return merged

    name = str(item.get('name') or '').strip()
    trigger_text = str(item.get('trigger') or '').strip()
    trigger: Dict[str, Any] = {'type': 'at_time', 'time': ''}
    if TIME_RE.match(trigger_text):
        trigger['time'] = trigger_text
    payload: List[Dict[str, Any]] = []
    for line in str(item.get('payload') or '').splitlines():
        text = line.strip()
        if not text:
            continue
        head = re.split(r'[：:，,\s]', text, maxsplit=1)[0].strip()
        if head and NAME_RE.match(head):
            payload.append({'name': head, 'type': 'string', 'desc': text})
    return {
        'name': name,
        'kind': str(item.get('kind') or 'declarative'),
        'enabled': bool(item.get('enabled', True)),
        'desc': str(item.get('desc') or ''),
        'trigger': _fix_trigger(item.get('trigger')) or trigger,
        'payload': _fix_fields(item.get('payload')) or payload,
        'impl': _fix_impl(item.get('impl')),
    }


def _fix_trigger(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    ttype = str(raw.get('type') or '').strip()
    if ttype not in TRIGGER_TYPES:
        return None
    trigger: Dict[str, Any] = {'type': ttype}
    if ttype in ('at_time', 'day_start'):
        text = str(raw.get('time') or '').strip()
        if not TIME_RE.match(text):
            return None
        trigger['time'] = text
    if ttype in ('lesson_start', 'lesson_end') and isinstance(raw.get('period'), int):
        trigger['period'] = raw['period']
    if ttype == 'lesson_before':
        if not isinstance(raw.get('minutes'), int):
            return None
        trigger['minutes'] = raw['minutes']
        if isinstance(raw.get('period'), int):
            trigger['period'] = raw['period']
    return trigger


def _normalize(doc: Any) -> Dict[str, Any]:
    """迁移 + 整理成 v2；坏数据直接回退到默认值。"""
    base = default_catalog()
    if not isinstance(doc, dict):
        return base

    def collect(key: str, defaults: List[Dict[str, Any]], migrate) -> List[Dict[str, Any]]:
        raw_list = doc.get(key) if isinstance(doc.get(key), list) else []
        raw_by_name = {str(x.get('name')): x for x in raw_list if isinstance(x, dict)}
        out: List[Dict[str, Any]] = []
        seen = set()
        for spec in defaults:
            user = raw_by_name.get(spec['name'])
            out.append(migrate(user, spec) if user else dict(spec))
            seen.add(spec['name'])
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            if not name or name in seen or not NAME_RE.match(name):
                continue
            out.append(migrate(item, None))
            seen.add(name)
        return out

    return {
        'schema': SCHEMA_VERSION,
        'tools': collect('tools', base['tools'], _migrate_tool),
        'signals': collect('signals', base['signals'], _migrate_signal),
    }


# ==================== 读写 ====================

def load_catalog() -> Dict[str, Any]:
    """读清单；文件不存在或坏掉时返回默认值（并补写一份）。"""
    try:
        raw = json.loads(_catalog_path().read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        doc = default_catalog()
        save_catalog(doc)
        return doc
    doc = _normalize(raw)
    if raw.get('schema') != SCHEMA_VERSION:
        save_catalog(doc)
    return doc


def save_catalog(doc: Dict[str, Any]) -> bool:
    try:
        path = _catalog_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(_normalize(doc), ensure_ascii=False, indent=4) + '\n',
            encoding='utf-8')
        return True
    except OSError:
        return False


def enabled_tools(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [t for t in doc.get('tools', []) if t.get('enabled', True)]


def enabled_signals(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [s for s in doc.get('signals', []) if s.get('enabled', True)]


def find_item(doc: Dict[str, Any], kind: str, name: str) -> Optional[Dict[str, Any]]:
    key = 'signals' if kind == 'signal' else 'tools'
    for item in doc.get(key, []):
        if str(item.get('name')) == name:
            return item
    return None


def next_event_path(name: str) -> str:
    """自定义信号的发布路径：schedule.event.<name>（已经是路径就原样用）。"""
    return name if name.startswith('schedule.') else f'schedule.event.{name}'


def valid_trigger(text: str) -> bool:
    return bool(TIME_RE.match(str(text or '').strip()))


# ==================== 校验 ====================

def validate_item(spec: Dict[str, Any], kind: str) -> List[str]:
    """静态校验一条工具/信号定义，返回错误列表。"""
    from msp_engine import validate_spec

    errors = validate_spec(spec, kind)
    fields_key = 'payload' if kind == 'signal' else 'output'
    names = set()
    for field in spec.get(fields_key) or []:
        name = str(field.get('name') or '')
        if name in names:
            errors.append(f'{fields_key} 字段重复：{name}')
        names.add(name)
    if kind == 'tool':
        input_names = set()
        for field in spec.get('inputs') or []:
            name = str(field.get('name') or '')
            if name in input_names:
                errors.append(f'输入参数重复：{name}')
            input_names.add(name)
            if field.get('type') == 'enum' and not (field.get('values') or []):
                errors.append(f'参数 {name} 是单选，但没有可选值')
    return errors


# ==================== 导入 / 导出 ====================

def export_bundle(kind: Optional[str] = None,
                  name: Optional[str] = None) -> Dict[str, Any]:
    """导出用户自定义项为 bundle（内置项不导出）。"""
    doc = load_catalog()
    tools = [t for t in doc.get('tools', []) if t.get('kind') != 'builtin']
    signals = [s for s in doc.get('signals', []) if s.get('kind') != 'builtin']
    if kind in ('tool', 'signal') and name:
        key = 'signals' if kind == 'signal' else 'tools'
        pool = doc.get(key, [])
        match = [x for x in pool if str(x.get('name')) == name
                 and x.get('kind') != 'builtin']
        tools = match if kind == 'tool' else []
        signals = match if kind == 'signal' else []
    return {
        'schema': BUNDLE_SCHEMA,
        'exportedAt': time.strftime('%Y-%m-%dT%H:%M:%S'),
        'source': {'app': 'Schedule4.0', 'node': 'schedule4'},
        'tools': tools,
        'signals': signals,
    }


def import_bundle(bundle: Any, conflict: str = 'skip') -> Dict[str, Any]:
    """导入 bundle。

    conflict: skip（跳过同名）/ overwrite（覆盖同名）/ rename（自动改名）
    返回 {'imported': int, 'skipped': int, 'renamed': [...], 'errors': [...]}
    """
    result: Dict[str, Any] = {'imported': 0, 'skipped': 0, 'renamed': [], 'errors': []}
    if not isinstance(bundle, dict):
        result['errors'].append('文件内容不是有效的 JSON 对象')
        return result
    if str(bundle.get('schema') or '') != BUNDLE_SCHEMA:
        result['errors'].append(f'不支持的文件版本：{bundle.get("schema") or "空"}')
        return result
    if conflict not in ('skip', 'overwrite', 'rename'):
        conflict = 'skip'

    doc = load_catalog()
    total = 0
    for kind, key in (('tool', 'tools'), ('signal', 'signals')):
        items = bundle.get(key) or []
        if not isinstance(items, list):
            continue
        for raw in items:
            total += 1
            if total > BUNDLE_MAX_ITEMS:
                result['errors'].append(f'条目超过上限 {BUNDLE_MAX_ITEMS}')
                break
            spec = _migrate_tool(raw, None) if kind == 'tool' else _migrate_signal(raw, None)
            spec['kind'] = 'declarative'
            errors = validate_item(spec, kind)
            if errors:
                result['errors'].append(f'{spec.get("name")}：{"；".join(errors)}')
                continue

            name = str(spec.get('name'))
            existing = find_item(doc, kind, name)
            if existing is not None:
                if existing.get('kind') == 'builtin':
                    result['errors'].append(f'{name}：与内置项重名，请改名后再导入')
                    continue
                if conflict == 'skip':
                    result['skipped'] += 1
                    continue
                if conflict == 'rename':
                    index = 2
                    while find_item(doc, kind, f'{name}_{index}') is not None:
                        index += 1
                    spec['name'] = f'{name}_{index}'
                    result['renamed'].append(f'{name} → {spec["name"]}')
                elif conflict == 'overwrite':
                    doc[key] = [x for x in doc[key] if str(x.get('name')) != name]
            doc[key].append(spec)
            result['imported'] += 1

    if result['imported']:
        save_catalog(doc)
    return result


def load_bundle_file(path: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """读 bundle 文件并做大小检查，返回 (bundle, 错误)。"""
    try:
        size = Path(path).stat().st_size
    except OSError as exc:
        return None, f'读不到文件：{exc}'
    if size > BUNDLE_MAX_BYTES:
        return None, f'文件太大（{size // 1024} KB，上限 {BUNDLE_MAX_BYTES // 1024} KB）'
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        return None, f'不是有效的 JSON：{exc}'
    return data, None


def save_bundle_file(bundle: Dict[str, Any], path: str) -> Optional[str]:
    """把 bundle 写到文件，返回错误（None 表示成功）。"""
    try:
        Path(path).write_text(
            json.dumps(bundle, ensure_ascii=False, indent=4) + '\n', encoding='utf-8')
        return None
    except OSError as exc:
        return f'写入失败：{exc}'
