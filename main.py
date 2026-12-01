"""
╔══════════════════════════════════════════════════════════════════════════╗
║           📅 电子课表系统 —— main.py（程序入口 + 连接器）                 ║
║                     （前后端分离架构 · 中间层）                            ║
╚══════════════════════════════════════════════════════════════════════════╝

📌 本文件的角色
═══════════════════════════════════════════════════════════════════════════
main.py 是整个程序的入口，也是前后端分离架构中的"中间层"。

它的唯一工作就是"牵线搭桥"——把前端的信号和后端的方法连接起来。

📌 四大窗口模块
═══════════════════════════════════════════════════════════════════════════
  schedule_config.py   — ThemeManager + ScheduleDataManager + ThemedWidget
  schedule_time.py     — TimeWindow + FullscreenTimeWindow（时间模块）
  schedule_frontend.py — ScheduleMainWindow（课表主窗口）
  schedule_quick_edit.py — SubjectSelectWindow（快捷编辑模块）
  schedule_settings.py   — SettingsWindow（设置模块）

📌 运行方式
═══════════════════════════════════════════════════════════════════════════
  venv\\Scripts\\python main.py
"""

import logging
import os
import sys
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QMessageBox, QProgressDialog, QCheckBox,
)

# ================================================================
# ★ 导入主题、前端口、后端逻辑 ★
# ================================================================
from schedule_config import (
    ThemeManager, ScheduleDataManager, DebugConfig, SwapManager,
    DisplayRulesManager,
)
from schedule_time import TimeWindow, FullscreenTimeWindow, ExamFullscreenWindow
from schedule_frontend import ScheduleMainWindow
from schedule_backend import TimeManager, ScheduleBackend, WindowHelper, LogManager
from schedule_translate import TranslationMonitor
from knotlink_bridge import KnotLinkBridge
from msp_bridge import MSPBridge
from app_paths import app_root, is_frozen
from schedule_updater import UpdateWorker, is_newer
from migration import migrate_install_dir_if_needed

# 模块级日志器（main() 内的局部 logger 与之同名，等价）
logger: logging.Logger = logging.getLogger('main')


# ================================================================
#  彩色日志格式化器 —— 终端输出按级别着色
# ================================================================
class ColoredFormatter(logging.Formatter):
    """带 ANSI 颜色的日志格式化器，仅用于终端 StreamHandler。"""

    COLORS: dict = {
        'DEBUG':    '\033[93m',
        'INFO':     '\033[36m',
        'WARNING':  '\033[38;5;214m',
        'ERROR':    '\033[91m',
        'CRITICAL': '\033[41m\033[97m',
    }
    RESET: str = '\033[0m'

    def format(self, record: logging.LogRecord) -> str:
        color: str = self.COLORS.get(record.levelname, '')
        formatted: str = super().format(record)
        if color:
            formatted = f"{color}{formatted}{self.RESET}"
        return formatted


# ================================================================
#  自动更新检查（启动后延迟执行，后台线程，不阻塞启动）
# ================================================================
_update_workers: list = []  # 持有 UpdateWorker 引用，防止被 GC


def _release_update_worker(worker) -> None:
    """
    工作线程结束后释放引用。

    ★ 必须等 QThread 的 finished 信号后再释放：任务信号（check_done /
      apply_done）是在 run() 结束前发出的，若在回调里直接销毁最后一个
      引用，QThread 会在运行中被析构（Qt 会直接终止进程）。
    """
    try:
        if worker in _update_workers:
            _update_workers.remove(worker)
    except Exception:  # noqa: BLE001
        pass
    try:
        worker.deleteLater()
    except Exception:  # noqa: BLE001
        pass


def _start_update_check(theme_manager: ThemeManager, app: QApplication) -> None:
    """启动后台更新检查（仅打包环境）。"""
    if not is_frozen():
        logger.info("开发模式：跳过启动自动更新检查")
        return
    logger.info("启动自动更新检查（后台线程）...")
    worker: UpdateWorker = UpdateWorker(
        task=UpdateWorker.TASK_CHECK,
        current_version=theme_manager.version,
    )
    worker.check_done.connect(
        lambda info, err: _on_update_check_done(info, err, theme_manager, app)
    )
    worker.finished.connect(lambda w=worker: _release_update_worker(w))
    _update_workers.append(worker)
    worker.start()


def _on_update_check_done(info, error: str,
                          theme_manager: ThemeManager, app: QApplication) -> None:
    """更新检查完成：发现新版本则询问用户。"""
    if error:
        logger.warning(f"自动更新检查失败：{error}")
        return
    if info is None:
        logger.info("自动更新检查：清单为空")
        return
    if not is_newer(info.version, theme_manager.version):
        logger.info(f"自动更新检查：当前已是最新版本 v{theme_manager.version}")
        return

    # ---- 用户此前勾选过「跳过此版本」→ 同一版本不再提醒 ----
    skipped: str = str(
        getattr(theme_manager, 'skipped_update_version', '') or ''
    ).strip()
    if skipped and skipped == str(info.version).strip():
        logger.info(f"自动更新检查：已跳过 v{info.version}，本次不再提醒")
        return

    logger.info(f"自动更新检查：发现新版本 v{info.version}")
    proceed, skip_checked = _prompt_update(info)
    if skip_checked and not proceed:
        _save_skipped_version(theme_manager, info.version)
    if proceed:
        _run_auto_update(info, theme_manager.version, app)


def _prompt_update(info) -> tuple[bool, bool]:
    """
    弹出「发现新版本」提示。

    返回值：
        (是否立即更新, 是否勾选「跳过此版本」)

    说明：提示窗带「跳过此版本」复选框；用户点「以后再说」或直接关闭
    窗口时程序继续正常运行（不会退出），勾选复选框则记录该版本。
    """
    notes: str = info.notes or '（无更新说明）'

    box: QMessageBox = QMessageBox()
    box.setWindowTitle('发现新版本')
    box.setIcon(QMessageBox.Information)  # type: ignore
    box.setText(f'发现新版本 v{info.version}')
    box.setInformativeText(f'{notes}\n\n是否立即下载更新？')
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)  # type: ignore
    box.setDefaultButton(QMessageBox.Yes)  # type: ignore
    # 双保险：关闭本弹窗不触发 Qt 的「最后窗口关闭自动退出」
    box.setAttribute(Qt.WA_QuitOnClose, False)  # type: ignore

    yes_btn = box.button(QMessageBox.Yes)  # type: ignore
    if yes_btn is not None:
        yes_btn.setText('立即更新')
    no_btn = box.button(QMessageBox.No)  # type: ignore
    if no_btn is not None:
        no_btn.setText('以后再说')

    skip_box: QCheckBox = QCheckBox(
        '跳过此版本，不再提醒（发布新版本后会再次提醒）'
    )
    box.setCheckBox(skip_box)

    reply: int = box.exec()
    return (reply == QMessageBox.Yes, skip_box.isChecked())  # type: ignore


def _save_skipped_version(theme_manager: ThemeManager, version: str) -> None:
    """把「跳过此版本」记录写回主配置文件。"""
    save = getattr(theme_manager, 'save_skipped_update_version', None)
    if not callable(save):
        logger.warning(
            "ThemeManager 缺少 save_skipped_update_version，无法记录跳过版本"
        )
        return
    if save(version):
        logger.info(
            f"自动更新：已记录跳过版本 v{version}，该版本不再提醒"
        )
    else:
        logger.warning(f"自动更新：记录跳过版本 v{version} 失败")


def _run_auto_update(info, current_version: str, app: QApplication) -> None:
    """执行自动更新：下载 → 校验 → 暂存 → 重启。"""
    logger.info("开始自动更新下载...")
    progress: QProgressDialog = QProgressDialog('正在下载更新包…', None, 0, 0) # type: ignore
    progress.setWindowTitle('软件更新')
    progress.setWindowModality(Qt.WindowModal)  # type: ignore
    progress.setCancelButton(None)
    progress.setMinimumDuration(0)
    progress.show()

    worker: UpdateWorker = UpdateWorker(
        task=UpdateWorker.TASK_APPLY,
        info=info,
        current_version=current_version,
    )
    worker.progress.connect(
        lambda done, total: _on_auto_update_progress(done, total, progress)
    )
    worker.apply_done.connect(
        lambda ok, err: _on_auto_update_done(ok, err, progress, app)
    )
    worker.finished.connect(lambda w=worker: _release_update_worker(w))
    _update_workers.append(worker)
    worker.start()


def _on_auto_update_progress(done: int, total: int,
                             progress: QProgressDialog) -> None:
    """自动更新下载进度。"""
    if total > 0:
        progress.setRange(0, total)
        progress.setValue(done)


def _on_auto_update_done(ok: bool, error: str,
                         progress: QProgressDialog, app: QApplication) -> None:
    """自动更新应用完成：成功则退出程序交给更新器重启。"""
    progress.close()
    if ok:
        logger.info("自动更新：更新器已接管，程序即将退出")
        QMessageBox.information(
            None, '软件更新',
            '更新包已就绪，程序即将自动退出并完成更新重启。',
        )
        app.quit()
    else:
        logger.error(f"自动更新失败：{error}")
        QMessageBox.warning(None, '软件更新失败', error)


# ================================================================
#  主函数：创建窗口、创建后端、连接信号
# ================================================================
def _run_settings_only() -> None:
    """只打开设置窗口。

    给启动器用：插件管理里点「设置」时，用 `main.py --settings` 拉起来，
    不启动课表主窗口 / 时间窗口，只显示 SettingsWindow；关窗即退出进程。
    """
    from PySide6.QtWidgets import QApplication
    from schedule_config import ThemeManager, ScheduleDataManager
    from schedule_settings import SettingsWindow

    app: QApplication = QApplication(sys.argv)
    app.setApplicationName('课堂助手 · 电子课表设置')

    class _SignalHub(QObject):
        """最小化的信号中转：设置窗口需要 parent_signal。"""

        backend_signal = Signal(object)

    hub: _SignalHub = _SignalHub()
    theme_manager: ThemeManager = ThemeManager()
    schedule_data: ScheduleDataManager = ScheduleDataManager(
        curriculum_path=theme_manager.curriculum_path,
        timetable_path=theme_manager.timetable_path,
    )
    window: SettingsWindow = SettingsWindow(hub.backend_signal, theme_manager, schedule_data)
    window.standalone = True
    window.resize(1024, 720)
    window.show()
    sys.exit(app.exec())


def main() -> None:
    """
    程序入口函数。
    ------------
    执行顺序：
      1. 配置日志系统
      2. 创建 QApplication
      3. 创建 ThemeManager（读取 INI 配置 → 主题颜色就绪）
      3b. 创建 ScheduleDataManager（读取课程表和时间表 JSON）
      4. 创建各前端窗口（时间窗口、主窗口、全屏时间窗口）
      5. 创建后端实例（TimeManager、ScheduleBackend）
      6. 连接信号与槽
      7. 显示窗口
      8. 启动事件循环
    """
    # --settings：只开设置窗口（启动器插件「设置」按钮用）
    if '--settings' in sys.argv:
        sys.argv.remove('--settings')
        _run_settings_only()
        return

    # ================================================================
    #  第1步：配置日志系统
    # ================================================================
    script_dir: str = app_root()
    log_dir: str = os.path.join(script_dir, 'log')
    os.makedirs(log_dir, exist_ok=True)

    log_filename: str = f"schedule_{datetime.now().strftime('%Y-%m-%d')}.log"
    log_filepath: str = os.path.join(log_dir, log_filename)

    log_format: str = '%(asctime)s [%(levelname)-7s] %(name)s: %(message)s'
    date_format: str = '%Y-%m-%d %H:%M:%S'

    stream_handler: logging.StreamHandler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(logging.INFO)
    stream_handler.setFormatter(ColoredFormatter(log_format, datefmt=date_format))

    file_handler: logging.FileHandler = logging.FileHandler(
        log_filepath, encoding='utf-8'
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(logging.Formatter(log_format, datefmt=date_format))

    root_logger: logging.Logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(stream_handler)
    root_logger.addHandler(file_handler)

    logger: logging.Logger = logging.getLogger('main')
    logger.info(f"日志系统已就绪，日志文件：{log_filepath}")

    # ================================================================
    #  第1.5步：安装目录迁移检查（旧目录 Schedule → Schedule4.0）
    #  ================================================================
    #  4.1.6 起默认安装目录规范化为 ...\Schedule4.0。旧版本自动更新到
    #  本版本后仍运行于 ...\Schedule，此处检测并启动迁移助手：
    #  程序立即退出，由助手在退出后重命名目录、修正注册表/快捷方式，
    #  再从新目录自动重启（仅打包环境 + 旧默认目录时触发）。
    if migrate_install_dir_if_needed():
        logger.info("安装目录迁移助手已接管，程序退出等待迁移完成")
        sys.exit(0)

    # ================================================================
    #  第2步：创建 QApplication
    # ================================================================
    logger.info("正在创建 QApplication...")
    app: QApplication = QApplication(sys.argv)
    # ★ 主窗口、时间窗口都是 Qt.Tool 窗口，Qt 不会把它们计入「最后一个窗口」；
    #   而启动更新提示弹窗是普通窗口，关闭它（点「否」或右上角 ×）会触发
    #   lastWindowClosed → 程序直接退出。这里关闭 Qt 的自动退出行为，
    #   程序退出统一由业务代码显式调用 app.quit()（如关闭课表、更新完成）。
    app.setQuitOnLastWindowClosed(False)
    logger.info("QApplication 创建成功（已关闭「最后窗口关闭自动退出」）")

    # ================================================================
    #  第3步：创建 ThemeManager（读取配置 + 应用主题）
    # ================================================================
    logger.info("正在创建 ThemeManager...")
    theme_manager: ThemeManager = ThemeManager()
    logger.info(f"ThemeManager 创建完成：theme={theme_manager.theme}")

    # ================================================================
    #  第3.5步：清理过期日志（在 ThemeManager 读取 log_retention_days 之后）
    # ================================================================
    LogManager.cleanup_old_logs(log_dir, theme_manager.log_retention_days, logger)

    #  3c. 创建 DebugConfig（读取调试配置，提前创建供显示规则解析使用）
    logger.info("正在创建 DebugConfig...")
    debug_config: DebugConfig = DebugConfig()
    logger.info(f"DebugConfig 创建完成：enabled={debug_config.enabled}")


    #  3d. 解析显示规则：命中则覆盖时间表/课程表路径并写回 INI
    #      「单周 / 双周」显示规则需要单双周校准（基础设置页）作为基准
    logger.info("正在解析显示规则...")
    display_rules: DisplayRulesManager = DisplayRulesManager()

    #  3d-0. 若没有任何显示规则，自动创建一条默认规则（当天到未来十年同一天）
    display_rules.ensure_default_rule(
        curriculum_path=theme_manager.curriculum_path,
        timetable_path=theme_manager.timetable_path,
    )

    resolved = display_rules.resolve_for_today(
        debug_config,
        week_parity=theme_manager.week_parity,
        week_parity_date=theme_manager.week_parity_date,
    )
    if resolved is not None:
        resolved_timetable, resolved_curriculum = resolved
        curriculum_path: str = resolved_curriculum
        timetable_path: str = resolved_timetable
        theme_manager.curriculum_path = curriculum_path
        theme_manager.timetable_path = timetable_path
        display_rules.persist_resolved_paths(curriculum_path, timetable_path)
        logger.info("显示规则解析命中，已切换到对应时间表/课程表")
    else:
        curriculum_path = theme_manager.curriculum_path
        timetable_path = theme_manager.timetable_path
        logger.info("显示规则未命中，沿用默认时间表/课程表")
    logger.info("显示规则解析完成")

    #  3b. 创建 ScheduleDataManager（读取课程表和时间表 JSON）
    logger.info("正在创建 ScheduleDataManager...")
    schedule_data: ScheduleDataManager = ScheduleDataManager(
        curriculum_path=curriculum_path,
        timetable_path=timetable_path,
    )
    logger.info("ScheduleDataManager 创建完成")

    #  3e. 处理换课记录：应用今日换课、清理过期记录
    logger.info("正在处理换课记录...")
    swap_manager: SwapManager = SwapManager()
    swap_manager.process_on_startup(schedule_data.curriculum_data, debug_config)
    logger.info("换课记录处理完成")

    # ================================================================
    #  第4步：创建前端窗口
    #  ★ 启动优化：先创建轻量级的 TimeWindow 并立即显示，
    #  让用户第一时间看到时间；重量级的主窗口延后构造，
    #  避免用户感知到"点了图标没反应"的空白期。
    # ================================================================
    # 4a. 时间窗口（屏幕右上角浮动时钟）— 轻量，优先创建并显示
    logger.info("正在创建 TimeWindow...")
    time_window: TimeWindow = TimeWindow(theme_manager)
    logger.info("TimeWindow 创建完成")

    # ★ 启动优化：立即显示 TimeWindow 并刷新界面，
    # 让用户瞬间看到置顶时间，无需等待主窗口构造完成。
    time_window.show()
    app.processEvents()  # 强制 Qt 立即渲染 TimeWindow
    logger.info("TimeWindow 已提前显示（启动优化：用户可立即看到时间）")

    # 4b. 课表主窗口（课时标签 + 四按钮栏）— 重量级，延后构造
    logger.info("正在创建 ScheduleMainWindow...")
    main_window: ScheduleMainWindow = ScheduleMainWindow(theme_manager, schedule_data, debug_config)
    logger.info("ScheduleMainWindow 创建完成")

    # 4c. 全屏时间窗口（默认隐藏，支持考试/创意模式）
    logger.info("正在创建 FullscreenTimeWindow...")
    fullscreen_window: FullscreenTimeWindow = FullscreenTimeWindow(theme_manager)
    logger.info("FullscreenTimeWindow 创建完成")

    # 4d. 考试模式全屏窗口（默认隐藏）
    logger.info("正在创建 ExamFullscreenWindow...")
    exam_window: ExamFullscreenWindow = ExamFullscreenWindow(theme_manager)
    logger.info("ExamFullscreenWindow 创建完成")

    # ================================================================
    #  第5步：创建后端实例
    # ================================================================
    logger.info("正在创建后端实例...")
    time_manager: TimeManager = TimeManager(debug_config=debug_config)
    backend_handler: ScheduleBackend = ScheduleBackend()
    logger.info("后端实例创建完成")

    # ================================================================
    #  第5.5步：创建翻译网站监测器（每 2.5 小时测试候选翻译网站）
    # ================================================================
    logger.info("正在创建 TranslationMonitor...")
    translation_monitor: TranslationMonitor = TranslationMonitor()
    translation_monitor.start()
    logger.info("TranslationMonitor 已启动（每 2.5 小时自动测试翻译网站）")

    # ================================================================
    #  第6步：连接信号和槽
    #   连接1：TimeManager.time_tick → 置顶时间窗口（订阅者1）
    #   连接2：TimeManager.time_tick → 全屏时间窗口（订阅者2，修复全屏时间bug）
    #   连接3：全屏时间关闭信号 → 隐藏窗口
    #   连接4：主窗口统一信号 → 后端处理器
    # ================================================================

    # ----- 连接1：TimeManager.time_tick → 置顶时间窗口 -----
    logger.info("连接信号：TimeManager.time_tick → TimeWindow.update_time_display()")
    time_manager.time_tick.connect(time_window.update_time_display)

    # ----- 连接2：TimeManager.time_tick → 全屏时间窗口 -----
    logger.info("连接信号：TimeManager.time_tick → FullscreenTimeWindow.update_time_display()")
    time_manager.time_tick.connect(fullscreen_window.update_time_display)

    # ----- 连接2c：TimeManager.time_tick → 考试模式全屏窗口 -----
    logger.info("连接信号：TimeManager.time_tick → ExamFullscreenWindow.update_time_display()")
    time_manager.time_tick.connect(exam_window.update_time_display)

    # ----- 连接2b：TimeManager.time_tick → 主窗口科目标签高亮 -----
    logger.info("连接信号：TimeManager.time_tick → ScheduleMainWindow.update_period_highlight()")
    time_manager.time_tick.connect(main_window.update_period_highlight)

    # ----- TimeManager 启动（不再需要传入 callback）-----
    time_manager.start()
    logger.info("TimeManager 定时器已启动，时间信号广播中")

    # ----- 连接3：全屏时间窗口关闭 → 隐藏 + 恢复 TimeWindow 置顶 -----
    fullscreen_window.close_requested.connect(
        lambda: (
            fullscreen_window.hide(),
            time_window.set_always_on_top(True),
        )
    )

    # ----- 连接3b：考试模式全屏窗口关闭 → 隐藏 + 恢复 TimeWindow 置顶 -----
    exam_window.close_requested.connect(
        lambda: (
            exam_window.hide(),
            time_window.set_always_on_top(True),
        )
    )

    # ----- 连接4：主窗口统一信号 → 后端 -----
    logger.info("连接信号：ScheduleMainWindow.backend_signal → ScheduleBackend")
    main_window.backend_signal.connect(
        lambda msg: backend_handler.handle_action(
            msg, main_window, time_window, fullscreen_window, app,
            exam_window=exam_window,
            subject_window=main_window._subject_window,
        )
    )
    logger.info("统一后端信号已连接")

    # ================================================================
    #  第7步：显示窗口
    #  ★ 注意：TimeWindow 已在第4步提前显示，这里只需显示主窗口
    # ================================================================
    logger.info("正在显示主窗口...")
    main_window.show()
    # 强制处理事件：确保置顶时间窗口和主窗口的内容都真正渲染出来
    app.processEvents()
    # fullscreen_window 默认隐藏，通过全屏时间按钮触发显示
    logger.info("窗口内容已显示")


    # ================================================================
    #  第6.4b步：开机自启动（默认开启，按主配置 autostart 注册到注册表 Run 键）
    #  ★ 延迟到事件循环启动后执行，避免阻塞启动流程；若用户已在设置
    #    关闭自启动，则按配置删除注册表项，保证开关状态一致。
    # ================================================================

    def _init_autostart() -> None:
        """启动后按配置把开机自启动写入注册表 Run 键（默认开启）。"""
        try:
            from schedule_settings import set_autostart_enabled  # noqa: E402
        except ImportError as e:
            logger.warning(f"开机自启动模块加载失败：{e}")
            return
        enabled: bool = bool(getattr(theme_manager, 'autostart', True))
        try:
            set_autostart_enabled(enabled)
            logger.info(f"开机自启动已按配置应用：{'开启' if enabled else '关闭'}")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"应用开机自启动失败（忽略）：{e}")

    QTimer.singleShot(0, _init_autostart)

    # ================================================================
    #  第6.5步：延迟初始化 KnotLink 桥接（窗口内容显示后再进行）
    # ================================================================
    logger.info("KnotLink 桥接已安排，将在窗口内容显示后初始化...")

    def _init_knotlink() -> None:
        """窗口内容显示后初始化 KnotLink 桥接，避免阻塞启动流程。"""
        logger.info("正在初始化 KnotLink 桥接...")
        KnotLinkBridge.setup(
            time_manager=time_manager,
            schedule_data=schedule_data,
            main_window=main_window,
            debug_config=debug_config,
        )
        logger.info("KnotLink 桥接初始化完成")

    QTimer.singleShot(0, _init_knotlink)

    # ================================================================
    #  第6.6步：延迟初始化 MSP 桥接（课表节点随程序一起启动）
    #  ★ 课表在这里同时成为 MSP 网络里的「功能提供方」和「信号发出方」：
    #      接口 3 个：get-lesson-state / get-today-schedule / swap-course
    #      信号 2 个：schedule.class.start / schedule.class.end
    #    上下课信号的触发时间取自程序**当前正在使用的那一份时间表**
    #    （由 Display_Rules 按日期解析得到），不硬编码。
    #  ★ MSP SDK 是可选依赖：未安装时 msp_bridge 内部静默降级，
    #    课表功能完全不受影响。
    # ================================================================
    logger.info("MSP 桥接已安排，将在窗口内容显示后初始化...")

    def _init_msp() -> None:
        """窗口内容显示后初始化 MSP 桥接，避免阻塞启动流程。"""
        logger.info("正在初始化 MSP 桥接...")
        MSPBridge.setup(
            time_manager=time_manager,
            schedule_data=schedule_data,
            main_window=main_window,
            debug_config=debug_config,
        )
        logger.info("MSP 桥接初始化完成")

    QTimer.singleShot(0, _init_msp)

    # ================================================================
    #  第7步：延迟启动自动更新检查（5 秒后，后台线程，不阻塞启动）
    # ================================================================
    QTimer.singleShot(5000, lambda: _start_update_check(theme_manager, app))

    logger.info("进入事件循环")

    # ================================================================
    #  第8步：启动事件循环
    # ================================================================
    exit_code: int = app.exec()
    logger.info(f"事件循环已退出（exit_code={exit_code}），程序结束")

    # ================================================================
    #  第9步：收尾 — 断开 KnotLink 连接并结束后台重连线程
    #  ★ 事件循环退出后必须显式收尾：后台连接线程仍是活的，
    #    且 SDK 的 socket 需要 disconnect() 才会正常关闭。
    # ================================================================
    try:
        KnotLinkBridge.teardown()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"KnotLink 桥接清理失败（忽略）：{e}")

    # ---- 收尾：关闭 MSP 节点（撤销声明文件、断开所有连接）----
    #  ★ MSP 0.1.0 的节点 stop 后不可再次 start（心跳线程不会复活），
    #    所以这里是进程退出前的一次性收尾。
    try:
        MSPBridge.teardown()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"MSP 桥接清理失败（忽略）：{e}")

    sys.exit(exit_code)


# ================================================================
#  程序入口
# ================================================================
if __name__ == "__main__":
    main()