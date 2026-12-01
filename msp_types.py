"""MSP 自定义工具/信号的类型系统。

职责：
  · 把「类型名」翻译成 JSON Schema（给对端看的能力清单）；
  · 调用时按类型校验 + 宽松强制转换参数（`"1"` → 1）；
  · 执行后按输出字段表组装结果（缺字段补默认、多余丢弃、类型不符尝试转换）。

类型名见 TYPE_NAMES；未标注一律按 string 处理。
"""
from __future__ import annotations

import re
from datetime import date, datetime, time as dtime
from typing import Any, Dict, List, Optional, Tuple

TYPE_NAMES = ('string', 'int', 'number', 'bool', 'enum', 'date', 'time',
              'datetime', 'list', 'object', 'any')

_DATE_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})$')
_TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$')

DEFAULTS: Dict[str, Any] = {
    'string': '',
    'int': 0,
    'number': 0.0,
    'bool': False,
    'enum': '',
    'date': '',
    'time': '',
    'datetime': '',
    'list': [],
    'object': {},
    'any': None,
}


class TypeConversionError(ValueError):
    """参数或结果无法转换成声明的类型。"""


def normalize_type(name: Any) -> str:
    text = str(name or 'string').strip().lower()
    return text if text in TYPE_NAMES else 'string'


def json_schema(field: Dict[str, Any]) -> Dict[str, Any]:
    """把一个字段定义翻译成 JSON Schema 片段。"""
    t = normalize_type(field.get('type'))
    desc = str(field.get('desc') or '')
    schema: Dict[str, Any] = {}
    if t == 'int':
        schema = {'type': 'integer'}
        if isinstance(field.get('min'), int):
            schema['minimum'] = field['min']
        if isinstance(field.get('max'), int):
            schema['maximum'] = field['max']
    elif t == 'number':
        schema = {'type': 'number'}
    elif t == 'bool':
        schema = {'type': 'boolean'}
    elif t == 'enum':
        schema = {'type': 'string', 'enum': [str(v) for v in (field.get('values') or [])]}
    elif t == 'date':
        schema = {'type': 'string', 'format': 'date'}
    elif t == 'time':
        schema = {'type': 'string', 'format': 'time'}
    elif t == 'datetime':
        schema = {'type': 'string', 'format': 'date-time'}
    elif t == 'list':
        schema = {'type': 'array', 'items': {'type': 'string'}}
    elif t == 'object':
        schema = {'type': 'object'}
    elif t == 'any':
        schema = {}
    else:
        schema = {'type': 'string'}
    if desc:
        schema['description'] = desc
    return schema


def inputs_schema(fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把输入字段表翻译成工具参数 schema（object）。"""
    props: Dict[str, Any] = {}
    required: List[str] = []
    for field in fields or []:
        name = str(field.get('name') or '').strip()
        if not name:
            continue
        schema = json_schema(field)
        if field.get('default') not in (None, ''):
            schema['default'] = field['default']
        props[name] = schema
        if field.get('required'):
            required.append(name)
    out: Dict[str, Any] = {'type': 'object', 'properties': props}
    if required:
        out['required'] = required
    return out


def outputs_schema(fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把输出字段表翻译成 object schema。"""
    props: Dict[str, Any] = {}
    for field in fields or []:
        name = str(field.get('name') or '').strip()
        if name:
            props[name] = json_schema(field)
    return {'type': 'object', 'properties': props}


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('1', 'true', 'yes', 'on', '是', '真'):
        return True
    if text in ('0', 'false', 'no', 'off', '否', '假', ''):
        return False
    raise TypeConversionError(f'无法转换成布尔值：{value!r}')


def parse_time(text: str) -> dtime:
    match = _TIME_RE.match(str(text).strip())
    if not match:
        raise TypeConversionError(f'时间格式应为 HH:MM[:SS]：{text!r}')
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3) or 0)
    return dtime(hour, minute, second)


def parse_date(text: str) -> date:
    match = _DATE_RE.match(str(text).strip())
    if not match:
        raise TypeConversionError(f'日期格式应为 YYYY-MM-DD：{text!r}')
    return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def convert(value: Any, type_name: str, field: Optional[Dict[str, Any]] = None) -> Any:
    """把 value 转成 type_name 表示的类型；失败抛 TypeConversionError。"""
    t = normalize_type(type_name)
    field = field or {}
    if t == 'any':
        return value
    if t == 'string':
        if isinstance(value, str):
            return value
        if value is None:
            return ''
        if isinstance(value, bool):
            return 'true' if value else 'false'
        if isinstance(value, (date, datetime, dtime)):
            return str(value)
        return str(value)
    if t == 'int':
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            number = value
        elif isinstance(value, float):
            number = int(round(value))
        else:
            try:
                number = int(float(str(value).strip()))
            except (TypeError, ValueError) as exc:
                raise TypeConversionError(f'无法转换成整数：{value!r}') from exc
        if isinstance(field.get('min'), int) and number < field['min']:
            raise TypeConversionError(f'{number} 小于最小值 {field["min"]}')
        if isinstance(field.get('max'), int) and number > field['max']:
            raise TypeConversionError(f'{number} 大于最大值 {field["max"]}')
        return number
    if t == 'number':
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise TypeConversionError(f'无法转换成数字：{value!r}') from exc
    if t == 'bool':
        return _to_bool(value)
    if t == 'enum':
        text = str(value if value is not None else '').strip()
        values = [str(v) for v in (field.get('values') or [])]
        if values and text not in values:
            raise TypeConversionError(
                f'取值必须是 {"/".join(values)} 之一：{value!r}')
        return text
    if t == 'date':
        if value in (None, ''):
            return ''
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        return parse_date(value).isoformat()
    if t == 'time':
        if value in (None, ''):
            return ''
        if isinstance(value, datetime):
            return value.time().strftime('%H:%M:%S')
        if isinstance(value, dtime):
            return value.strftime('%H:%M:%S')
        return parse_time(value).strftime('%H:%M:%S')
    if t == 'datetime':
        if value in (None, ''):
            return ''
        if isinstance(value, datetime):
            return value.strftime('%Y-%m-%dT%H:%M:%S')
        text = str(value).strip().replace(' ', 'T')
        try:
            return datetime.fromisoformat(text).strftime('%Y-%m-%dT%H:%M:%S')
        except ValueError as exc:
            raise TypeConversionError(f'无法转换成日期时间：{value!r}') from exc
    if t == 'list':
        if isinstance(value, list):
            return value
        if isinstance(value, tuple):
            return list(value)
        if value is None:
            return []
        return [value]
    if t == 'object':
        if isinstance(value, dict):
            return value
        raise TypeConversionError(f'无法转换成对象：{value!r}')
    return value


def coerce_args(fields: List[Dict[str, Any]],
                provided: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """按输入字段表校验并转换参数。

    返回 (规范化的参数, 错误列表)。任何错误都会让调用方返回 err。
    """
    out: Dict[str, Any] = {}
    errors: List[str] = []
    provided = provided or {}
    known = {str(f.get('name') or '') for f in fields or [] if f.get('name')}

    for field in fields or []:
        name = str(field.get('name') or '').strip()
        if not name:
            continue
        if name in provided and provided[name] not in (None, ''):
            raw = provided[name]
        elif field.get('default') not in (None, ''):
            raw = field['default']
        elif field.get('required'):
            errors.append(f'缺少必填参数 {name}')
            continue
        else:
            out[name] = DEFAULTS[normalize_type(field.get('type'))]
            continue
        try:
            out[name] = convert(raw, field.get('type'), field)
        except TypeConversionError as exc:
            errors.append(f'参数 {name}：{exc}')

    for name in provided:
        if name not in known and provided[name] not in (None, ''):
            # 未知参数不报错，忽略即可（对端可能多传）
            continue
    return out, errors


def assemble_output(fields: List[Dict[str, Any]],
                    values: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """按输出字段表组装结果：缺字段补默认、多余丢弃、类型不符则报错。"""
    out: Dict[str, Any] = {}
    errors: List[str] = []
    values = values or {}
    for field in fields or []:
        name = str(field.get('name') or '').strip()
        if not name:
            continue
        raw = values.get(name)
        if raw is None and name not in values:
            out[name] = DEFAULTS[normalize_type(field.get('type'))]
            continue
        try:
            out[name] = convert(raw, field.get('type'), field)
        except TypeConversionError as exc:
            errors.append(f'输出 {name}：{exc}')
    return out, errors
