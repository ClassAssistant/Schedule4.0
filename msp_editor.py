"""MSP 自定义工具 / 信号编辑器（点选优先，适配一体机）。

界面分三块：
    左侧  表单：基本信息 / 字段表 / 触发条件 / 实现
    右侧  点选面板：数据源字段、函数、常用片段（点一下就插入到当前输入框）
    底部  试运行 / 保存 / 取消

所有控件高度 ≥ 40px，主要按钮 48px，触摸屏上容易点中。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
    QAbstractItemView, QHeaderView, QSpinBox,
)

from msp_catalog import (TRIGGER_LABELS, TRIGGER_TYPES, TYPE_LABELS,
                         validate_item)


# ==================== 点选面板的数据 ====================

FIELD_CHIPS: List[tuple] = [
    ('当前时间', [
        ('schedule.now.time', '现在几点'),
        ('schedule.now.date', '今天日期'),
        ('schedule.now.weekday', '星期'),
        ('schedule.state', '上课/课间/放学'),
    ]),
    ('课时', [
        ('schedule.current()', '当前这节课'),
        ('schedule.next(1)', '下一节课'),
        ('schedule.previous()', '上一节课'),
        ('schedule.lessons()', '今天全部课时'),
        ('schedule.lessons(args.day)', '指定星期的课时'),
    ]),
    ('课时字段', [
        ('.subject', '科目'),
        ('.period', '第几节'),
        ('.start', '开始时间'),
        ('.end', '结束时间'),
        ('.minutes', '时长（分钟）'),
        ('.is_current', '是否正在上'),
        ('.is_done', '是否已上完'),
    ]),
    ('参数', [
        ('args.', '调用方传的参数'),
    ]),
]

FUNCTION_CHIPS: List[tuple] = [
    ('集合', ['filter(lessons, l => )', 'map(lessons, l => )',
              'count(lessons)', 'sum(lessons, l => l.minutes)',
              'sortBy(lessons, l => l.start)', 'indexWhere(lessons, l => )']),
    ('时间', ['minutesBetween(schedule.now.time, )', 'fmt(, "HH:mm")',
              'addDays(schedule.now.date, 1)', 'parseTime("")']),
    ('杂项', ['coalesce(, "")', 'len()', 'first()', 'last()',
              'upper()', 'lower()', 'round(, 0)']),
]

SNIPPETS: List[tuple] = [
    ('下一节的科目', 'schedule.next(1)?.subject ?? ""'),
    ('距下一节分钟', 'minutesBetween(schedule.now.time, schedule.next(1).start)'),
    ('今天的节数', 'count(schedule.lessons())'),
    ('某科目节数', 'count(filter(schedule.lessons(), l => l.subject == args.subject))'),
    ('现在是否上课', 'schedule.state == "in_class"'),
]


class _Chip(QPushButton):
    """可点的小胶囊按钮。"""

    def __init__(self, text: str, tip: str = '') -> None:
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)  # type: ignore
        self.setMinimumHeight(40)
        self.setToolTip(tip or text)
        self.setFont(QFont('Consolas', 10))


class _Collapsible(QWidget):
    """可折叠的一组按钮：点标题展开/收起。"""

    def __init__(self, title: str, expanded: bool = False,
                 columns: int = 2) -> None:
        super().__init__()
        self._title = title
        self._columns = columns
        self._expanded = expanded
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._header = QPushButton()
        self._header.setCursor(Qt.PointingHandCursor)  # type: ignore
        self._header.setMinimumHeight(40)
        self._header.setCheckable(True)
        self._header.setChecked(expanded)
        self._header.setStyleSheet(
            'QPushButton { text-align: left; padding-left: 10px; border: none;'
            ' background: transparent; opacity: 0.75; }'
            'QPushButton:hover { background: rgba(19,112,243,0.10); border-radius: 8px; }')
        self._header.clicked.connect(self._toggle)
        layout.addWidget(self._header)

        self._content = QWidget()
        self._content.setStyleSheet('background: transparent;')
        self._grid = QGridLayout(self._content)
        self._grid.setContentsMargins(4, 2, 0, 6)
        self._grid.setSpacing(6)
        layout.addWidget(self._content)
        self._refresh()

    def add(self, widget: QWidget) -> None:
        index = self._grid.count()
        self._grid.addWidget(widget, index // self._columns, index % self._columns)

    def _toggle(self) -> None:
        self._expanded = self._header.isChecked()
        self._content.setVisible(self._expanded)
        self._refresh()

    def _refresh(self) -> None:
        arrow = '▾' if self._expanded else '▸'
        self._header.setText(f'{arrow}  {self._title}')
        self._content.setVisible(self._expanded)


class MspSpecEditor(QDialog):
    """工具 / 信号编辑器。"""

    def __init__(self, kind: str, spec: Optional[Dict],
                 theme_manager: Any = None, parent: Optional[QWidget] = None,
                 allow_builtin_edit: bool = True) -> None:
        super().__init__(parent)
        self._theme = theme_manager
        self._kind = kind
        self._spec: Dict[str, Any] = dict(spec or {})
        self._builtin: bool = self._spec.get('kind') == 'builtin'
        self._target: Optional[Any] = None       # 当前插入目标（QLineEdit/PlainTextEdit）
        self._field_rows: List[Dict[str, Any]] = []
        self._return_editors: Dict[str, QLineEdit] = {}

        self.setWindowTitle(('功能' if kind == 'tool' else '信号') +
                            ('设置' if self._builtin else '编辑'))
        self.setMinimumSize(1180, 860)
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowTitleHint)  # type: ignore
        self._build()

    def showEvent(self, event) -> None:  # noqa: D401, ANN001
        """打开就全屏（一体机上没有多余的窗口边框，点选区域更大）。"""
        super().showEvent(event)
        if not self.isFullScreen():
            self.showFullScreen()

    # ---------- 配色 ----------

    def _colors(self) -> tuple:
        dark = bool(self._theme and getattr(self._theme, 'theme', '') == 'darkcolor')
        fc = getattr(self._theme, 'font_color', '#212121') if self._theme else '#212121'
        bg = '#252526' if dark else '#FAFAFA'
        panel = '#2d2d2d' if dark else '#FFFFFF'
        border = 'rgba(255,255,255,0.14)' if dark else 'rgba(0,0,0,0.12)'
        return fc, bg, panel, border

    def _field_style(self) -> str:
        fc, _bg, panel, border = self._colors()
        return (f'QLineEdit, QPlainTextEdit {{ color: {fc}; background: {panel};'
                f' border: 1px solid {border}; border-radius: 8px; padding: 8px 12px;'
                f' font-size: 14px; }}'
                f'QLineEdit:focus, QPlainTextEdit:focus {{ border-color: #2196F3; }}')

    # ---------- 构建 ----------

    def _build(self) -> None:
        fc, bg, panel, border = self._colors()
        self.setStyleSheet(f'QDialog {{ background: {bg}; }}')

        outer = QHBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(14)

        # ---- 左：表单 ----
        left = QVBoxLayout()
        left.setSpacing(12)

        form_scroll = QScrollArea()
        form_scroll.setWidgetResizable(True)
        form_scroll.setFrameShape(QFrame.NoFrame)  # type: ignore
        form_scroll.setStyleSheet('background: transparent; border: none;')
        form = QWidget()
        form.setStyleSheet('background: transparent;')
        form_layout = QVBoxLayout(form)
        form_layout.setContentsMargins(0, 0, 6, 0)
        form_layout.setSpacing(9)

        form_layout.addWidget(self._section('基本信息'))
        self._name_edit = QLineEdit(str(self._spec.get('name') or ''))
        self._name_edit.setPlaceholderText('例如 get-next-class（英文，用于对端调用）')
        self._name_edit.setMinimumHeight(42)
        self._name_edit.setStyleSheet(self._field_style())
        self._name_edit.setEnabled(not self._builtin)
        name_row = QHBoxLayout()
        name_row.setSpacing(12)
        name_col = QVBoxLayout()
        name_col.setSpacing(4)
        name_col.addWidget(self._label('名称'))
        name_col.addWidget(self._name_edit)
        desc_col = QVBoxLayout()
        desc_col.setSpacing(4)
        desc_col.addWidget(self._label('说明'))
        name_row.addLayout(name_col, 1)
        name_row.addLayout(desc_col, 2)
        form_layout.addLayout(name_row)

        self._desc_edit = QLineEdit(str(self._spec.get('desc') or ''))
        self._desc_edit.setPlaceholderText('一句话说明这个工具做什么')
        self._desc_edit.setMinimumHeight(42)
        self._desc_edit.setStyleSheet(self._field_style())
        desc_col.addWidget(self._desc_edit)

        if self._kind == 'signal':
            form_layout.addWidget(self._section('触发条件'))
            form_layout.addWidget(self._build_trigger_ui())

        fields_key = 'payload' if self._kind == 'signal' else 'inputs'
        title = '消息数据（广播出去的内容）' if self._kind == 'signal' else '输入参数'
        form_layout.addWidget(self._section(title))
        self._fields_table = self._make_table(['名称', '类型', '必填', '默认值', '说明', ''])
        self._load_fields(self._spec.get(fields_key) or [])
        form_layout.addWidget(self._fields_table)
        add_field = QPushButton('＋ 添加' + ('字段' if self._kind == 'signal' else '参数'))
        add_field.setMinimumHeight(44)
        add_field.setCursor(Qt.PointingHandCursor)  # type: ignore
        add_field.setStyleSheet(self._primary_style(False))
        add_field.clicked.connect(lambda: self._add_field_row())
        form_layout.addWidget(add_field)

        if self._kind == 'tool':
            form_layout.addWidget(self._section('输出字段（返回给调用方）'))
            self._output_table = self._make_table(['名称', '类型', '说明', ''])
            self._load_fields(self._spec.get('output') or [], key='output')
            form_layout.addWidget(self._output_table)
            add_out = QPushButton('＋ 添加输出字段')
            add_out.setMinimumHeight(44)
            add_out.setCursor(Qt.PointingHandCursor)  # type: ignore
            add_out.setStyleSheet(self._primary_style(False))
            add_out.clicked.connect(lambda: self._add_field_row(key='output'))
            form_layout.addWidget(add_out)

        form_layout.addWidget(self._section('实现（点右侧插入，不用手打）'))
        self._steps_group = _Collapsible('高级：中间变量（一般用不到）', expanded=False, columns=1)
        self._steps_edit = QPlainTextEdit()
        self._steps_edit.setFixedHeight(96)
        self._steps_edit.setPlaceholderText('lessons = schedule.lessons()\nhits = filter(lessons, l => l.subject == args.subject)')
        existing_steps = (self._spec.get('impl') or {}).get('steps') or []
        self._steps_edit.setPlainText('\n'.join(
            f"{step.get('let')} = {step.get('expr')}" for step in existing_steps
            if isinstance(step, dict) and step.get('let')))
        self._steps_edit.setStyleSheet(self._field_style())
        self._steps_edit.cursorPositionChanged.connect(
            lambda: self._set_target(self._steps_edit))
        self._steps_group.add(self._steps_edit)
        form_layout.addWidget(self._steps_group)

        form_layout.addWidget(self._label('返回字段的取值'))
        self._return_box = QWidget()
        self._return_box.setStyleSheet('background: transparent;')
        self._return_layout = QVBoxLayout(self._return_box)
        self._return_layout.setContentsMargins(0, 0, 0, 0)
        self._return_layout.setSpacing(8)
        form_layout.addWidget(self._return_box)
        self._test_args_group = _Collapsible('试运行参数（可留空用默认值）', expanded=False, columns=1)
        self._test_args_box = QWidget()
        self._test_args_box.setStyleSheet('background: transparent;')
        self._test_args_layout = QVBoxLayout(self._test_args_box)
        self._test_args_layout.setContentsMargins(0, 0, 0, 0)
        self._test_args_layout.setSpacing(8)
        self._test_args_group.add(self._test_args_box)
        form_layout.addWidget(self._test_args_group)
        self._rebuild_return_rows()

        form_layout.addStretch()
        form_scroll.setWidget(form)
        left.addWidget(form_scroll, 1)

        # ---- 右：点选面板 ----
        right = QWidget()
        right.setFixedWidth(360)
        right.setStyleSheet(
            f'QWidget {{ background: transparent; }}')
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)  # type: ignore
        right_scroll.setStyleSheet('background: transparent; border: none;')
        chips_host = QWidget()
        chips_host.setStyleSheet('background: transparent;')
        chips_layout = QVBoxLayout(chips_host)
        chips_layout.setContentsMargins(0, 0, 6, 0)
        chips_layout.setSpacing(6)

        # 常用片段默认展开，其余分组收起，面板只有几行标题
        snippet_group = _Collapsible('常用片段', expanded=True)
        for label, expr in SNIPPETS:
            snippet_group.add(self._make_chip(label, expr))
        chips_layout.addWidget(snippet_group)

        for group_index, (group_name, items) in enumerate(FIELD_CHIPS):
            group = _Collapsible(group_name, expanded=(group_index == 0))
            for expr, tip in items:
                group.add(self._make_chip(tip or expr, expr))
            chips_layout.addWidget(group)

        for group_name, items in FUNCTION_CHIPS:
            group = _Collapsible('函数 · ' + group_name, expanded=False, columns=1)
            for expr in items:
                group.add(self._make_chip(expr, expr))
            chips_layout.addWidget(group)

        chips_layout.addStretch()
        right_scroll.setWidget(chips_host)
        right_layout.addWidget(right_scroll, 1)
        left_widget = QWidget()
        left_widget.setLayout(left)
        outer.addWidget(left_widget, 1)
        outer.addWidget(right)

        # ---- 底部按钮 ----
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        self._test_btn = QPushButton('试运行')
        self._test_btn.setMinimumSize(140, 48)
        self._test_btn.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))  # type: ignore
        self._test_btn.setCursor(Qt.PointingHandCursor)  # type: ignore
        self._test_btn.setStyleSheet(self._primary_style(False))
        self._test_btn.clicked.connect(self._run_test)
        bottom.addWidget(self._test_btn)

        self._result_label = QLabel('')
        self._result_label.setWordWrap(True)
        self._result_label.setStyleSheet(f'color: {fc}; opacity: 0.75;')
        bottom.addWidget(self._result_label, 1)

        cancel = QPushButton('取消')
        save = QPushButton('保存')
        for btn, primary in ((cancel, False), (save, True)):
            btn.setMinimumSize(130, 48)
            btn.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))  # type: ignore
            btn.setCursor(Qt.PointingHandCursor)  # type: ignore
            btn.setStyleSheet(self._primary_style(primary))
        cancel.clicked.connect(self.reject)
        save.setDefault(True)
        save.clicked.connect(self._on_save)
        bottom.addWidget(cancel)
        bottom.addWidget(save)
        left.addLayout(bottom)

    # ---------- 小工具 ----------

    def _section(self, text: str) -> QLabel:
        fc, *_ = self._colors()
        label = QLabel(text)
        label.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))  # type: ignore
        label.setStyleSheet(f'color: {fc}; opacity: 0.85; margin-top: 6px;')
        return label

    def _label(self, text: str) -> QLabel:
        fc, *_ = self._colors()
        label = QLabel(text)
        label.setStyleSheet(f'color: {fc}; opacity: 0.6; font-size: 12px;')
        return label

    def _primary_style(self, primary: bool) -> str:
        fc, _bg, _panel, _border = self._colors()
        if primary:
            return ('QPushButton { background: #1370F3; color: #FFFFFF; border: none;'
                    ' border-radius: 10px; } QPushButton:hover { background: #0B5BCB; }')
        return (f'QPushButton {{ background: transparent; color: {fc};'
                f' border: 1px solid {fc}; border-radius: 10px; opacity: 0.75; }}'
                f'QPushButton:hover {{ background: rgba(19,112,243,0.12); }}')

    def _make_chip(self, label: str, insert_text: str) -> QPushButton:
        chip = _Chip(label, insert_text)
        chip.setMaximumWidth(300)
        chip.setStyleSheet(self._primary_style(False))
        chip.clicked.connect(lambda _=False, t=insert_text: self._insert(t))
        return chip

    def _make_table(self, headers: List[str]) -> QTableWidget:
        table = QTableWidget()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setShowGrid(False)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)  # type: ignore
        table.setSelectionMode(QAbstractItemView.NoSelection)  # type: ignore
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        for index in range(len(headers)):
            header.setSectionResizeMode(index, QHeaderView.Fixed)  # type: ignore
        table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)  # type: ignore
        table.setFixedHeight(44 + 46 * max(1, table.rowCount()) + 4)
        widths = {3: [170, 110, 70, 110, 220, 80], 4: [170, 110, 260, 80]}
        for index, width in enumerate(widths.get(len(headers), [])):
            table.setColumnWidth(index, width)
        return table

    # ---------- 字段表 ----------

    def _load_fields(self, fields: List[Dict[str, Any]], key: str = 'inputs') -> None:
        table = self._fields_table if key == 'inputs' else self._output_table
        table.setRowCount(0)
        for field in fields:
            self._append_field(table, field, key)

    def _append_field(self, table: QTableWidget, field: Dict[str, Any],
                      key: str) -> None:
        fc, *_ = self._colors()
        row = table.rowCount()
        table.insertRow(row)
        table.setRowHeight(row, 46)

        name_edit = QLineEdit(str(field.get('name') or ''))
        name_edit.setMinimumHeight(34)
        name_edit.setStyleSheet(self._field_style())
        table.setCellWidget(row, 0, name_edit)

        type_combo = QComboBox()
        for type_key, label in TYPE_LABELS.items():
            type_combo.addItem(label, type_key)
        current = str(field.get('type') or 'string')
        index = type_combo.findData(current)
        if index >= 0:
            type_combo.setCurrentIndex(index)
        type_combo.setMinimumHeight(34)
        table.setCellWidget(row, 1, type_combo)

        if key != 'output':
            required = QCheckBox('必填')
            required.setChecked(bool(field.get('required')))
            required.setStyleSheet(f'color: {fc};')
            table.setCellWidget(row, 2, required)
            default_edit = QLineEdit(str(field.get('default') if field.get('default') is not None else ''))
            default_edit.setMinimumHeight(34)
            default_edit.setStyleSheet(self._field_style())
            table.setCellWidget(row, 3, default_edit)
            desc_edit = QLineEdit(str(field.get('desc') or ''))
            desc_edit.setMinimumHeight(34)
            desc_edit.setStyleSheet(self._field_style())
            table.setCellWidget(row, 4, desc_edit)
            del_col = 5
        else:
            desc_edit = QLineEdit(str(field.get('desc') or ''))
            desc_edit.setMinimumHeight(34)
            desc_edit.setStyleSheet(self._field_style())
            table.setCellWidget(row, 2, desc_edit)
            del_col = 3

        remove = QPushButton('删除')
        remove.setMinimumHeight(34)
        remove.setStyleSheet(self._primary_style(False))
        remove.setCursor(Qt.PointingHandCursor)  # type: ignore
        remove.clicked.connect(lambda _=False, t=table, r=row: self._remove_row(t, r))
        table.setCellWidget(row, del_col, remove)
        table.setFixedHeight(44 + 46 * max(1, table.rowCount()) + 4)

    def _remove_row(self, table: QTableWidget, row: int) -> None:
        table.removeRow(row)
        # 重新绑定删除按钮，避免行号错位
        self._rebind_rows(table)

    def _rebind_rows(self, table: QTableWidget) -> None:
        if table is self._fields_table:
            fields = self._collect_fields('inputs' if self._kind == 'tool' else 'payload')
            self._load_fields(fields, 'inputs')
        else:
            self._load_fields(self._collect_fields('output'), 'output')

    def _add_field_row(self, key: str = '') -> None:
        if not key:
            key = 'payload' if self._kind == 'signal' else 'inputs'
        table = self._fields_table if key == 'inputs' else self._output_table
        field: Dict[str, Any] = {'name': '', 'type': 'string', 'desc': ''}
        if key != 'output':
            field['required'] = False
            field['default'] = ''
        self._append_field(table, field, key)
        self._rebuild_return_rows()

    def _collect_fields(self, key: str) -> List[Dict[str, Any]]:
        table = (self._output_table if key == 'output' else self._fields_table)
        out: List[Dict[str, Any]] = []
        for row in range(table.rowCount()):
            name_widget = table.cellWidget(row, 0)
            name = name_widget.text().strip() if isinstance(name_widget, QLineEdit) else ''
            if not name:
                continue
            type_combo = table.cellWidget(row, 1)
            type_key = type_combo.currentData() if isinstance(type_combo, QComboBox) else 'string'
            field: Dict[str, Any] = {'name': name, 'type': type_key}
            if key == 'output':
                desc = table.cellWidget(row, 2)
                field['desc'] = desc.text().strip() if isinstance(desc, QLineEdit) else ''
            else:
                required = table.cellWidget(row, 2)
                field['required'] = bool(required.isChecked()) if isinstance(required, QCheckBox) else False
                default = table.cellWidget(row, 3)
                text = default.text().strip() if isinstance(default, QLineEdit) else ''
                if text:
                    field['default'] = text
                desc = table.cellWidget(row, 4)
                field['desc'] = desc.text().strip() if isinstance(desc, QLineEdit) else ''
            out.append(field)
        return out

    # ---------- 触发条件 ----------

    def _build_trigger_ui(self) -> QWidget:
        host = QWidget()
        host.setStyleSheet('background: transparent;')
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self._trigger_combo = QComboBox()
        for trigger_type in TRIGGER_TYPES:
            self._trigger_combo.addItem(TRIGGER_LABELS.get(trigger_type, trigger_type),
                                        trigger_type)
        trigger = self._spec.get('trigger') or {}
        index = self._trigger_combo.findData(str(trigger.get('type') or 'at_time'))
        if index >= 0:
            self._trigger_combo.setCurrentIndex(index)
        self._trigger_combo.setMinimumHeight(44)
        layout.addWidget(self._trigger_combo)

        self._time_row = QWidget()
        self._time_row.setStyleSheet('background: transparent;')
        time_layout = QHBoxLayout(self._time_row)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(8)
        self._time_edit = QLineEdit(str(trigger.get('time') or ''))
        self._time_edit.setPlaceholderText('HH:MM')
        self._time_edit.setMinimumHeight(44)
        self._time_edit.setStyleSheet(self._field_style())
        time_layout.addWidget(self._time_edit)
        for preset in ('08:00', '10:15', '12:00', '18:00', '23:00'):
            chip = QPushButton(preset)
            chip.setMinimumSize(78, 40)
            chip.setCursor(Qt.PointingHandCursor)  # type: ignore
            chip.setStyleSheet(self._primary_style(False))
            chip.clicked.connect(lambda _=False, t=preset: self._time_edit.setText(t))
            time_layout.addWidget(chip)
        layout.addWidget(self._time_row)

        self._period_row = QWidget()
        self._period_row.setStyleSheet('background: transparent;')
        period_layout = QHBoxLayout(self._period_row)
        period_layout.setContentsMargins(0, 0, 0, 0)
        period_layout.setSpacing(8)
        period_layout.addWidget(self._label('第几节（0 表示任意一节）'))
        self._period_spin = QSpinBox()
        self._period_spin.setRange(0, 20)
        self._period_spin.setValue(int(trigger.get('period') or 0))
        self._period_spin.setMinimumHeight(44)
        period_layout.addWidget(self._period_spin)
        layout.addWidget(self._period_row)

        self._trigger_combo.currentIndexChanged.connect(self._sync_trigger_visibility)
        self._sync_trigger_visibility()
        return host

    def _sync_trigger_visibility(self) -> None:
        ttype = self._trigger_combo.currentData() if hasattr(self, '_trigger_combo') else 'at_time'
        self._time_row.setVisible(ttype in ('at_time', 'day_start'))
        self._period_row.setVisible(ttype in ('lesson_start', 'lesson_end'))

    # ---------- 返回字段 ----------

    def _rebuild_test_args(self) -> None:
        """工具试运行用的参数输入框（每个输入参数一行）。"""
        while self._test_args_layout.count():
            item = self._test_args_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._test_args: Dict[str, QLineEdit] = {}
        if self._kind != 'tool':
            return
        fields = self._collect_fields('inputs')
        if not fields:
            return
        for field in fields:
            row = QWidget()
            row.setStyleSheet('background: transparent;')
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            tag = QLabel(field['name'])
            tag.setFixedWidth(120)
            tag.setFont(QFont('Consolas', 11))
            tag.setStyleSheet(f"color: {self._colors()[0]};")
            layout.addWidget(tag)
            edit = QLineEdit()
            edit.setMinimumHeight(42)
            edit.setPlaceholderText(str(field.get('desc') or ''))
            edit.setStyleSheet(self._field_style())
            layout.addWidget(edit, 1)
            self._test_args[field['name']] = edit
            self._test_args_layout.addWidget(row)

    def _rebuild_return_rows(self) -> None:
        while self._return_layout.count():
            item = self._return_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._return_editors = {}

        fields = self._collect_fields('payload' if self._kind == 'signal' else 'output')
        impl_return = (self._spec.get('impl') or {}).get('return') or {}
        if not fields:
            hint = self._label('先在上面添加输出字段/消息字段，这里会出现对应的输入框')
            self._return_layout.addWidget(hint)
            return
        for field in fields:
            row = QWidget()
            row.setStyleSheet('background: transparent;')
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(8)
            tag = QLabel(field['name'])
            tag.setFixedWidth(120)
            tag.setFont(QFont('Consolas', 11))
            tag.setStyleSheet(f"color: {self._colors()[0]};")
            layout.addWidget(tag)
            edit = QLineEdit(str(impl_return.get(field['name']) or ''))
            edit.setMinimumHeight(42)
            edit.setPlaceholderText('点右边的按钮插入，或直接写表达式')
            edit.setStyleSheet(self._field_style())
            edit.cursorPositionChanged.connect(lambda e=edit: self._set_target(e))
            layout.addWidget(edit, 1)
            self._return_editors[field['name']] = edit
            self._return_layout.addWidget(row)
        self._rebuild_test_args()

    # ---------- 插入 ----------

    def _set_target(self, widget: Any) -> None:
        self._target = widget

    def _insert(self, text: str) -> None:
        target = self._target
        if target is None:
            target = next(iter(self._return_editors.values()), None) or self._steps_edit
        if isinstance(target, QLineEdit):
            target.insert(text)
            target.setFocus()
        elif isinstance(target, QPlainTextEdit):
            target.textCursor().insertText(text)
            target.setFocus()

    # ---------- 试运行 ----------

    def _run_test(self) -> None:
        from msp_engine import run_signal, run_tool

        spec = self.result_spec()
        errors = validate_item(spec, self._kind)
        if errors:
            self._result_label.setText('❌ ' + '；'.join(errors))
            return

        schedule_data = getattr(self, '_schedule_data', None)
        if schedule_data is None:
            self._result_label.setText('⚠️ 试运行需要课表数据（在设置窗口里打开才有）')
            return

        if self._kind == 'tool':
            result = run_tool(spec, self._collect_test_args(), schedule_data)
        else:
            event = {'type': spec.get('trigger', {}).get('type', 'at_time'),
                     'trigger_time': self._time_edit.text().strip()
                     if hasattr(self, '_time_edit') else ''}
            result = run_signal(spec, event, schedule_data)
        import json
        text = json.dumps(result, ensure_ascii=False)
        self._result_label.setText(('✅ ' if result.get('status') == 'ok' else '❌ ') + text)

    def _collect_test_args(self) -> Dict[str, Any]:
        args: Dict[str, Any] = {}
        for field in self._collect_fields('inputs'):
            name = field['name']
            editor = self._test_args.get(name)
            if isinstance(editor, QLineEdit) and editor.text().strip():
                args[name] = editor.text().strip()
        return args

    # ---------- 保存 ----------

    def _on_save(self) -> None:
        spec = self.result_spec()
        errors = validate_item(spec, self._kind)
        if errors:
            QMessageBox.warning(self, '还差一点', '\n'.join(errors))
            return
        self.accept()

    def result_spec(self) -> Dict[str, Any]:
        spec: Dict[str, Any] = dict(self._spec)
        if not self._builtin:
            spec['name'] = self._name_edit.text().strip()
        spec['desc'] = self._desc_edit.text().strip()
        spec['kind'] = 'builtin' if self._builtin else 'declarative'
        spec.setdefault('enabled', True)

        if self._kind == 'signal':
            trigger_type = self._trigger_combo.currentData()
            trigger: Dict[str, Any] = {'type': trigger_type}
            if trigger_type in ('at_time', 'day_start'):
                trigger['time'] = self._time_edit.text().strip()
            if trigger_type in ('lesson_start', 'lesson_end'):
                period = self._period_spin.value()
                if period > 0:
                    trigger['period'] = period
            spec['trigger'] = trigger
            spec['payload'] = self._collect_fields('payload')
        else:
            spec['inputs'] = self._collect_fields('inputs')
            spec['output'] = self._collect_fields('output')

        steps: List[Dict[str, str]] = []
        for line in self._steps_edit.toPlainText().splitlines():
            text = line.strip()
            if not text or '=' not in text:
                continue
            name, expr = text.split('=', 1)
            name = name.strip()
            expr = expr.strip()
            if name and expr:
                steps.append({'let': name, 'expr': expr})
        returns: Dict[str, str] = {}
        for name, editor in self._return_editors.items():
            text = editor.text().strip()
            if text:
                returns[name] = text
        impl: Dict[str, Any] = {}
        if steps:
            impl['steps'] = steps
        if returns:
            impl['return'] = returns
        spec['impl'] = impl
        return spec

class MspImportDialog(QDialog):
    """导入预览：逐项勾选 + 冲突策略。"""

    def __init__(self, bundle: Dict[str, Any], theme_manager: Any = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._theme = theme_manager
        self._bundle = bundle
        self._checks: List[Any] = []
        self.setWindowTitle('导入工具 / 信号')
        self.setMinimumSize(720, 560)
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowTitleHint)  # type: ignore
        self._build()

    def _build(self) -> None:
        dark = bool(self._theme and getattr(self._theme, 'theme', '') == 'darkcolor')
        fc = getattr(self._theme, 'font_color', '#212121') if self._theme else '#212121'
        bg = '#252526' if dark else '#FAFAFA'
        self.setStyleSheet(f'QDialog {{ background: {bg}; }}')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)

        title = QLabel(f"来自 {self._bundle.get('source', {}).get('app', '未知来源')} 的定义")
        title.setFont(QFont('Microsoft YaHei', 14, QFont.Bold))  # type: ignore
        title.setStyleSheet(f'color: {fc};')
        layout.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)  # type: ignore
        host = QWidget()
        host.setStyleSheet('background: transparent;')
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 6, 0)
        host_layout.setSpacing(6)

        for key, label in (('tools', '功能'), ('signals', '信号')):
            items = self._bundle.get(key) or []
            if not items:
                continue
            header = QLabel(label)
            header.setStyleSheet(f'color: {fc}; opacity: 0.6;')
            host_layout.addWidget(header)
            for item in items:
                name = str(item.get('name') or '')
                box = QCheckBox(f"{name} — {item.get('desc') or ''}")
                box.setChecked(True)
                box.setMinimumHeight(40)
                box.setStyleSheet(f'color: {fc};')
                box.setProperty('item_kind', 'signal' if key == 'signals' else 'tool')
                box.setProperty('item_name', name)
                host_layout.addWidget(box)
                self._checks.append(box)
        host_layout.addStretch()
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)

        conflict_row = QHBoxLayout()
        conflict_row.setSpacing(8)
        conflict_label = QLabel('同名时：')
        conflict_label.setStyleSheet(f'color: {fc};')
        conflict_row.addWidget(conflict_label)
        self._conflict = QComboBox()
        self._conflict.addItem('跳过', 'skip')
        self._conflict.addItem('覆盖', 'overwrite')
        self._conflict.addItem('重命名', 'rename')
        self._conflict.setMinimumHeight(42)
        conflict_row.addWidget(self._conflict)
        conflict_row.addStretch()
        layout.addLayout(conflict_row)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton('取消')
        ok = QPushButton('导入选中项')
        for btn, primary in ((cancel, False), (ok, True)):
            btn.setMinimumSize(140, 48)
            btn.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))  # type: ignore
            if primary:
                btn.setStyleSheet('QPushButton { background: #1370F3; color: #fff;'
                                  ' border: none; border-radius: 10px; }')
            else:
                btn.setStyleSheet(f'QPushButton {{ color: {fc}; border: 1px solid {fc};'
                                  ' border-radius: 10px; background: transparent; }')
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    def conflict_mode(self) -> str:
        return str(self._conflict.currentData())

    def selected_bundle(self) -> Dict[str, Any]:
        chosen = {(c.property('item_kind'), c.property('item_name'))
                  for c in self._checks if c.isChecked()}
        out = dict(self._bundle)
        out['tools'] = [t for t in (self._bundle.get('tools') or [])
                        if ('tool', str(t.get('name'))) in chosen]
        out['signals'] = [s for s in (self._bundle.get('signals') or [])
                          if ('signal', str(s.get('name'))) in chosen]
        return out

class MspTemplateDialog(QDialog):
    """模板参数：全部用下拉/预设，最多填一行文字。"""

    def __init__(self, template: Dict[str, Any], subjects: Optional[List[str]] = None,
                 theme_manager: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._template = template
        self._subjects = subjects or []
        self._theme = theme_manager
        self._editors: Dict[str, Any] = {}
        self.setWindowTitle(str(template.get('title') or '添加'))
        self.setMinimumSize(560, 380)
        self.setWindowFlags(Qt.Window | Qt.WindowCloseButtonHint | Qt.WindowTitleHint)  # type: ignore
        self._build()

    def _colors(self) -> tuple:
        dark = bool(self._theme and getattr(self._theme, 'theme', '') == 'darkcolor')
        fc = getattr(self._theme, 'font_color', '#212121') if self._theme else '#212121'
        bg = '#252526' if dark else '#FAFAFA'
        panel = '#2d2d2d' if dark else '#FFFFFF'
        border = 'rgba(255,255,255,0.14)' if dark else 'rgba(0,0,0,0.12)'
        return fc, bg, panel, border

    def _field_style(self) -> str:
        fc, _bg, panel, border = self._colors()
        return (f'QLineEdit, QComboBox {{ color: {fc}; background: {panel};'
                f' border: 1px solid {border}; border-radius: 8px; padding: 8px 12px;'
                f' font-size: 14px; min-height: 26px; }}')

    def _build(self) -> None:
        fc, bg, _panel, _border = self._colors()
        self.setStyleSheet(f'QDialog {{ background: {bg}; }}')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 16)
        outer.setSpacing(12)

        title = QLabel(str(self._template.get('title') or ''))
        title.setFont(QFont('Microsoft YaHei', 16, QFont.Bold))  # type: ignore
        title.setStyleSheet(f'color: {fc};')
        outer.addWidget(title)

        desc = QLabel(str(self._template.get('desc') or ''))
        desc.setWordWrap(True)
        desc.setStyleSheet(f'color: {fc}; opacity: 0.65;')
        outer.addWidget(desc)

        for param in self._template.get('params') or []:
            row = QHBoxLayout()
            row.setSpacing(10)
            label = QLabel(str(param.get('label') or param['key']))
            label.setFixedWidth(110)
            label.setStyleSheet(f'color: {fc};')
            row.addWidget(label)

            kind = str(param.get('type') or 'text')
            default = str(param.get('default') or '')
            if kind == 'enum':
                combo = QComboBox()
                values = param.get('values') or []
                labels = param.get('labels') or values
                for value, text_value in zip(values, labels):
                    combo.addItem(str(text_value), str(value))
                index = combo.findData(default)
                if index >= 0:
                    combo.setCurrentIndex(index)
                combo.setStyleSheet(self._field_style())
                row.addWidget(combo, 1)
                self._editors[param['key']] = combo
            elif kind == 'subject':
                combo = QComboBox()
                for name in self._subjects:
                    combo.addItem(name, name)
                if not self._subjects:
                    combo.addItem('（课表里没有科目）', '')
                index = combo.findData(default)
                if index < 0 and self._subjects:
                    combo.setCurrentIndex(0)
                elif index >= 0:
                    combo.setCurrentIndex(index)
                combo.setStyleSheet(self._field_style())
                row.addWidget(combo, 1)
                self._editors[param['key']] = combo
            else:
                edit = QLineEdit(default)
                edit.setStyleSheet(self._field_style())
                row.addWidget(edit, 1)
                for preset in param.get('presets') or []:
                    chip = QPushButton(str(preset))
                    chip.setMinimumHeight(38)
                    chip.setCursor(Qt.PointingHandCursor)  # type: ignore
                    chip.setStyleSheet(
                        f'QPushButton {{ color: {fc}; border: 1px solid {fc};'
                        ' border-radius: 8px; background: transparent; opacity: 0.7; }')
                    chip.clicked.connect(lambda _=False, t=str(preset), e=edit: e.setText(t))
                    row.addWidget(chip)
                self._editors[param['key']] = edit
            outer.addLayout(row)

        outer.addStretch()
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton('取消')
        ok = QPushButton('添加')
        for btn, primary in ((cancel, False), (ok, True)):
            btn.setMinimumSize(130, 46)
            btn.setFont(QFont('Microsoft YaHei', 12, QFont.Bold))  # type: ignore
            if primary:
                btn.setStyleSheet('QPushButton { background: #1370F3; color: #fff;'
                                  ' border: none; border-radius: 10px; }')
            else:
                btn.setStyleSheet(f'QPushButton {{ color: {fc}; border: 1px solid {fc};'
                                  ' border-radius: 10px; background: transparent; }')
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        outer.addLayout(buttons)

    def params(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, widget in self._editors.items():
            if isinstance(widget, QComboBox):
                out[key] = widget.currentData()
            else:
                out[key] = widget.text().strip()
        return out
