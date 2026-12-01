"""MSP 统一执行引擎：把「用户定义的工具 / 信号」跑起来。

两种入口共用同一套内核（表达式求值 + 类型校验 + 输出组装）：

    run_tool(spec, args)       → 查询类工具，返回 {status, ...输出字段}
    run_signal(spec, event)    → 时间点事件，返回 {status, ...载荷字段}

数据全部来自课表本身（课程表 + 时间表），只读，不产生副作用。
"""
from __future__ import annotations

import re

from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

import msp_expr
from msp_types import assemble_output, coerce_args

DAY_NAMES: List[str] = ['Monday', 'Tuesday', 'Wednesday', 'Thursday',
                        'Friday', 'Saturday', 'Sunday']
DAY_LABELS: Dict[str, str] = {
    'Monday': '周一', 'Tuesday': '周二', 'Wednesday': '周三', 'Thursday': '周四',
    'Friday': '周五', 'Saturday': '周六', 'Sunday': '周日',
}


# ==================== 时间与课表数据 ====================

def now_datetime(debug_config: Any = None) -> datetime:
    """当前时间（支持 DebugConfig 模拟时间）。"""
    if debug_config is not None:
        try:
            value = debug_config.get_current_datetime()
            if isinstance(value, datetime):
                return value
        except Exception:  # noqa: BLE001
            pass
    return datetime.now()


def parse_clock(text: Any) -> Optional[dtime]:
    raw = str(text or '').strip()
    if not raw:
        return None
    try:
        parts = [int(x) for x in raw.split(':')]
    except ValueError:
        return None
    if len(parts) < 2:
        return None
    hour, minute = parts[0], parts[1]
    second = parts[2] if len(parts) > 2 else 0
    try:
        return dtime(hour, minute, second)
    except ValueError:
        return None


def _lesson_entries(schedule_data: Any) -> List[Tuple[str, dtime, dtime]]:
    """把时间表整理成 [(key, start, end)]，按开始时间排序。"""
    timetable = getattr(schedule_data, 'timetable_data', None) or {}
    entries: List[Tuple[str, dtime, dtime]] = []
    for key, value in timetable.items():
        if not str(key).startswith('lesson_'):
            continue
        if not isinstance(value, (list, tuple)) or len(value) < 2:
            continue
        start = parse_clock(value[0])
        end = parse_clock(value[1])
        if start is None or end is None:
            continue
        entries.append((str(key), start, end))
    entries.sort(key=lambda item: item[1])
    return entries


def lessons_of_day(schedule_data: Any, day: str,
                   now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """构造某一天的课时对象列表（引擎里 lesson 的字段定义）。"""
    curriculum = getattr(schedule_data, 'curriculum_data', None) or {}
    subjects: Dict[str, Any] = curriculum.get(day) or {}
    now = now or datetime.now()
    current_time = now.time() if now.date() == date.today() else dtime(0, 0)

    out: List[Dict[str, Any]] = []
    for index, (key, start, end) in enumerate(_lesson_entries(schedule_data), start=1):
        subject = str(subjects.get(key) or '')
        minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
        out.append({
            'key': key,
            'period': index,
            'subject': subject,
            'start': start.strftime('%H:%M:%S'),
            'end': end.strftime('%H:%M:%S'),
            'startTime': start.strftime('%H:%M:%S'),
            'endTime': end.strftime('%H:%M:%S'),
            'minutes': max(0, minutes),
            'day': day,
            'is_current': start <= current_time < end,
            'is_done': current_time >= end,
        })
    return out


def day_name_of(value: Any) -> str:
    """把日期 / 星期名 / 空值统一成 Monday…Sunday。"""
    if isinstance(value, datetime):
        return DAY_NAMES[value.weekday()]
    if isinstance(value, date):
        return DAY_NAMES[value.weekday()]
    text = str(value or '').strip()
    if not text:
        return DAY_NAMES[datetime.now().weekday()]
    lowered = text.lower()
    for name in DAY_NAMES:
        if name.lower() == lowered or DAY_LABELS[name] == text:
            return name
    try:
        return DAY_NAMES[date.fromisoformat(text).weekday()]
    except ValueError:
        return DAY_NAMES[datetime.now().weekday()]


# ==================== 上下文 ====================

def build_context(schedule_data: Any, debug_config: Any = None,
                  args: Optional[Dict[str, Any]] = None,
                  event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """构造表达式可用的只读上下文。"""
    now = now_datetime(debug_config)
    today = DAY_NAMES[now.weekday()]

    def lessons(day: Any = '') -> List[Dict[str, Any]]:
        target = day_name_of(day) if day else today
        return lessons_of_day(schedule_data, target, now)

    def current() -> Optional[Dict[str, Any]]:
        for lesson in lessons_of_day(schedule_data, today, now):
            if lesson['is_current']:
                return lesson
        return None

    def next_lesson(n: Any = 1) -> Optional[Dict[str, Any]]:
        try:
            offset = max(1, int(n))
        except (TypeError, ValueError):
            offset = 1
        remaining = [l for l in lessons_of_day(schedule_data, today, now)
                     if not l['is_done']]
        if len(remaining) >= offset:
            return remaining[offset - 1]
        return None

    def previous() -> Optional[Dict[str, Any]]:
        done = [l for l in lessons_of_day(schedule_data, today, now) if l['is_done']]
        return done[-1] if done else None

    def between(start: Any, end: Any) -> List[Dict[str, Any]]:
        begin = parse_clock(start)
        finish = parse_clock(end)
        if begin is None or finish is None:
            return []
        return [l for l in lessons_of_day(schedule_data, today, now)
                if begin <= parse_clock(l['start']) and parse_clock(l['end']) <= finish]

    def day_of(value: Any = '') -> str:
        return day_name_of(value) if value else today

    def state() -> str:
        current_lesson = current()
        if current_lesson is not None:
            return 'in_class'
        remaining = [l for l in lessons_of_day(schedule_data, today, now)
                     if not l['is_done']]
        return 'break' if remaining else 'after_school'

    schedule_ns: Dict[str, Any] = {
        'now': {
            'date': now.date().isoformat(),
            'time': now.strftime('%H:%M:%S'),
            'datetime': now.strftime('%Y-%m-%dT%H:%M:%S'),
            'weekday': today,
            'weekdayLabel': DAY_LABELS.get(today, ''),
        },
        'today': today,
        'state': state(),
        'lessons': lessons,
        'current': current,
        'next': next_lesson,
        'previous': previous,
        'between': between,
        'dayOf': day_of,
    }

    context: Dict[str, Any] = {
        'schedule': schedule_ns,
        'args': args or {},
        'config': {},
    }
    if event is not None:
        context['event'] = event
    return context


def _run_impl(spec: Dict[str, Any], context: Dict[str, Any],
              fields_key: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """执行 impl.steps + impl.return / impl.payload。"""
    impl = spec.get('impl') or {}
    errors: List[str] = []
    values: Dict[str, Any] = {}

    for step in impl.get('steps') or []:
        if not isinstance(step, dict):
            continue
        name = str(step.get('let') or '').strip()
        expr = str(step.get('expr') or '').strip()
        if not name or not expr:
            continue
        try:
            values[name] = msp_expr.evaluate(expr, {**context, **values})
        except msp_expr.ExprError as exc:
            errors.append(f'步骤 {name}：{exc}')
            return None, errors
        except Exception as exc:  # noqa: BLE001
            errors.append(f'步骤 {name} 执行失败：{exc}')
            return None, errors

    returns = impl.get('return') or {}
    raw: Dict[str, Any] = {}
    for key, expr in returns.items():
        text = str(expr or '').strip()
        try:
            raw[key] = msp_expr.evaluate(text, {**context, **values})
        except msp_expr.ExprError as exc:
            errors.append(f'字段 {key}：{exc}')
        except Exception as exc:  # noqa: BLE001
            errors.append(f'字段 {key} 执行失败：{exc}')
    if errors:
        return None, errors

    assembled, assembly_errors = assemble_output(spec.get(fields_key) or [], raw)
    if assembly_errors:
        return None, assembly_errors
    return assembled, []


# ==================== 对外入口 ====================

def run_tool(spec: Dict[str, Any], raw_args: Dict[str, Any],
             schedule_data: Any, debug_config: Any = None) -> Dict[str, Any]:
    """执行一个用户定义的工具，返回 {status, ...}。"""
    try:
        fields = spec.get('inputs') or []
        args, arg_errors = coerce_args(fields, raw_args or {})
        if arg_errors:
            return {'status': 'err', 'message': '；'.join(arg_errors)}
        context = build_context(schedule_data, debug_config, args=args)
        result, errors = _run_impl(spec, context, 'output')
        if result is None:
            return {'status': 'err', 'message': '；'.join(errors)}
        payload = {'status': 'ok'}
        payload.update(result)
        return payload
    except Exception as exc:  # noqa: BLE001
        return {'status': 'err', 'message': f'执行失败：{exc}'}


def run_signal(spec: Dict[str, Any], event: Dict[str, Any],
               schedule_data: Any, debug_config: Any = None) -> Dict[str, Any]:
    """执行一个用户定义的信号，返回要广播的载荷（带 status 便于排错）。"""
    try:
        context = build_context(schedule_data, debug_config, event=event or {})
        result, errors = _run_impl(spec, context, 'payload')
        if result is None:
            return {'status': 'err', 'message': '；'.join(errors)}
        payload = {'status': 'ok'}
        payload.update(result)
        return payload
    except Exception as exc:  # noqa: BLE001
        return {'status': 'err', 'message': f'执行失败：{exc}'}


def validate_spec(spec: Dict[str, Any], kind: str) -> List[str]:
    """保存前的静态校验：名称、字段、表达式语法。"""
    errors: List[str] = []
    name = str(spec.get('name') or '')
    if not name:
        errors.append('名称不能为空')
    elif not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$', name):
        errors.append('名称只能用小写字母、数字、点、下划线或短横线')

    impl = spec.get('impl') or {}
    if not isinstance(impl, dict):
        errors.append('impl 必须是对象')
        return errors
    steps = impl.get('steps') or []
    if not isinstance(steps, list):
        errors.append('steps 必须是数组')
    for index, step in enumerate(steps if isinstance(steps, list) else [], start=1):
        if not isinstance(step, dict):
            continue
        problem = msp_expr.compile_check(str(step.get('expr') or ''))
        if problem:
            errors.append(f'步骤 {index}：{problem}')
    returns = impl.get('return') or {}
    if not isinstance(returns, dict):
        errors.append('return 必须是对象')
    for key, expr in (returns.items() if isinstance(returns, dict) else []):
        problem = msp_expr.compile_check(str(expr or ''))
        if problem:
            errors.append(f'字段 {key}：{problem}')
    if kind == 'signal':
        trigger = spec.get('trigger') or {}
        ttype = str(trigger.get('type') or '')
        if ttype not in ('at_time', 'class_start', 'class_end',
                         'lesson_start', 'lesson_end', 'lesson_before', 'day_start'):
            errors.append(f'未知的触发类型：{ttype or "(空)"}')
        elif ttype in ('at_time', 'day_start') and parse_clock(trigger.get('time')) is None:
            errors.append('触发时间要写成 HH:MM')
        elif ttype == 'lesson_before':
            minutes = trigger.get('minutes')
            if not isinstance(minutes, int) or minutes <= 0:
                errors.append('课前提醒需要设置提前分钟数')
    return errors