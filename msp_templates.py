"""MSP 模板：用户只选模板 + 点几个下拉，就能造出一个工具或信号。

模板 = 预置好的 spec 生成器。用户看不到表达式，填完参数后直接变成
catalog 里的标准条目（kind=declarative），由引擎执行。

每个模板：
    id            唯一标识
    kind          'tool' / 'signal'
    title         卡片上显示的名字
    desc          一句话说明
    params        参数表（每个参数是一个下拉/数字/文本，带默认值）
    default_name  生成的条目名（撞名时自动加后缀）
    build(params) 返回完整 spec
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

DAY_VALUES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday',
              'Friday', 'Saturday', 'Sunday']
DAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']


def _week_minutes_expr(subject: str) -> str:
    """统计一周某科目总分钟的表达式。"""
    days = ', '.join('"' + d + '"' for d in DAY_VALUES)
    return (f'sum(map([{days}], d => sum(filter(schedule.lessons(d), '
            f'l => l.subject == "{subject}"), l => l.minutes)))')


def _week_expr(subject: str) -> str:
    """统计一周某科目节数的表达式。"""
    days = ', '.join(f'"{d}"' for d in DAY_VALUES)
    return (f'sum(map([{days}], d => count(filter(schedule.lessons(d), '
            f'l => l.subject == "{subject}"))))')


# ==================== 信号模板 ====================

def _build_before_class(params: Dict[str, Any]) -> Dict[str, Any]:
    minutes = int(params.get('minutes') or 5)
    period = int(params.get('period') or 0)
    where = '每节课' if period == 0 else f'第 {period} 节'
    spec: Dict[str, Any] = {
        'name': f'before-class-{minutes}m' if period == 0 else f'before-class-{period}-{minutes}m',
        'kind': 'declarative',
        'enabled': True,
        'desc': f'{where}开始前 {minutes} 分钟提醒',
        'trigger': {'type': 'lesson_before', 'minutes': minutes, 'period': period},
        'payload': [
            {'name': 'subject', 'type': 'string', 'desc': '即将开始的科目'},
            {'name': 'startTime', 'type': 'time', 'desc': '开始时间'},
            {'name': 'minutesLeft', 'type': 'int', 'desc': '还有几分钟'},
            {'name': 'period', 'type': 'int', 'desc': '第几节'},
        ],
        'impl': {
            'return': {
                'subject': 'event.lesson?.subject ?? ""',
                'startTime': 'event.lesson?.start ?? ""',
                'minutesLeft': 'event.minutes ?? 0',
                'period': 'event.lesson?.period ?? 0',
            },
        },
    }
    return spec


def _build_at_time(params: Dict[str, Any]) -> Dict[str, Any]:
    clock = str(params.get('time') or '10:15')
    title = str(params.get('title') or '提醒')
    return {
        'name': 'reminder-' + clock.replace(':', ''),
        'kind': 'declarative',
        'enabled': True,
        'desc': f'每天 {clock} 广播「{title}」',
        'trigger': {'type': 'at_time', 'time': clock},
        'payload': [
            {'name': 'title', 'type': 'string', 'desc': '提示标题'},
            {'name': 'time', 'type': 'time', 'desc': '触发时间'},
            {'name': 'state', 'type': 'string', 'desc': '当时的状态'},
        ],
        'impl': {
            'return': {
                'title': f'"{title}"',
                'time': 'schedule.now.time',
                'state': 'schedule.state',
            },
        },
    }


# ==================== 工具模板 ====================

def _build_next_class(params: Dict[str, Any]) -> Dict[str, Any]:
    offset = int(params.get('offset') or 1)
    return {
        'name': f'next-class-{offset}' if offset > 1 else 'next-class',
        'kind': 'declarative',
        'enabled': True,
        'desc': f'查询下{"" if offset == 1 else " " + str(offset)}节' if offset > 1 else '查询下一节课',
        'inputs': [],
        'output': [
            {'name': 'subject', 'type': 'string', 'desc': '科目'},
            {'name': 'startTime', 'type': 'time', 'desc': '开始时间'},
            {'name': 'leftMinutes', 'type': 'int', 'desc': '还有几分钟'},
            {'name': 'period', 'type': 'int', 'desc': '第几节'},
        ],
        'impl': {
            'steps': [{'let': 'hit', 'expr': f'schedule.next({offset})'}],
            'return': {
                'subject': 'hit?.subject ?? ""',
                'startTime': 'hit?.start ?? ""',
                'leftMinutes': 'hit == null ? -1 : minutesBetween(schedule.now.time, hit.start)',
                'period': 'hit?.period ?? 0',
            },
        },
    }


def _build_remaining_today(params: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'name': 'remaining-today',
        'kind': 'declarative',
        'enabled': True,
        'desc': '今天还剩几节课、共多少分钟',
        'inputs': [],
        'output': [
            {'name': 'count', 'type': 'int', 'desc': '剩余节数'},
            {'name': 'minutes', 'type': 'int', 'desc': '剩余总分钟'},
            {'name': 'lastEndTime', 'type': 'time', 'desc': '最后一节结束时间'},
        ],
        'impl': {
            'steps': [
                {'let': 'left', 'expr': 'filter(schedule.lessons(), l => !l.is_done)'},
            ],
            'return': {
                'count': 'count(left)',
                'minutes': 'sum(left, l => l.minutes)',
                'lastEndTime': 'last(left)?.end ?? ""',
            },
        },
    }


def _build_day_schedule(params: Dict[str, Any]) -> Dict[str, Any]:
    day = str(params.get('day') or '')
    return {
        'name': 'schedule-of-day',
        'kind': 'declarative',
        'enabled': True,
        'desc': '查询某一天的完整课表',
        'inputs': [
            {'name': 'day', 'type': 'enum', 'required': False, 'default': day,
             'values': DAY_VALUES, 'labels': DAY_LABELS,
             'desc': '星期，留空表示今天'},
        ],
        'output': [
            {'name': 'day', 'type': 'string', 'desc': '实际查询的星期'},
            {'name': 'lessons', 'type': 'list', 'desc': '课时列表'},
            {'name': 'total', 'type': 'int', 'desc': '总节数'},
        ],
        'impl': {
            'steps': [
                {'let': 'ls', 'expr': 'schedule.lessons(args.day)'},
            ],
            'return': {
                'day': 'schedule.dayOf(args.day)',
                'lessons': 'ls',
                'total': 'count(ls)',
            },
        },
    }


def _build_subject_week(params: Dict[str, Any]) -> Dict[str, Any]:
    subject = str(params.get('subject') or '')
    return {
        'name': 'subject-week',
        'kind': 'declarative',
        'enabled': True,
        'desc': f'统计本周「{subject}」的节数与总时长',
        'inputs': [],
        'output': [
            {'name': 'count', 'type': 'int', 'desc': '本周节数'},
            {'name': 'minutes', 'type': 'int', 'desc': '本周总分钟'},
        ],
        'impl': {
            'return': {
                'count': _week_expr(subject),
                'minutes': _week_minutes_expr(subject),
            },
        },
    }


def _build_week_parity(params: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'name': 'current-week-parity',
        'kind': 'declarative',
        'enabled': True,
        'desc': '查询当前是单周还是双周',
        'inputs': [],
        'output': [
            {'name': 'odd', 'type': 'bool', 'desc': '是否单周'},
            {'name': 'label', 'type': 'string', 'desc': '单周 / 双周'},
        ],
        'impl': {
            'return': {'odd': 'true', 'label': '"单周"'},
        },
    }


# ==================== 模板清单（按优先级排序）====================

_PERIOD_VALUES = ['0'] + [str(i) for i in range(1, 11)]
_PERIOD_LABELS = ['全部'] + [f'第 {i} 节' for i in range(1, 11)]

TEMPLATES: List[Dict[str, Any]] = [
    {
        'id': 'before-class',
        'kind': 'signal',
        'title': '课前提醒',
        'desc': '某一节课开始前 N 分钟广播',
        'params': [
            {'key': 'minutes', 'label': '提前几分钟', 'type': 'enum',
             'values': ['1', '3', '5', '10'], 'labels': ['1 分钟', '3 分钟', '5 分钟', '10 分钟'],
             'default': '5'},
            {'key': 'period', 'label': '哪节课', 'type': 'enum',
             'values': _PERIOD_VALUES, 'labels': _PERIOD_LABELS, 'default': '0'},
        ],
        'default_name': 'before-class',
        'build': _build_before_class,
    },
    {
        'id': 'next-class',
        'kind': 'tool',
        'title': '下一节课',
        'desc': '返回科目、开始时间、还有几分钟',
        'params': [
            {'key': 'offset', 'label': '往后第几节', 'type': 'enum',
             'values': ['1', '2', '3'], 'labels': ['下一节', '下两节', '下三节'],
             'default': '1'},
        ],
        'default_name': 'next-class',
        'build': _build_next_class,
    },
    {
        'id': 'remaining-today',
        'kind': 'tool',
        'title': '今天还剩几节',
        'desc': '剩余节数、总分钟、最后一节结束时间',
        'params': [],
        'default_name': 'remaining-today',
        'build': _build_remaining_today,
    },
    {
        'id': 'at-time',
        'kind': 'signal',
        'title': '固定时间提醒',
        'desc': '每天到点广播一条消息（眼保健操 / 午休 / 放学…）',
        'params': [
            {'key': 'time', 'label': '时间', 'type': 'time', 'default': '10:15',
             'presets': ['08:00', '10:15', '12:00', '18:00', '22:35']},
            {'key': 'title', 'label': '提示文字', 'type': 'text', 'default': '眼保健操',
             'presets': ['眼保健操', '午休', '放学', '早读', '上课铃']},
        ],
        'default_name': 'reminder',
        'build': _build_at_time,
    },
    {
        'id': 'day-schedule',
        'kind': 'tool',
        'title': '某天课表',
        'desc': '查询指定星期（或今天）的完整课表',
        'params': [
            {'key': 'day', 'label': '默认星期', 'type': 'enum',
             'values': [''] + DAY_VALUES, 'labels': ['今天'] + DAY_LABELS, 'default': ''},
        ],
        'default_name': 'schedule-of-day',
        'build': _build_day_schedule,
    },
    {
        'id': 'subject-week',
        'kind': 'tool',
        'title': '某科目本周节数',
        'desc': '统计一周某科目的节数与总时长',
        'params': [
            {'key': 'subject', 'label': '科目', 'type': 'subject', 'default': ''},
        ],
        'default_name': 'subject-week',
        'build': _build_subject_week,
    },
]


def find_template(template_id: str) -> Optional[Dict[str, Any]]:
    for item in TEMPLATES:
        if item['id'] == template_id:
            return item
    return None


def build(template_id: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """按模板生成 spec；模板不存在返回 None。"""
    template = find_template(template_id)
    if template is None:
        return None
    factory: Callable[[Dict[str, Any]], Dict[str, Any]] = template['build']
    return factory(params)


def default_params(template: Dict[str, Any]) -> Dict[str, Any]:
    return {p['key']: p.get('default', '') for p in template.get('params') or []}


def subject_names(curriculum: Dict[str, Any]) -> List[str]:
    """从课表里收集本学期出现过的科目名（去重、保持出现顺序）。"""
    seen: List[str] = []
    for day in DAY_VALUES:
        for subject in (curriculum.get(day) or {}).values():
            text = str(subject or '').strip()
            if text and text != '-' and text not in seen:
                seen.append(text)
    return seen
