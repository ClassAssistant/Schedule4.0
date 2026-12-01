"""MSP 对外清单：用户可以自己增删改「信号」和「功能（工具）」。

存放：`Config/msp/catalog.json`

    {
      "tools": [
        {"name": "get-lesson-state", "desc": "...", "params": "...",
         "returns": "...", "enabled": true, "builtin": true}
      ],
      "signals": [
        {"name": "schedule.class.start", "desc": "...", "payload": "...",
         "trigger": "", "builtin": true}
      ]
    }

- `builtin: true` 的是代码里实现好的（3 个工具 + 2 个上下课信号），改不了名字，但能改说明、能停用；
- 用户新增的都是 `builtin: false`：
  · 工具：会注册成占位工具，调用时返回「尚未实现」，让对端能看见但不会假装成功；
  · 信号：`trigger` 填 `HH:MM` 的话，到点会自动 publish（路径 `schedule.event.<name>`）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR: Path = Path(__file__).resolve().parent
CATALOG_PATH: Path = BASE_DIR / 'Config' / 'msp' / 'catalog.json'

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$')
TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')


def default_catalog() -> Dict[str, List[Dict[str, Any]]]:
    """内置 3 个工具 + 2 个信号（与 msp_bridge 里的注册保持一致）。"""
    return {
        'tools': [
            {'name': 'get-lesson-state', 'desc': '查询当前实时上课状态',
             'params': '无参数',
             'returns': 'status / isInClass / isBreak / currentPeriod / currentSubject / '
                        'currentStartTime / currentEndTime / remainingTime / nextPeriod / '
                        'nextSubject / nextStartTime',
             'enabled': True, 'builtin': True},
            {'name': 'get-today-schedule', 'desc': '获取当天或指定星期的完整课表',
             'params': 'day：星期名称（Monday~Sunday），留空取当天',
             'returns': 'status / day / lessons[] / dividerIndices / totalPeriods',
             'enabled': True, 'builtin': True},
            {'name': 'swap-course', 'desc': '临时换课（写入换课记录，当天生效）',
             'params': 'day_name / lesson_key / old_subject / new_subject / swap_date',
             'returns': 'status / swap_date',
             'enabled': True, 'builtin': True},
        ],
        'signals': [
            {'name': 'schedule.class.start', 'desc': '上课事件（非上课 → 上课时发布一次）',
             'payload': 'event / period / subject / startTime / endTime',
             'trigger': '', 'builtin': True},
            {'name': 'schedule.class.end', 'desc': '下课事件（进入课间时发布一次）',
             'payload': 'event / nextPeriod / nextSubject / nextStartTime / leftTime',
             'trigger': '', 'builtin': True},
        ],
    }


def _normalize(doc: Any) -> Dict[str, List[Dict[str, Any]]]:
    base = default_catalog()
    if not isinstance(doc, dict):
        return base

    def fix_items(raw, defaults, kind):
        out: List[Dict[str, Any]] = []
        seen = set()
        builtin_names = {d['name'] for d in defaults}
        # 先放内置项（保留用户改过的说明 / 启停）
        raw_list = raw if isinstance(raw, list) else []
        by_name = {str(x.get('name')): x for x in raw_list if isinstance(x, dict)}
        for spec in defaults:
            item = dict(spec)
            user = by_name.get(spec['name'])
            if user:
                item['desc'] = str(user.get('desc') or item['desc'])
                if kind == 'tool':
                    item['params'] = str(user.get('params') or item['params'])
                    item['returns'] = str(user.get('returns') or item['returns'])
                else:
                    item['payload'] = str(user.get('payload') or item['payload'])
                item['enabled'] = bool(user.get('enabled', True))
            out.append(item)
            seen.add(spec['name'])
        # 再加用户自定义项
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            if not name or name in seen or name in builtin_names:
                continue
            if not NAME_RE.match(name):
                continue
            entry = {
                'name': name,
                'desc': str(item.get('desc') or ''),
                'builtin': False,
                'enabled': bool(item.get('enabled', True)),
            }
            if kind == 'tool':
                entry['params'] = str(item.get('params') or '')
                entry['returns'] = str(item.get('returns') or '')
            else:
                entry['payload'] = str(item.get('payload') or '')
                entry['trigger'] = str(item.get('trigger') or '')
            out.append(entry)
            seen.add(name)
        return out

    return {
        'tools': fix_items(doc.get('tools'), base['tools'], 'tool'),
        'signals': fix_items(doc.get('signals'), base['signals'], 'signal'),
    }


def load_catalog() -> Dict[str, List[Dict[str, Any]]]:
    """读清单；文件不存在或坏掉时返回默认值（并补写一份）。"""
    try:
        raw = json.loads(CATALOG_PATH.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        doc = default_catalog()
        save_catalog(doc)
        return doc
    doc = _normalize(raw)
    return doc


def save_catalog(doc: Dict[str, List[Dict[str, Any]]]) -> bool:
    try:
        CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CATALOG_PATH.write_text(
            json.dumps(_normalize(doc), ensure_ascii=False, indent=4) + '\n',
            encoding='utf-8')
        return True
    except OSError:
        return False


def enabled_tools(doc: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [t for t in doc.get('tools', []) if t.get('enabled', True)]


def enabled_signals(doc: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [s for s in doc.get('signals', []) if s.get('enabled', True)]


def next_event_path(name: str) -> str:
    """自定义信号的发布路径：schedule.event.<name>（已经是路径就原样用）。"""
    return name if name.startswith('schedule.') else f'schedule.event.{name}'


def valid_trigger(text: str) -> bool:
    return bool(TIME_RE.match(str(text or '').strip()))
