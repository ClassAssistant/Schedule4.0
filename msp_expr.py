"""受限表达式引擎（MSP 自定义工具/信号的实现语言）。

语法（v1）：
    字面量      1  1.5  "语文"  true  false  null  [1, 2]
    取值        args.day   hit.subject   lessons[0]   a?.b
    运算        + - * / %   == != > >= < <=   && || !   条件 ? a : b   a ?? b
    函数        filter(lessons, l => l.subject == "语文")
    分组        ( ... )

安全：
    · 只允许白名单函数；
    · 只能读传入的上下文，不能赋值、不能循环、不能 import；
    · 每求值一个节点记一步，超过步数上限抛 ExprError（防挂死）。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_STEPS = 20000

_TOKEN_RE = re.compile(r'''
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>\?\?|\?\.|=>|==|!=|>=|<=|&&|\|\||[-+*/%<>!?:.,()\[\]{}])
''', re.VERBOSE)

_KEYWORDS = {'true': True, 'false': False, 'null': None, 'none': None}


class ExprError(Exception):
    """表达式语法或运行时错误（消息直接给用户看）。"""


# ==================== 词法 ====================

def tokenize(text: str) -> List[Tuple[str, Any]]:
    tokens: List[Tuple[str, Any]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if not match:
            raise ExprError(f'无法识别的字符：{text[pos]!r}（位置 {pos}）')
        pos = match.end()
        kind = match.lastgroup
        if kind == 'ws':
            continue
        raw = match.group()
        if kind == 'number':
            tokens.append(('number', float(raw) if '.' in raw else int(raw)))
        elif kind == 'string':
            body = raw[1:-1]
            body = body.replace('\\"', '"').replace("\\'", "'").replace('\\\\', '\\')
            tokens.append(('string', body))
        elif kind == 'ident':
            tokens.append(('ident', raw))
        else:
            tokens.append(('op', raw))
    tokens.append(('eof', None))
    return tokens


# ==================== 语法（Pratt） ====================

# 优先级：数字越大结合越紧
_BINARY = {
    '??': 1,
    '||': 2,
    '&&': 3,
    '==': 4, '!=': 4,
    '>': 5, '>=': 5, '<': 5, '<=': 5,
    '+': 6, '-': 6,
    '*': 7, '/': 7, '%': 7,
}


class Parser:
    def __init__(self, tokens: List[Tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Tuple[str, Any]:
        return self.tokens[self.pos]

    def next(self) -> Tuple[str, Any]:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def expect(self, op: str) -> None:
        kind, value = self.next()
        if kind != 'op' or value != op:
            raise ExprError(f'这里需要 {op!r}，实际是 {value!r}')

    def parse(self) -> Any:
        node = self.expression(0)
        kind, value = self.peek()
        if kind != 'eof':
            raise ExprError(f'多余的符号：{value!r}')
        return node

    def expression(self, min_bp: int) -> Any:
        left = self.unary()
        while True:
            kind, value = self.peek()
            if kind != 'op' or value not in _BINARY:
                break
            bp = _BINARY[value]
            if bp < min_bp:
                break
            self.next()
            right = self.expression(bp + 1)
            left = ('bin', value, left, right)
        # 三元运算优先级最低（右结合）
        if min_bp == 0:
            kind, value = self.peek()
            if kind == 'op' and value == '?':
                self.next()
                then = self.expression(0)
                self.expect(':')
                other = self.expression(0)
                left = ('cond', left, then, other)
        return left

    def unary(self) -> Any:
        kind, value = self.peek()
        if kind == 'op' and value in ('!', '-'):
            self.next()
            operand = self.unary()
            return ('unary', value, operand)
        return self.postfix(self.primary())

    def primary(self) -> Any:
        kind, value = self.next()
        if kind == 'number' or kind == 'string':
            return ('lit', value)
        if kind == 'ident':
            lower = value.lower()
            if lower in _KEYWORDS:
                return ('lit', _KEYWORDS[lower])
            # lambda: x => expr
            nkind, nvalue = self.peek()
            if nkind == 'op' and nvalue == '=>':
                self.next()
                body = self.expression(0)
                return ('lambda', value, body)
            return ('name', value)
        if kind == 'op' and value == '(':
            node = self.expression(0)
            self.expect(')')
            return node
        if kind == 'op' and value == '[':
            items: List[Any] = []
            if self.peek() != ('op', ']'):
                items.append(self.expression(0))
                while self.peek() == ('op', ','):
                    self.next()
                    items.append(self.expression(0))
            self.expect(']')
            return ('array', items)
        raise ExprError(f'无法解析的符号：{value!r}')

    def postfix(self, node: Any) -> Any:
        while True:
            kind, value = self.peek()
            if kind != 'op':
                return node
            if value == '.':
                self.next()
                nkind, nvalue = self.next()
                if nkind != 'ident':
                    raise ExprError('点号后面应该是字段名')
                if self.peek() == ('op', '('):
                    args = self.arguments()
                    node = ('call', ('attr', node, nvalue), args)
                else:
                    node = ('attr', node, nvalue)
            elif value == '?.':
                self.next()
                nkind, nvalue = self.next()
                if nkind != 'ident':
                    raise ExprError('?. 后面应该是字段名')
                if self.peek() == ('op', '('):
                    args = self.arguments()
                    node = ('call', ('attr_opt', node, nvalue), args)
                else:
                    node = ('attr_opt', node, nvalue)
            elif value == '(':
                args = self.arguments()
                node = ('call', node, args)
            elif value == '[':
                self.next()
                index = self.expression(0)
                self.expect(']')
                node = ('index', node, index)
            else:
                return node

    def arguments(self) -> List[Any]:
        self.expect('(')
        args: List[Any] = []
        if self.peek() != ('op', ')'):
            args.append(self.expression(0))
            while self.peek() == ('op', ','):
                self.next()
                args.append(self.expression(0))
        self.expect(')')
        return args


def parse(text: str) -> Any:
    if not str(text or '').strip():
        raise ExprError('表达式为空')
    return Parser(tokenize(str(text))).parse()


# ==================== 求值 ====================

class _Opaque:
    """未知字段的占位：取子字段仍返回占位，参与运算时报错。"""

    def __repr__(self) -> str:  # pragma: no cover
        return '<缺失>'


MISSING = _Opaque()


class Evaluator:
    def __init__(self, context: Dict[str, Any],
                 functions: Dict[str, Callable[..., Any]]) -> None:
        self.context = context
        self.functions = functions
        self.steps = 0

    def tick(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise ExprError('表达式执行步数超出上限（可能有死循环）')

    def run(self, node: Any, scope: Optional[Dict[str, Any]] = None) -> Any:
        scope = scope or {}
        return self.eval(node, scope)

    def eval(self, node: Any, scope: Dict[str, Any]) -> Any:
        self.tick()
        kind = node[0]

        if kind == 'lit':
            return node[1]
        if kind == 'array':
            return [self.eval(item, scope) for item in node[1]]
        if kind == 'name':
            name = node[1]
            if name in scope:
                return scope[name]
            if name in self.context:
                return self.context[name]
            raise ExprError(f'未知的名字：{name}')
        if kind == 'attr':
            base = self.eval(node[1], scope)
            return self.attribute(base, node[2])
        if kind == 'attr_opt':
            base = self.eval(node[1], scope)
            if base is None or base is MISSING:
                return None
            return self.attribute(base, node[2])
        if kind == 'index':
            base = self.eval(node[1], scope)
            index = self.eval(node[2], scope)
            return self.index(base, index)
        if kind == 'unary':
            value = self.eval(node[2], scope)
            if node[1] == '!':
                return not _truthy(value)
            return -_number(value)
        if kind == 'cond':
            return (self.eval(node[2], scope) if _truthy(self.eval(node[1], scope))
                    else self.eval(node[3], scope))
        if kind == 'bin':
            return self.binary(node[1], node[2], node[3], scope)
        if kind == 'lambda':
            params = [node[1]]
            body = node[2]
            return ('__lambda__', params, body, scope)
        if kind == 'call':
            return self.call(node, scope)
        raise ExprError(f'未知的表达式节点：{kind}')

    # ---- 属性 / 下标 ----

    def attribute(self, base: Any, name: str) -> Any:
        if base is None or base is MISSING:
            return MISSING
        if isinstance(base, dict):
            return base.get(name, MISSING)
        if name.startswith('_'):
            raise ExprError(f'不允许访问私有字段：{name}')
        if isinstance(base, (str, list, tuple)):
            raise ExprError(f'{type(base).__name__} 没有字段 {name}')
        try:
            return getattr(base, name)
        except AttributeError:
            return MISSING

    def index(self, base: Any, index: Any) -> Any:
        if base is None or base is MISSING:
            return MISSING
        try:
            if isinstance(base, dict):
                return base.get(index, MISSING)
            return base[int(index)]
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            raise ExprError(f'下标访问失败：{base!r}[{index!r}]') from exc

    # ---- 运算 ----

    def binary(self, op: str, left_node: Any, right_node: Any,
               scope: Dict[str, Any]) -> Any:
        if op == '&&':
            left = self.eval(left_node, scope)
            return self.eval(right_node, scope) if _truthy(left) else False
        if op == '||':
            left = self.eval(left_node, scope)
            return left if _truthy(left) else self.eval(right_node, scope)
        if op == '??':
            left = self.eval(left_node, scope)
            return left if left is not None and left is not MISSING else self.eval(
                right_node, scope)

        left = self.eval(left_node, scope)
        right = self.eval(right_node, scope)
        if left is MISSING:
            left = None
        if right is MISSING:
            right = None

        if op == '==':
            return left == right
        if op == '!=':
            return left != right

        if op in ('+', '-', '*', '/', '%'):
            if op == '+' and isinstance(left, str) or isinstance(right, str):
                return f'{"" if left is None else left}{"" if right is None else right}'
            a = _number(left)
            b = _number(right)
            if op == '+':
                return a + b
            if op == '-':
                return a - b
            if op == '*':
                return a * b
            if op == '/':
                if b == 0:
                    raise ExprError('除数为 0')
                return a / b
            if b == 0:
                raise ExprError('取余的除数为 0')
            return a % b

        if op in ('>', '>=', '<', '<='):
            a, b = _comparable(left), _comparable(right)
            return {'>': a > b, '>=': a >= b, '<': a < b, '<=': a <= b}[op]

        raise ExprError(f'未知运算符：{op}')

    # ---- 函数调用 ----

    def call(self, node: Any, scope: Dict[str, Any]) -> Any:
        target = node[1]
        args = node[2]
        if target[0] in ('attr', 'attr_opt'):
            name = target[2]
            holder = self.eval(target[1], scope)
            if holder is MISSING or holder is None:
                return MISSING
            # 只有当 holder 是命名空间且函数存在时才允许，防止任意方法调用
            if isinstance(holder, dict) and callable(holder.get(name)):
                return holder[name](*[self.eval(a, scope) for a in args])
            raise ExprError(f'{name} 不是可调用的函数')
        if target[0] != 'name':
            raise ExprError('只能调用白名单里的函数')

        name = target[1]
        func = self.functions.get(name)
        if func is None:
            raise ExprError(f'未知函数：{name}')

        # lambda 参数需要延迟求值（集合函数自己决定怎么调用）
        if name in _LAMBDA_FUNCS:
            return func(self, args, scope)
        values = [self.eval(arg, scope) for arg in args]
        try:
            return func(*values)
        except ExprError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ExprError(f'函数 {name} 执行失败：{exc}') from exc

    # ---- 供集合函数调用 ----

    def call_lambda(self, node: Any, scope: Dict[str, Any], value: Any) -> Any:
        # 传进来的是 lambda 的语法节点，先求值成闭包
        if isinstance(node, tuple) and node and node[0] == 'lambda':
            node = self.eval(node, scope)
        if not (isinstance(node, tuple) and node and node[0] == '__lambda__'):
            return self.eval(node, scope)
        _tag, params, body, closure = node
        inner = dict(closure)
        inner[params[0]] = value
        return self.eval(body, inner)


def _truthy(value: Any) -> bool:
    if value is MISSING or value is None:
        return False
    if isinstance(value, (list, tuple, dict, str)):
        return len(value) > 0
    return bool(value)


def _number(value: Any) -> float:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value) if '.' in value else int(value)
        except ValueError as exc:
            raise ExprError(f'不是数字：{value!r}') from exc
    if value is None or value is MISSING:
        return 0
    raise ExprError(f'不是数字：{value!r}')


def _comparable(value: Any) -> Any:
    if isinstance(value, (int, float)):
        return value
    return str(value)


# ==================== 集合函数（需要 lambda） ====================

def _fn_filter(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope)
    if items is MISSING or items is None:
        return []
    cond = args[1] if len(args) > 1 else None
    return [item for item in items
            if cond is None or _truthy(ev.call_lambda(cond, scope, item))]


def _fn_map(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope)
    if items is MISSING or items is None:
        return []
    body = args[1]
    return [ev.call_lambda(body, scope, item) for item in items]


def _fn_sort_by(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope)
    if items is MISSING or items is None:
        return []
    body = args[1]
    return sorted(items, key=lambda item: _comparable(ev.call_lambda(body, scope, item)))


def _fn_sum(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope)
    if items is MISSING or items is None:
        return 0
    if len(args) > 1:
        total = 0
        for item in items:
            total += _number(ev.call_lambda(args[1], scope, item))
        return total
    return sum(_number(item) for item in items)


def _fn_index_where(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope)
    if items is MISSING or items is None:
        return -1
    for i, item in enumerate(items):
        if _truthy(ev.call_lambda(args[1], scope, item)):
            return i
    return -1


_LAMBDA_FUNCS = {'filter', 'map', 'sortBy', 'sum', 'indexWhere', 'any', 'all'}


def _fn_any(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope) or []
    return any(_truthy(ev.call_lambda(args[1], scope, item)) for item in items)


def _fn_all(ev: Evaluator, args: List[Any], scope: Dict[str, Any]) -> Any:
    items = ev.eval(args[0], scope) or []
    return all(_truthy(ev.call_lambda(args[1], scope, item)) for item in items)


# ==================== 普通函数 ====================

def _fn_len(value: Any) -> Any:
    if value is MISSING or value is None:
        return 0
    return len(value)


def _fn_count(value: Any) -> Any:
    return _fn_len(value)


def _fn_first(value: Any) -> Any:
    if not value:
        return None
    return value[0]


def _fn_last(value: Any) -> Any:
    if not value:
        return None
    return value[-1]


def _fn_round(value: Any, digits: Any = 0) -> Any:
    return round(_number(value), int(digits))


def _fn_upper(value: Any) -> str:
    return str(value or '').upper()


def _fn_lower(value: Any) -> str:
    return str(value or '').lower()


def _fn_coalesce(*values: Any) -> Any:
    for value in values:
        if value is not None and value is not MISSING and value != '':
            return value
    return values[-1] if values else None


def _fn_minutes_between(start: Any, end: Any) -> Any:
    from datetime import datetime, time as dtime

    def to_delta(value: Any) -> Any:
        if isinstance(value, dtime):
            return value.hour * 60 + value.minute + value.second / 60
        text = str(value or '').strip()
        if re.match(r'^\d{1,2}:\d{2}(:\d{2})?$', text):
            parts = [int(x) for x in text.split(':')]
            return parts[0] * 60 + parts[1] + (parts[2] / 60 if len(parts) > 2 else 0)
        try:
            return datetime.fromisoformat(text).hour * 60 + datetime.fromisoformat(
                text).minute
        except ValueError as exc:
            raise ExprError(f'无法解析时间：{value!r}') from exc

    return int(round(to_delta(end) - to_delta(start)))


def _fn_fmt(value: Any, pattern: Any = 'HH:mm') -> str:
    from datetime import date, datetime, time as dtime

    if isinstance(value, (datetime, dtime, date)):
        fmt = str(pattern).replace('HH', '%H').replace('mm', '%M').replace('ss', '%S')
        try:
            return value.strftime(fmt)
        except ValueError:
            return str(value)
    return str(value if value is not None and value is not MISSING else '')


def _fn_add_days(value: Any, days: Any) -> str:
    from datetime import date, timedelta

    if isinstance(value, str):
        try:
            base = date.fromisoformat(value)
        except ValueError:
            base = date.today()
    elif isinstance(value, date):
        base = value
    else:
        base = date.today()
    return (base + timedelta(days=int(days))).isoformat()


def _fn_parse_time(value: Any) -> Any:
    from msp_types import parse_time
    return parse_time(str(value))


def _fn_int(value: Any) -> int:
    return int(_number(value))


def _fn_str(value: Any) -> str:
    return '' if value is None or value is MISSING else str(value)


def _fn_contains(haystack: Any, needle: Any) -> bool:
    if haystack is None or haystack is MISSING:
        return False
    if isinstance(haystack, str):
        return str(needle) in haystack
    try:
        return needle in haystack
    except TypeError:
        return False


DEFAULT_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    'len': _fn_len,
    'count': _fn_count,
    'first': _fn_first,
    'last': _fn_last,
    'round': _fn_round,
    'upper': _fn_upper,
    'lower': _fn_lower,
    'coalesce': _fn_coalesce,
    'minutesBetween': _fn_minutes_between,
    'fmt': _fn_fmt,
    'addDays': _fn_add_days,
    'parseTime': _fn_parse_time,
    'int': _fn_int,
    'str': _fn_str,
    'contains': _fn_contains,
    'filter': _fn_filter,
    'map': _fn_map,
    'sortBy': _fn_sort_by,
    'sum': _fn_sum,
    'indexWhere': _fn_index_where,
    'any': _fn_any,
    'all': _fn_all,
}

FUNCTION_NAMES = sorted(DEFAULT_FUNCTIONS)


def evaluate(text: str, context: Dict[str, Any],
             functions: Optional[Dict[str, Callable[..., Any]]] = None) -> Any:
    """编译并执行一段表达式，返回结果。"""
    ast = parse(text)
    evaluator = Evaluator(context, functions or DEFAULT_FUNCTIONS)
    return evaluator.run(ast)


def compile_check(text: str) -> Optional[str]:
    """只做语法与函数名检查，返回错误信息（None 表示通过）。"""
    try:
        ast = parse(text)
    except ExprError as exc:
        return str(exc)
    names = set()

    def walk(node: Any) -> None:
        if not isinstance(node, tuple) or not node:
            return
        if node[0] == 'call':
            target = node[1]
            if target[0] == 'name':
                names.add(target[1])
            else:
                walk(target)
            for arg in node[2]:
                walk(arg)
            return
        for child in node[1:]:
            if isinstance(child, tuple):
                walk(child)
            elif isinstance(child, list):
                for item in child:
                    walk(item)

    walk(ast)
    unknown = sorted(n for n in names if n not in DEFAULT_FUNCTIONS)
    if unknown:
        return f'未知函数：{", ".join(unknown)}'
    return None
