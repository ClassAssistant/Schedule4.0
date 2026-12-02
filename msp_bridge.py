# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════════════╗
║        📡 MSP 桥接层 —— 电子课表接入 MSP 协议网络                         ║
╚══════════════════════════════════════════════════════════════════════════╝

📌 本文件的角色
═══════════════════════════════════════════════════════════════════════════
把课表程序同时作为 MSP 网络里的两个角色：

  ① 功能提供方 —— 对外提供 3 个接口（MSP 里叫「工具」）
       · get-lesson-state      查询实时上课状态
       · get-today-schedule    获取当天/指定星期的完整课表
       · swap-course           临时换课

  ② 信息发出方 —— 对外发布 2 个信号
       · schedule.class.start  上课
       · schedule.class.end    下课

接口与信号的字段定义见 `API文档/schedule_api.md`。

📌 上下课信号的触发时间从哪里来（★ 关键）
═══════════════════════════════════════════════════════════════════════════
**不硬编码任何时间。** 每秒 tick 时都重新读 `schedule_data.timetable_data`，
也就是**程序当前正在使用的那一份时间表**。这份时间表由启动时
`DisplayRulesManager.resolve_for_today()` 按 `Config/Display_Rules.json`
的日期规则挑出来，例如：

    rule_2 → 2026年8月17日到2027年8月17日 → Config/timetable/timetable_4.json
    rule_1 → 每周一                        → Config/timetable/timetable_2.json
    rule_3 → 每年8月23日                   → Config/timetable/timetable_1.json

所以：换一条显示规则、换一份时间表，上下课信号的触发时间**自动跟着变**，
本文件一行都不用改。运行中通过设置页切换时间表（reload_timetable）也立刻生效。

时间比较一律把 "H:MM:SS" / "HH:MM:SS" 解析成 time 对象再比 ——
时间表里两种写法都有（如 timetable_4.json 的 lesson_1 是 "7:00:00"），
直接用字符串比较会得出错误结果。

📌 MSP SDK 是可选依赖
═══════════════════════════════════════════════════════════════════════════
未安装 `msp` 时本模块**静默降级**：课表所有功能不受影响，只是不接入 MSP 网络。
事件系统的规则也由这里统一广播（schedule.event.*）。

📌 线程模型（★ 容易踩坑）
═══════════════════════════════════════════════════════════════════════════
· 本模块 3 个工具函数**由 MSP 在后台线程里调用**（每次调用新起一个线程），
  所以工具内部**绝对不能直接碰 Qt 控件**。
· `swap-course` 需要刷新界面时，通过 `_UiRelay` 这个 Qt 信号投递回主线程执行。
· `_on_time_tick` 是 Qt 信号槽，运行在**主线程**，在里面调 `node.publish()` 是安全的。
"""
import sys
import json
import time
import logging
import re
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

logger: logging.Logger = logging.getLogger('msp_bridge')

# ================================================================
#  ★ MSP SDK 可选导入 —— 未安装时静默降级 ★
# ================================================================
try:
    from msp import MSPNode, Preset  # type: ignore
    _HAS_MSP: bool = True
    logger.info("MSP SDK 已加载，桥接功能可用")
except ImportError:
    MSPNode = None  # type: ignore
    Preset = None  # type: ignore
    _HAS_MSP = False
    logger.warning("MSP SDK 未安装，桥接功能不可用（课表系统正常运行）")


# ================================================================
#  常量
# ================================================================
VALID_WEEKS: Tuple[str, ...] = (
    'Monday', 'Tuesday', 'Wednesday', 'Thursday',
    'Friday', 'Saturday', 'Sunday',
)

#: 临时换课记录格式：lesson_N
_LESSON_KEY_RE = re.compile(r'^lesson_\d+$')
#: 日期格式：YYYY-MM-DD
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


# ================================================================
#  UI 中继 —— 把「刷新界面」这件事从工作线程投递回主线程
# ================================================================
class _UiRelay(QObject):
    """跨线程 UI 中继。

    MSP 的工具函数在后台线程执行，直接调用 `main_window.set_display_week()`
    属于跨线程操作 Qt 控件，会导致崩溃或未定义行为。
    这里用 Qt 信号（自动队列连接）把请求投递回主线程。
    """

    #: (day_name, lesson_key, new_subject) —— 请求把换课立即应用到界面
    apply_swap = Signal(str, str, str)


# ================================================================
#  运行设置（Config/msp.json）与节点注册目录
# ================================================================
def _now_datetime(debug_config: Any = None) -> datetime:
    """当前时间（支持 DebugConfig 模拟时间）。"""
    if debug_config is not None:
        try:
            value = debug_config.get_current_datetime()
            if isinstance(value, datetime):
                return value
        except Exception:  # noqa: BLE001
            pass
    return datetime.now()


def _read_declaration() -> Optional[Dict[str, Any]]:
    """读取本节点写在注册目录里的声明文件（MSP 退出时会删，所以我们自己读）。"""
    try:
        path = Path(_nodes_dir()) / f'{MSPBridge.NODE_ID}.json'
    except Exception:  # noqa: BLE001
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None

SETTINGS_PATH: Path = Path(__file__).resolve().parent / 'Config' / 'msp.json'


def load_settings() -> Dict[str, Any]:
    """读取 MSP 开关配置；缺失时按默认（启用）处理。"""
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding='utf-8-sig'))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def save_settings(data: Dict[str, Any]) -> bool:
    """写回 MSP 配置（只保留我们认识的键）。"""
    payload = {'enabled': bool(data.get('enabled', True))}
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=4) + '\n',
            encoding='utf-8')
        return True
    except OSError as exc:
        logger.warning(f"[MSP] 写配置失败：{exc}")
        return False


def msp_enabled() -> bool:
    """MSP 节点是否启用（默认启用）。"""
    return bool(load_settings().get('enabled', True))


def set_msp_enabled(flag: bool) -> bool:
    """设置是否启用 MSP 节点（下次启动生效）。"""
    return save_settings({'enabled': bool(flag)})


def _launcher_root() -> Optional[Path]:
    """若课表跑在课堂助手启动器的插件目录里，返回启动器根目录。"""
    try:
        base = Path(__file__).resolve().parents[2]
    except IndexError:
        return None
    # 启动器根目录的特征：有 msp_paths.py（节点目录的唯一约定）
    if (base / 'msp_paths.py').is_file():
        return base
    return None


def _nodes_dir() -> str:
    """节点声明文件放哪：

    1. 有课堂助手启动器的环境 → 用启动器的 `<启动器>/.msp/nodes`；
    2. 独立运行（没有启动器）→ 用课表自己的 `<课表目录>/.msp/nodes`。
    """
    launcher = _launcher_root()
    if launcher is not None:
        if str(launcher) not in sys.path:
            sys.path.insert(0, str(launcher))
        try:
            from msp_paths import nodes_dir as _dir
            return _dir()
        except ImportError:
            pass

    local = Path(__file__).resolve().parent / '.msp' / 'nodes'
    try:
        local.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(local)


# ================================================================
#  主桥接类
# ================================================================
class MSPBridge:
    """MSP 桥接：把课表接入 MSP 网络（功能提供方 + 信号发出方）。"""

    # ---- 节点身份（MSP 规范要求 [a-z0-9_-]+，不能含点）----
    NODE_ID: str = 'schedule4'

    # ---- 工具名（与 API文档/schedule_api.md 的三个 action 保持一致）----
    TOOL_LESSON_STATE: str = 'get-lesson-state'
    TOOL_TODAY_SCHEDULE: str = 'get-today-schedule'
    TOOL_SWAP_COURSE: str = 'swap-course'

    # ---- 信号路径（域.实体.动作，便于对端用 schedule.** 一次性订阅）----
    SIG_CLASS_START: str = 'schedule.class.start'
    SIG_CLASS_END: str = 'schedule.class.end'

    # ---- 对外能力清单（设置页展示 + 节点注册共用同一份）----
    TOOL_SPECS: List[Dict[str, Any]] = [
        {
            'name': TOOL_LESSON_STATE,
            'desc': '查询当前实时上课状态',
            'params': '无参数',
            'returns': 'status / isInClass / isBreak / currentPeriod / currentSubject / '
                       'currentStartTime / currentEndTime / remainingTime / nextPeriod / '
                       'nextSubject / nextStartTime',
        },
        {
            'name': TOOL_TODAY_SCHEDULE,
            'desc': '获取当天或指定星期的完整课表',
            'params': "day：星期名称（Monday~Sunday），留空取当天",
            'returns': 'status / day / lessons[] / dividerIndices / totalPeriods',
        },
        {
            'name': TOOL_SWAP_COURSE,
            'desc': '临时换课（写入换课记录，当天生效）',
            'params': 'day_name / lesson_key / old_subject / new_subject / swap_date',
            'returns': 'status / swap_date',
        },
    ]

    SIGNAL_SPECS: List[Dict[str, Any]] = [
        {
            'name': SIG_CLASS_START,
            'desc': '上课事件（非上课 → 上课时发布一次）',
            'payload': 'event / period / subject / startTime / endTime',
        },
        {
            'name': SIG_CLASS_END,
            'desc': '下课事件（进入课间时发布一次）',
            'payload': 'event / nextPeriod / nextSubject / nextStartTime / leftTime',
        },
    ]

    # ---- 运行状态 ----
    _initialized: bool = False
    _node: Any = None
    _relay: Optional[_UiRelay] = None
    _time_manager: Any = None
    _schedule_data: Any = None
    _main_window: Any = None
    _debug_config: Any = None

    #: 上一次的课时状态：unknown / in_class / break / after_school
    _prev_state: str = 'unknown'

    #: 自定义信号上次触发的 HH:MM（防止一分钟内重复发）
    _last_event_minute: str = ''

    #: 每个自定义信号上次触发的时间（name -> HH:MM|日期）
    _fired_at: Dict[str, str] = {}

    #: 当前正在上的课时 key（用于 lesson_start / lesson_end 去重）
    _last_lesson_key: str = ''

    #: 最近一次检测到的课时对象
    _current_lesson_cache: Optional[Dict[str, Any]] = None

    #: 课前提醒已触发的记录（信号名|课时|日期）
    _fired_before: Any = None

    #: 事件规则今天已触发的记录（规则名|分钟）
    _fired_rules: Dict[str, str] = {}

    #: 读取单双周用的 ThemeManager（懒加载）
    _event_theme: Any = None

    #: 事件规则缓存（规则文件不常变，别每秒都读盘）
    _event_rules_cache: Any = None
    _event_rules_mtime: float = 0.0

    # ================================================================
    #  生命周期
    # ================================================================
    @classmethod
    def setup(cls, *, time_manager: Any, schedule_data: Any,
              main_window: Any, debug_config: Any = None) -> None:
        """初始化 MSP 桥接并启动课表节点。

        参数：
            time_manager  （TimeManager）       —— 提供 time_tick 秒级信号
            schedule_data （ScheduleDataManager）—— 提供 timetabledata / curriculum_data
            main_window   （ScheduleMainWindow）—— 换课需要立即刷新界面时使用
            debug_config  （DebugConfig | None）—— 调试模式（模拟日期/时间）

        说明：重复调用只警告一次；SDK 缺失时静默降级。
        """
        if cls._initialized:
            logger.warning("MSP 桥接已初始化，忽略重复调用")
            return

        cls._time_manager = time_manager
        cls._schedule_data = schedule_data
        cls._main_window = main_window
        cls._debug_config = debug_config

        if not _HAS_MSP:
            logger.info("MSP SDK 不可用，跳过 MSP 网络层初始化")
            cls._initialized = True
            return

        if not msp_enabled():
            logger.info("MSP 节点已在设置里关闭，跳过网络层初始化")
            cls._initialized = True
            return

        try:
            cls._start_node()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"MSP 节点启动失败，桥接功能不可用（忽略）：{e}")
            cls._node = None

        cls._initialized = True

    @classmethod
    def _start_node(cls) -> None:
        """创建节点、注册工具与信号、启动监听。"""
        # LOCAL_TOOL：宣告自己 + 提供工具 + 可广播，不主动发现别人（accept-only）。
        # 对端（如通知程序）用带发现能力的预设连上来即可。
        nodes_dir: str = _nodes_dir()
        node: Any = MSPNode(cls.NODE_ID, preset=Preset.LOCAL_TOOL,  # type: ignore
                            nodes_dir=nodes_dir)

        # ---- 按清单注册工具与信号（v2：内置 / 用户声明式）----
        from msp_catalog import (enabled_signals, enabled_tools, load_catalog,
                                 next_event_path)
        from msp_types import inputs_schema

        catalog = load_catalog()
        handlers: Dict[str, Any] = {
            cls.TOOL_LESSON_STATE: _tool_get_lesson_state,
            cls.TOOL_TODAY_SCHEDULE: _tool_get_today_schedule,
            cls.TOOL_SWAP_COURSE: _tool_swap_course,
        }
        for spec in enabled_tools(catalog):
            name: str = str(spec.get('name') or '')
            if not name:
                continue
            desc: str = str(spec.get('desc') or '')
            kind: str = str(spec.get('kind') or 'builtin')
            handler = handlers.get(name)
            if kind == 'builtin' and handler is not None:
                node.tool(name, desc)(handler)
                continue
            # 用户定义的查询工具：按 inputs 生成 schema，交给引擎执行
            try:
                schema = inputs_schema(spec.get('inputs') or [])
            except Exception:  # noqa: BLE001
                schema = None
            node.tool(name, desc or '用户定义的查询工具',
                      input_schema=schema or {'type': 'object', 'properties': {}})(
                _make_declarative_handler(spec))

        for spec in enabled_signals(catalog):
            name = str(spec.get('name') or '')
            if not name:
                continue
            path: str = name if spec.get('kind') == 'builtin' else next_event_path(name)
            node.declare_signal(path, description=str(spec.get('desc') or ''))

        # ---- 事件系统的规则也声明成信号（schedule.event.<变量名>）----
        cls._declare_event_signals(node)

        # ---- 连接状态回调（仅打日志；回调在握手线程里执行）----
        node.on_connected(
            lambda peer_id, manifest: logger.info(f"[MSP] 节点已连接：{peer_id}"))
        node.on_disconnected(
            lambda peer_id: logger.info(f"[MSP] 节点已断开：{peer_id}"))

        # ---- 启动（settle=False：不阻塞启动流程）----
        node.start(settle=False)
        cls._node = node

        logger.info(f"[MSP] 课表节点已启动：node_id={cls.NODE_ID} "
                    f"endpoint={node.endpoint} nodes_dir={nodes_dir}")

        # ---- UI 中继（在主线程创建，工作线程 emit 会被排队回主线程）----
        cls._relay = _UiRelay()
        cls._relay.apply_swap.connect(cls._on_apply_swap_requested)

        # ---- 订阅秒级 tick，做上下课状态切换检测 ----
        #   time_tick 由主线程的 QTimer 发出，且已自动尊重调试模式的模拟时间
        cls._time_manager.time_tick.connect(cls._on_time_tick)
        logger.info("[MSP] 已订阅 TimeManager.time_tick，开始监测上下课事件")

        # ---- 打印一次当前使用的时间表，便于确认信号时间来源 ----
        try:
            tt_path: str = getattr(cls._schedule_data, 'timetable_path', '?')
            logger.info(f"[MSP] 当前使用的时间表：{tt_path}"
                        f"（共 {len(cls._ordered_periods())} 节课，"
                        f"上下课信号将按此时间表触发）")
        except Exception:  # noqa: BLE001
            pass

    @classmethod
    def status(cls) -> Dict[str, Any]:
        """给设置页用的运行状态（开关、节点、地址、注册目录）。

        关键点：设置页可能开在**另一个进程**里（启动器用 `--settings` 拉起），
        那个进程并没有起节点，所以不能只看 `cls._node`。这里同时读节点声明文件：
          · 本进程起了节点   → running
          · 声明新鲜（≤90s）  → external（另一个进程在跑）
          · 声明过期         → stale（上次运行留下的，图上是离线）
          · 没有声明文件     → stopped
        """
        node = cls._node
        endpoint = ''
        if node is not None:
            try:
                endpoint = str(node.endpoint)
            except Exception:  # noqa: BLE001
                endpoint = ''

        decl = _read_declaration()
        decl_endpoint = ''
        last_seen = 0.0
        if isinstance(decl, dict):
            address = ((decl.get('endpoint') or {}).get('address') or {})
            host = address.get('host')
            port = address.get('port')
            if host and port:
                decl_endpoint = f'{host}:{port}'
            try:
                last_seen = float(decl.get('timestamp') or 0.0)
            except (TypeError, ValueError):
                last_seen = 0.0

        now: float = time.time()
        alive_by_decl: bool = bool(decl_endpoint) and (now - last_seen) <= 90
        if node is not None:
            state = 'running'
            endpoint = endpoint or decl_endpoint
        elif alive_by_decl:
            state = 'external'
            endpoint = decl_endpoint
        elif decl_endpoint:
            state = 'stale'
            endpoint = decl_endpoint
        else:
            state = 'stopped'

        from msp_catalog import enabled_signals, enabled_tools, load_catalog

        catalog = load_catalog()
        return {
            'available': _HAS_MSP,
            'enabled': msp_enabled(),
            'running': node is not None or alive_by_decl,
            'state': state,
            'node_id': cls.NODE_ID,
            'endpoint': endpoint,
            'last_seen': last_seen,
            'nodes_dir': _nodes_dir(),
            'tools': enabled_tools(catalog),
            'signals': enabled_signals(catalog),
            'allTools': catalog.get('tools', []),
            'allSignals': catalog.get('signals', []),
        }

    @classmethod
    def teardown(cls) -> None:
        """关闭 MSP 节点（撤销声明、断开连接）。幂等，可在退出时安全调用。

        注意：MSP 0.1.0 的节点**不可 stop 后再次 start**（心跳线程不会复活），
        所以这里是进程退出前的一次性收尾。
        """
        node: Any = cls._node
        cls._node = None
        if node is None:
            return
        # 退出前先记下声明文件内容：MSP 的 node.stop() 会删掉它，
        # 删掉后节点图里就再也看不到这个节点了。收尾后把它写回去，
        # 让节点图显示成「离线」而不是凭空消失。
        decl_path = Path(_nodes_dir()) / f'{cls.NODE_ID}.json'
        decl_text: Optional[str] = None
        try:
            if decl_path.is_file():
                decl_text = decl_path.read_text(encoding='utf-8')
        except OSError:
            decl_text = None
        try:
            if cls._time_manager is not None:
                try:
                    cls._time_manager.time_tick.disconnect(cls._on_time_tick)
                except Exception:  # noqa: BLE001
                    pass
            node.stop()
            logger.info("[MSP] 课表节点已停止")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MSP] 节点停止失败（忽略）：{e}")
        if decl_text:
            try:
                decl_path.write_text(decl_text, encoding='utf-8')
                logger.info(f"[MSP] 已保留节点声明（显示为离线）：{decl_path}")
            except OSError as exc:
                logger.warning(f"[MSP] 保留节点声明失败（忽略）：{exc}")

    # ================================================================
    #  工具实现 —— 供 _tool_* 模块级函数调用
    # ================================================================
    @classmethod
    def _build_lesson_state(cls) -> Dict[str, Any]:
        """构造 get-lesson-state 的返回值。"""
        now: Optional[dtime] = cls._now_time()
        if now is None or not cls._ordered_periods():
            return {'status': 'err', 'message': '时间表数据为空'}

        state, key = cls._detect_period_state(now)
        periods: List[Tuple[int, str, dtime, dtime]] = cls._ordered_periods()

        resp: Dict[str, Any] = {
            'status': 'ok',
            'isInClass': state == 'in_class',
            'isBreak': state == 'break',
            'currentPeriod': -1,
            'currentSubject': '',
            'currentStartTime': '',
            'currentEndTime': '',
            'remainingTime': '00:00:00',
            'nextPeriod': -1,
            'nextSubject': '',
            'nextStartTime': '',
        }

        # ---- 当前课时 ----
        if state == 'in_class' and key is not None:
            for no, lkey, start, end in periods:
                if lkey == key:
                    resp['currentPeriod'] = no
                    resp['currentSubject'] = cls._subject_of(lkey)
                    resp['currentStartTime'] = cls._fmt_hms(start)
                    resp['currentEndTime'] = cls._fmt_hms(end)
                    resp['remainingTime'] = cls._fmt_delta(cls._seconds_between(now, end))
                    break

        # ---- 下一节课 ----
        nxt = cls._next_period(now)
        if nxt is not None:
            no, lkey, start, _end = nxt
            resp['nextPeriod'] = no
            resp['nextSubject'] = cls._subject_of(lkey)
            resp['nextStartTime'] = cls._fmt_hms(start)

        return resp

    @classmethod
    def _build_today_schedule(cls, day: str = '') -> Dict[str, Any]:
        """构造 get-today-schedule 的返回值。"""
        day_name: str = (day or '').strip()
        if not day_name:
            day_name = cls._current_day_name()
        if day_name not in VALID_WEEKS:
            return {'status': 'err',
                    'message': f'非法的星期名：{day!r}（应为 Monday~Sunday）'}

        periods: List[Tuple[int, str, dtime, dtime]] = cls._ordered_periods()
        if not periods:
            return {'status': 'err', 'day': day_name, 'message': '时间表数据为空'}

        curriculum: Dict[str, str] = cls._curriculum_for_day(day_name)

        lessons: List[Dict[str, Any]] = []
        for no, lkey, start, end in periods:
            lessons.append({
                'period': no,
                'key': lkey,
                'subject': curriculum.get(lkey, ''),
                'startTime': cls._fmt_hms(start),
                'endTime': cls._fmt_hms(end),
            })

        return {
            'status': 'ok',
            'day': day_name,
            'lessons': lessons,                        # 原生数组（不再二次 JSON 编码）
            'dividerIndices': cls._divider_indices(),  # 原生数组
            'totalPeriods': len(lessons),
        }

    @classmethod
    def _build_swap_course(cls, day_name: str = '', lesson_key: str = '',
                           old_subject: str = '', new_subject: str = '',
                           swap_date: str = '') -> Dict[str, Any]:
        """构造 swap-course 的返回值：校验 + 落盘 + 请求立即刷新界面。"""
        from schedule_config import SwapManager  # 延迟导入，避免循环依赖

        day_name = (day_name or '').strip()
        lesson_key = (lesson_key or '').strip()
        new_subject = (new_subject or '').strip()
        swap_date = (swap_date or '').strip()

        # ---- 校验 ----
        if day_name not in VALID_WEEKS:
            return {'status': 'err',
                    'message': f'非法的星期名：{day_name!r}（应为 Monday~Sunday）'}
        if not _LESSON_KEY_RE.match(lesson_key):
            return {'status': 'err',
                    'message': f'非法的课时键：{lesson_key!r}（应形如 lesson_2）'}

        valid_keys = {lkey for _no, lkey, _s, _e in cls._ordered_periods()}
        if lesson_key not in valid_keys:
            return {'status': 'err',
                    'message': f'课时不存在于当前时间表：{lesson_key}'}

        if not swap_date:
            swap_date = cls._next_date_for_weekday(day_name)
        elif not _DATE_RE.match(swap_date):
            return {'status': 'err',
                    'message': f'非法的日期：{swap_date!r}（应形如 2026-10-15）'}
        else:
            try:
                datetime.strptime(swap_date, '%Y-%m-%d')
            except ValueError:
                return {'status': 'err',
                        'message': f'非法的日期：{swap_date!r}（不是一个真实日期）'}

        if not old_subject:
            old_subject = cls._curriculum_for_day(day_name).get(lesson_key, '')

        # ---- 落盘 ----
        record: Dict[str, str] = {
            'day_name': day_name,
            'lesson_key': lesson_key,
            'old_subject': old_subject,
            'new_subject': new_subject,
            'swap_date': swap_date,
        }
        try:
            ok: bool = SwapManager().add_swaps([record])
        except Exception as e:  # noqa: BLE001
            return {'status': 'err', 'message': f'写入换课记录失败：{e}'}
        if not ok:
            return {'status': 'err', 'message': '写入换课记录失败'}

        logger.info(f"[MSP] swap-course 已记录：{record}")

        # ---- 若生效日就是今天，请求主线程立即刷新界面 ----
        today: str = cls._today_str()
        applied_now: bool = False
        if swap_date == today and cls._relay is not None:
            try:
                cls._relay.apply_swap.emit(day_name, lesson_key, new_subject)
                applied_now = True
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[MSP] 请求立即刷新界面失败（忽略）：{e}")

        return {
            'status': 'ok',
            'swap_date': swap_date,
            'appliedNow': applied_now,
            'message': ('换课记录已保存；生效日为今天，已请求立即刷新界面'
                        if applied_now else '换课记录已保存，将在生效日当天应用'),
        }

    # ================================================================
    #  主线程槽：把换课立即应用到界面
    # ================================================================
    @classmethod
    def _on_apply_swap_requested(cls, day_name: str, lesson_key: str,
                                 new_subject: str) -> None:
        """在主线程执行：改内存课程表 + 刷新主窗口。"""
        try:
            schedule_data: Any = cls._schedule_data
            window: Any = cls._main_window
            if schedule_data is None or window is None:
                return
            day_data: Dict[str, str] = schedule_data.curriculum_data.setdefault(
                day_name, {})
            day_data[lesson_key] = new_subject
            if window.get_display_week() == day_name:
                window.set_display_week(day_name)
                logger.info(f"[MSP] 换课已立即应用到界面：{day_name} {lesson_key}"
                            f" -> {new_subject}")
            else:
                logger.info(f"[MSP] 换课已写入内存（当前显示的是"
                            f" {window.get_display_week()}，未刷新界面）")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MSP] 应用换课到界面失败（忽略）：{e}")

    # ================================================================
    #  信号：上下课状态机
    # ================================================================
    @classmethod
    def _on_time_tick(cls, time_str: str) -> None:
        """每秒 tick：检测状态切换，仅在**切换时**发布信号。

        状态含义：
            unknown       尚未取到基线（首帧只记录，不发信号）
            in_class      正在上某节课
            break         课间休息（今天还有后续课时）
            after_school  放学后（今天没有后续课时了）
        """
        if cls._node is None:
            return
        try:
            now: Optional[dtime] = cls._parse_hms(time_str)
            if now is None:
                return
            state, key = cls._detect_period_state(now)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MSP] 课时状态检测失败（忽略）：{e}")
            return

        prev: str = cls._prev_state
        if prev == 'unknown':
            cls._prev_state = state
            return                      # 首帧建立基线，不补发信号

        try:
            if state == 'in_class' and prev != 'in_class':
                cls._publish_class_start(key, now)
                if key != cls._last_lesson_key:
                    cls._last_lesson_key = key
                    cls._fire_custom_signals('lesson_start', time_str,
                                             cls._current_lesson())
                cls._fire_custom_signals('class_start', time_str,
                                         cls._current_lesson())
            elif prev == 'in_class' and state != 'in_class':
                # ★ 只要「离开上课状态」就发下课信号，覆盖两种情况：
                #     in_class → break         课间
                #     in_class → after_school  当天最后一节课结束
                #   早期版本只处理了 break（`elif state == "break"`），
                #   导致**当天最后一节课的下课信号永远发不出去**。这里修掉。
                cls._publish_class_end(now)
                cls._fire_custom_signals('class_end', time_str,
                                         cls._current_lesson())
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MSP] 发布信号失败（忽略）：{e}")

        cls._prev_state = state

        # 自定义信号：固定时间点 / 每日首次
        try:
            cls._fire_custom_signals('at_time', time_str)
            cls._fire_custom_signals('day_start', time_str)
            cls._fire_lesson_before(time_str)
            cls._fire_event_rules(time_str)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[MSP] 发布自定义事件失败（忽略）：{e}")

    @classmethod
    def _fire_custom_signals(cls, trigger_type: str, time_str: str = '',
                             lesson: Optional[Dict[str, Any]] = None) -> None:
        """按触发器类型执行用户定义的信号并广播（内置信号由代码单独发）。"""
        from msp_catalog import enabled_signals, load_catalog, next_event_path
        from msp_engine import run_signal

        node: Any = cls._node
        if node is None:
            return
        hhmm: str = str(time_str or '')[0:5]

        try:
            catalog = load_catalog()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[MSP] 读取清单失败（忽略）：{exc}")
            return

        for spec in enabled_signals(catalog):
            if str(spec.get('kind') or 'builtin') == 'builtin':
                continue
            trigger: Dict[str, Any] = spec.get('trigger') or {}
            if str(trigger.get('type') or '') != trigger_type:
                continue
            if trigger_type in ('at_time', 'day_start'):
                if str(trigger.get('time') or '') != hhmm:
                    continue
            period = trigger.get('period')
            if isinstance(period, int) and lesson is not None:
                if int(lesson.get('period') or 0) != period:
                    continue

            name: str = str(spec.get('name') or '')
            fire_key: str = f'{name}|{trigger_type}|{hhmm}'
            if trigger.get('time') and cls._fired_at.get(name) == f'{hhmm}|{cls._today_key()}':
                continue

            event = {'type': trigger_type, 'trigger_time': hhmm, 'lesson': lesson}
            payload = run_signal(spec, event, cls._schedule_data, cls._debug_config)
            if payload.get('status') != 'ok':
                logger.warning(f"[MSP] 信号 {name} 执行失败：{payload.get('message')}")
                continue
            payload.pop('status', None)
            path: str = next_event_path(name)
            try:
                node.publish(path, payload)
                cls._fired_at[name] = f'{hhmm}|{cls._today_key()}'
                logger.info(f"[MSP] ▶ 发布自定义信号 {path}：{payload}")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[MSP] 发布信号 {path} 失败（忽略）：{exc}")

    # ================================================================
    #  事件系统 → MSP 信号
    # ================================================================
    @classmethod
    def _event_rules(cls) -> List[Dict[str, Any]]:
        """读取 Config/event_rules.json 里的事件规则（按文件修改时间缓存）。"""
        path = Path(__file__).resolve().parent / 'Config' / 'event_rules.json'
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return cls._event_rules_cache or []
        if cls._event_rules_cache is not None and mtime == cls._event_rules_mtime:
            return cls._event_rules_cache
        try:
            from schedule_config import EventRulesManager

            rules = EventRulesManager().load_rules()
            cls._event_rules_cache = rules
            cls._event_rules_mtime = mtime
            return rules
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[MSP] 读取事件规则失败（忽略）：{exc}")
            return cls._event_rules_cache or []

    @classmethod
    def event_signal_path(cls, rule: Dict[str, Any]) -> str:
        """事件规则对应的信号路径：schedule.event.<变量名或名称>。"""
        var = str(rule.get('signal_var') or rule.get('name') or '').strip()
        var = var.replace(' ', '_') or 'event'
        return f'schedule.event.{var}'

    @classmethod
    def _theme_manager(cls) -> Any:
        """单双周推算用的 ThemeManager（只建一次）。"""
        if cls._event_theme is None:
            try:
                from schedule_config import ThemeManager

                cls._event_theme = ThemeManager()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[MSP] 读取单双周配置失败（忽略）：{exc}")
                cls._event_theme = False
        return cls._event_theme or None

    @classmethod
    def _declare_event_signals(cls, node: Any = None) -> int:
        """把所有事件规则声明成 MSP 信号。设置页改了规则后可再调一次。"""
        node = node if node is not None else cls._node
        if node is None:
            return 0
        count = 0
        for rule in cls._event_rules():
            path = cls.event_signal_path(rule)
            try:
                node.declare_signal(
                    path, description=str(rule.get('desc') or rule.get('name') or '事件信号'))
                count += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[MSP] 声明事件信号 {path} 失败（忽略）：{exc}")
        if count:
            logger.info(f"[MSP] 已声明 {count} 条事件信号（schedule.event.*）")
        return count

    @classmethod
    def refresh_event_signals(cls) -> int:
        """设置页保存/删除事件后调用：把规则同步到正在运行的节点。"""
        return cls._declare_event_signals()

    @classmethod
    def _rule_matches(cls, rule: Dict[str, Any], now: Any) -> bool:
        """判断一条事件规则此刻是否命���。"""
        time_text = str(rule.get('time') or '').strip()
        if time_text != now.strftime('%H:%M'):
            return False
        rule_type = str(rule.get('type') or 'date')
        if rule_type == 'daily':
            return True
        if rule_type in ('weekly', 'odd_week', 'even_week'):
            try:
                weekday = int(rule.get('weekday'))
            except (TypeError, ValueError):
                return False
            if weekday != now.weekday():
                return False
            if rule_type == 'weekly':
                return True
            theme = cls._theme_manager()
            parity = ''
            try:
                parity = theme.week_parity_for(now.date()) if theme is not None else ''
            except Exception:  # noqa: BLE001
                parity = ''
            return ((rule_type == 'odd_week' and parity == 'odd')
                    or (rule_type == 'even_week' and parity == 'even'))
        if rule_type == 'monthly':
            return rule.get('day') == now.day
        if rule_type == 'yearly':
            return rule.get('month') == now.month and rule.get('day') == now.day
        if rule_type == 'date':
            return str(rule.get('date') or '') == now.strftime('%Y-%m-%d')
        return False

    @classmethod
    def _fire_event_rules(cls, time_str: str) -> None:
        """到点把命中的事件规则广播出去（每条规则每天只发一次）。"""
        node: Any = cls._node
        if node is None:
            return
        now = _now_datetime(cls._debug_config)
        hhmm = now.strftime('%H:%M')
        today = now.strftime('%Y-%m-%d')

        for rule in cls._event_rules():
            name = str(rule.get('name') or '')
            match_key = f'{name}|{hhmm}'
            if cls._fired_rules.get(match_key) == today:
                continue
            try:
                if not cls._rule_matches(rule, now):
                    continue
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[MSP] 判断事件规则 {name} 失败（忽略）：{exc}")
                continue
            path = cls.event_signal_path(rule)
            payload = {
                'event': str(rule.get('signal_var') or name),
                'name': name,
                'triggerTime': hhmm,
            }
            try:
                node.publish(path, payload)
                cls._fired_rules[match_key] = today
                logger.info(f"[MSP] ▶ 事件信号 {path}：{payload}")
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[MSP] 发布事件信号 {path} 失败（忽略）：{exc}")

    @classmethod
    def _fire_lesson_before(cls, time_str: str) -> None:
        """课前 N 分钟提醒：到点给每个符合条件的课时广播一次。"""
        from msp_catalog import enabled_signals, load_catalog, next_event_path
        from msp_engine import lessons_of_day, now_datetime, run_signal

        node: Any = cls._node
        if node is None:
            return
        if cls._fired_before is None:
            cls._fired_before = set()

        now = now_datetime(cls._debug_config)
        day = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday',
               'Saturday', 'Sunday'][now.weekday()]
        try:
            lessons = lessons_of_day(cls._schedule_data, day, now)
            catalog = load_catalog()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[MSP] 课前提醒准备失败（忽略）：{exc}")
            return

        now_minutes = now.hour * 60 + now.minute
        for spec in enabled_signals(catalog):
            if str(spec.get('kind') or 'builtin') == 'builtin':
                continue
            trigger = spec.get('trigger') or {}
            if str(trigger.get('type') or '') != 'lesson_before':
                continue
            try:
                minutes = int(trigger.get('minutes') or 5)
            except (TypeError, ValueError):
                continue
            period = int(trigger.get('period') or 0)
            name = str(spec.get('name') or '')

            for lesson in lessons:
                if period and int(lesson.get('period') or 0) != period:
                    continue
                start = parse_clock(lesson.get('start'))
                if start is None:
                    continue
                left = (start.hour * 60 + start.minute) - now_minutes
                if left != minutes:
                    continue
                fire_key = f'{name}|{lesson.get("key")}|{now:%Y-%m-%d}'
                if fire_key in cls._fired_before:
                    continue
                event = {'type': 'lesson_before', 'trigger_time': time_str,
                         'lesson': lesson, 'minutes': minutes}
                payload = run_signal(spec, event, cls._schedule_data, cls._debug_config)
                if payload.get('status') != 'ok':
                    logger.warning(f"[MSP] 课前提醒 {name} 执行失败：{payload.get('message')}")
                    continue
                payload.pop('status', None)
                path = next_event_path(name)
                try:
                    node.publish(path, payload)
                    cls._fired_before.add(fire_key)
                    logger.info(f"[MSP] ▶ 课前提醒 {path}：{payload}")
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[MSP] 发布 {path} 失败（忽略）：{exc}")

    @classmethod
    def _current_lesson(cls) -> Optional[Dict[str, Any]]:
        """当前正在上的课时对象（供信号事件上下文使用）。"""
        try:
            from msp_engine import lessons_of_day, now_datetime

            now = now_datetime(cls._debug_config)
            day = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday',
                   'Saturday', 'Sunday'][now.weekday()]
            for lesson in lessons_of_day(cls._schedule_data, day, now):
                if lesson.get('is_current'):
                    return lesson
        except Exception:  # noqa: BLE001
            return None
        return None

    @classmethod
    def _today_key(cls) -> str:
        try:
            from msp_engine import now_datetime
            return now_datetime(cls._debug_config).strftime('%Y-%m-%d')
        except Exception:  # noqa: BLE001
            return ''

    @classmethod
    def _publish_class_start(cls, lesson_key: Optional[str],
                             now: dtime) -> None:
        """发布「上课」信号。"""
        periods: List[Tuple[int, str, dtime, dtime]] = cls._ordered_periods()
        for no, lkey, start, end in periods:
            if lkey != lesson_key:
                continue
            payload: Dict[str, Any] = {
                'event': 'onClassStart',                 # 保留 event 字段，与 API 文档一致
                'period': no,
                'subject': cls._subject_of(lkey),
                'startTime': cls._fmt_hms(start),
                'endTime': cls._fmt_hms(end),
            }
            cls._node.publish(cls.SIG_CLASS_START, payload)
            logger.info(f"[MSP] ▶ 发布 {cls.SIG_CLASS_START}：{payload}")
            return

    @classmethod
    def _publish_class_end(cls, now: dtime) -> None:
        """发布「下课」信号（含下一节课预告）。"""
        nxt = cls._next_period(now)
        if nxt is not None:
            no, lkey, start, _end = nxt
            next_period: int = no
            next_subject: str = cls._subject_of(lkey)
            next_start: str = cls._fmt_hms(start)
            left_time: str = cls._fmt_delta(cls._seconds_between(now, start))
        else:
            next_period = -1
            next_subject = ''
            next_start = ''
            left_time = '00:00:00'

        payload: Dict[str, Any] = {
            'event': 'onClassEnd',
            'nextPeriod': next_period,
            'nextSubject': next_subject,
            'nextStartTime': next_start,
            'leftTime': left_time,
        }
        cls._node.publish(cls.SIG_CLASS_END, payload)
        logger.info(f"[MSP] ▶ 发布 {cls.SIG_CLASS_END}：{payload}")

    # ================================================================
    #  课时判定
    # ================================================================
    @classmethod
    def _detect_period_state(cls, now: dtime) -> Tuple[str, Optional[str]]:
        """判断 now 处于什么状态。

        返回值：(state, lesson_key)
            ('in_class', 'lesson_3')  正在上 lesson_3
            ('break', None)           课间休息
            ('after_school', None)    今天没有后续课时
        """
        next_start: Optional[dtime] = None
        for _no, lkey, start, end in cls._ordered_periods():
            # 起止时间颠倒的异常项（如 timetable_4 的 lesson_10）直接跳过，
            # 不参与「是否在上课」的判断
            if start >= end:
                continue
            if start <= now < end:
                return 'in_class', lkey
            if start > now and (next_start is None or start < next_start):
                next_start = start
        return ('break', None) if next_start is not None else ('after_school', None)

    @classmethod
    def _ordered_periods(cls) -> List[Tuple[int, str, dtime, dtime]]:
        """按 lesson_N 的编号顺序返回 [(课时序号, 键名, 开始, 结束)]。

        注意：**不能依赖 JSON 的键顺序** —— timetable_4.json 里键的书写顺序是
        lesson_2, lesson_1, lesson_4, ... 并不按编号排列。课时序号取 lesson_N 的 N。
        起止时间解析失败或格式不完整的项会被跳过。
        """
        result: List[Tuple[int, str, dtime, dtime]] = []
        data: Dict[str, Any] = cls._timetable_data()
        for key, val in data.items():
            if not isinstance(key, str) or not key.startswith('lesson_'):
                continue
            try:
                no: int = int(key.split('_', 1)[1])
            except (IndexError, ValueError):
                continue
            if not isinstance(val, (list, tuple)) or len(val) < 2:
                continue
            start: Optional[dtime] = cls._parse_hms(val[0])
            end: Optional[dtime] = cls._parse_hms(val[1])
            if start is None or end is None:
                continue
            result.append((no, key, start, end))
        result.sort(key=lambda item: item[0])
        return result

    @classmethod
    def _next_period(cls, now: dtime) -> Optional[Tuple[int, str, dtime, dtime]]:
        """返回 now 之后最近的一节课（按开始时间）。"""
        best: Optional[Tuple[int, str, dtime, dtime]] = None
        for item in cls._ordered_periods():
            _no, _lkey, start, end = item
            if start >= end:
                continue
            if start > now and (best is None or start < best[2]):
                best = item
        return best

    # ================================================================
    #  数据访问
    # ================================================================
    @classmethod
    def _timetable_data(cls) -> Dict[str, Any]:
        """当前时间表原始数据（程序当前使用的那一份）。"""
        return dict(getattr(cls._schedule_data, 'timetable_data', None) or {})

    @classmethod
    def _curriculum_for_day(cls, day_name: str) -> Dict[str, str]:
        """指定星期的课程表 {lesson_key: subject}。"""
        try:
            return dict(cls._schedule_data.get_curriculum_for_day(day_name) or {})
        except Exception:  # noqa: BLE001
            return {}

    @classmethod
    def _subject_of(cls, lesson_key: str) -> str:
        """当前星期下某节课的科目名。"""
        return cls._curriculum_for_day(cls._current_day_name()).get(lesson_key, '')

    @classmethod
    def _divider_indices(cls) -> List[int]:
        """分隔线位置（0-based 课时索引）。

        复用 ScheduleDataManager 的实现以保证与界面显示一致；
        同时过滤掉负值 —— 原实现在 dividerline 出现在任何 lesson 之前时会
        返回 -1（`indices.append(lesson_counter - 1)` 且无防护）。
        """
        try:
            return [i for i in cls._schedule_data.get_divider_indices() if i >= 0]
        except Exception:  # noqa: BLE001
            return []

    @classmethod
    def _now_time(cls) -> Optional[dtime]:
        """当前时间（尊重调试模式的模拟时间）。"""
        if cls._debug_config is not None:
            try:
                s: Optional[str] = cls._debug_config.get_current_time_str()
                if s:
                    parsed: Optional[dtime] = cls._parse_hms(s)
                    if parsed is not None:
                        return parsed
            except Exception:  # noqa: BLE001
                pass
        return datetime.now().time().replace(microsecond=0)

    @classmethod
    def _current_day_name(cls) -> str:
        """当前英文星期名（尊重调试模式的模拟日期）。

        刻意**不用** `strftime('%A')` —— 它受系统 locale 影响，中文 locale 下会
        返回「星期一」这类本地化名称，既通不过 VALID_WEEKS 校验，也无法与
        课程表 JSON 里的英文键名对应。改用 weekday() 直接索引。
        """
        if cls._debug_config is not None:
            try:
                name: Optional[str] = cls._debug_config.get_weekday_name()
                if name in VALID_WEEKS:
                    return name
            except Exception:  # noqa: BLE001
                pass
        return VALID_WEEKS[datetime.now().weekday()]

    @classmethod
    def _today_str(cls) -> str:
        """生效的「今天」日期串 YYYY-MM-DD（尊重调试模式的模拟日期）。"""
        if cls._debug_config is not None and getattr(cls._debug_config, 'enabled', False):
            try:
                dt: Optional[datetime] = cls._debug_config.get_current_datetime()
                if dt is not None:
                    return dt.strftime('%Y-%m-%d')
            except Exception:  # noqa: BLE001
                pass
        return datetime.now().strftime('%Y-%m-%d')

    # ================================================================
    #  小工具
    # ================================================================
    @staticmethod
    def _parse_hms(value: Any) -> Optional[dtime]:
        """把 'H:MM:SS' 或 'HH:MM:SS' 解析成 time。

        时间表里两种写法都有（timetable_4.json 的 lesson_1 是 "7:00:00"），
        所以必须解析后再比较，不能直接比字符串。
        """
        if isinstance(value, dtime):
            return value
        parts = str(value).strip().split(':')
        if len(parts) != 3:
            return None
        try:
            hour, minute, second = (int(p) for p in parts)
        except ValueError:
            return None
        if not (0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60):
            return None
        return dtime(hour, minute, second)

    @staticmethod
    def _fmt_hms(value: dtime) -> str:
        """time → 'HH:MM:SS'（统一补零，保证对端格式一致）。"""
        return value.strftime('%H:%M:%S')

    @staticmethod
    def _seconds_between(start: dtime, end: dtime) -> int:
        """end - start 的秒数（同一天内，负数取 0）。"""
        base: date = date(2000, 1, 1)
        delta: timedelta = (datetime.combine(base, end)
                            - datetime.combine(base, start))
        return max(0, int(delta.total_seconds()))

    @classmethod
    def _fmt_delta(cls, seconds: int) -> str:
        """秒数 → 'HH:MM:SS'。"""
        seconds = max(0, int(seconds))
        return f'{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}'

    @classmethod
    def _next_date_for_weekday(cls, day_name: str) -> str:
        """返回该星期几的下一个匹配日期（今天匹配则取今天），YYYY-MM-DD。"""
        try:
            target: int = VALID_WEEKS.index(day_name)
        except ValueError:
            return cls._today_str()
        today: date = datetime.strptime(cls._today_str(), '%Y-%m-%d').date()
        delta: int = (target - today.weekday()) % 7
        return (today + timedelta(days=delta)).strftime('%Y-%m-%d')


# ================================================================
#  模块级工具函数
#  —— 单独定义是为了让 MSP 能从「函数签名 + 类型注解」自动生成 JSON Schema；
#     它们只是薄薄一层，真正的逻辑在 MSPBridge 里。
# ================================================================
def _make_declarative_handler(spec: Dict[str, Any]) -> Any:
    """生成一个调用引擎的 MSP 工具函数。"""

    def handler(**kwargs: Any) -> Dict[str, Any]:
        from msp_engine import run_tool

        return run_tool(spec, kwargs or {}, MSPBridge._schedule_data,
                        MSPBridge._debug_config)

    handler.__name__ = str(spec.get('name') or 'declarative_tool')
    return handler


def _tool_placeholder() -> Dict[str, Any]:
    """用户自定义工具的占位实现：让对端能看到，但明确说明没有实现。"""
    return {'status': 'err', 'message': '该工具是课表设置里新增的占位项，尚未实现'}


def _tool_get_lesson_state() -> dict:
    """查询当前实时上课状态。"""
    try:
        return MSPBridge._build_lesson_state()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MSP] get-lesson-state 执行失败：{e}")
        return {'status': 'err', 'message': f'内部错误：{e}'}


def _tool_get_today_schedule(
    day: Annotated[str, "目标星期（Monday~Sunday），留空则取当天"] = '',
) -> dict:
    """获取当天或指定星期的完整课表。"""
    try:
        return MSPBridge._build_today_schedule(day)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MSP] get-today-schedule 执行失败：{e}")
        return {'status': 'err', 'message': f'内部错误：{e}'}


def _tool_swap_course(
    day_name: Annotated[str, "星期名称，如 Monday"] = '',
    lesson_key: Annotated[str, "课时键名，如 lesson_2"] = '',
    old_subject: Annotated[str, "换课前的原始科目名，留空则自动取当前科目"] = '',
    new_subject: Annotated[str, "换课后的新科目名"] = '',
    swap_date: Annotated[str, "生效日期 YYYY-MM-DD，留空则取该星期的下一个匹配日期"] = '',
) -> dict:
    """临时换课：写入换课记录，生效日当天自动替换科目。"""
    try:
        return MSPBridge._build_swap_course(
            day_name, lesson_key, old_subject, new_subject, swap_date)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[MSP] swap-course 执行失败：{e}")
        return {'status': 'err', 'message': f'内部错误：{e}'}