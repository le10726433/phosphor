"""Script path controls, with an unapplied text draft and bounded engine reports."""
from dataclasses import replace

from PySide6.QtCore import Qt, Signal, QSignalBlocker, QTimer, QRect, QSize
from PySide6.QtGui import QFontDatabase, QColor, QPainter, QTextCursor, QTextFormat
from PySide6.QtWidgets import (QWidget, QPlainTextEdit, QTextEdit, QVBoxLayout, QLabel,
                               QComboBox, QSpinBox, QSizePolicy)

from phosphor.display import theme as themes
from phosphor.engine import script_object
from phosphor.engine.object_replace import renamed_clashes
from phosphor.engine.script_object import (ScriptCode, ScriptError, check_script, validate_script,
                                           synced_variables, DETAIL_RANGE, TEMPLATES)
from phosphor.engine.transforms import Field, Param
from phosphor.editor.function_panel import _Message
from phosphor.editor.panel_widgets import FlowRow
from phosphor.editor.transform_panel import ParamField


class _Gutter(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self): return QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, event): self.editor.paint_gutter(event)


class ScriptEditor(QPlainTextEdit):
    apply_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName('script_editor'); self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.gutter = _Gutter(self); self.error_line = None
        self.blockCountChanged.connect(self.update_gutter_width)
        self.updateRequest.connect(self.update_gutter)
        self.update_gutter_width()
        self.set_theme(themes.for_widget(self))
        self.update_height()

    def update_height(self):
        margins = self.contentsMargins()
        self.setFixedHeight(self.fontMetrics().lineSpacing()*14 + 2*self.frameWidth() +
                            margins.top() + margins.bottom() + int(2*self.document().documentMargin()))

    def gutter_width(self):
        return 18 + self.fontMetrics().horizontalAdvance('9') * len(str(max(1, self.blockCount())))

    def update_gutter_width(self, *_): self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def update_gutter(self, rect, dy):
        if dy: self.gutter.scroll(0, dy)
        else: self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()): self.update_gutter_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        rect = self.contentsRect()
        self.gutter.setGeometry(QRect(rect.left(), rect.top(), self.gutter_width(), rect.height()))

    def paint_gutter(self, event):
        painter = QPainter(self.gutter); painter.fillRect(event.rect(), self.gutter_bg)
        painter.setFont(self.font())
        block = self.firstVisibleBlock()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        while block.isValid() and top <= event.rect().bottom():
            height = self.blockBoundingRect(block).height()
            if block.isVisible() and top + height >= event.rect().top():
                number = block.blockNumber() + 1
                painter.setPen(self.gutter_fg)
                painter.drawText(14, int(top), self.gutter.width()-18, self.fontMetrics().height(),
                                 Qt.AlignmentFlag.AlignRight, str(number))
                if number == self.error_line:
                    painter.setPen(self.marker)
                    painter.drawText(1, int(top), 14, self.fontMetrics().height(), Qt.AlignmentFlag.AlignLeft, '●')
            block = block.next(); top += height

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.apply_requested.emit(); event.accept(); return
        if event.key() == Qt.Key.Key_Tab and not event.modifiers():
            self.insertPlainText('    '); event.accept(); return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.apply_requested.emit()

    def set_error_line(self, line):
        self.error_line = line
        selections = []
        if line is not None:
            block = self.document().findBlockByNumber(line-1)
            if block.isValid():
                selection = QTextEdit.ExtraSelection(); selection.cursor = QTextCursor(block)
                color = QColor(self.marker); color.setAlpha(35)
                selection.format.setBackground(color)
                selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                selections.append(selection)
        self.setExtraSelections(selections); self.gutter.update()

    def set_theme(self, theme):
        self.setStyleSheet('QPlainTextEdit { background: %s; color: %s; border: 1px solid %s }' %
                          (theme.color('field'), theme.color('fg'), theme.color('border')))
        self.gutter_fg = QColor(theme.color('muted')); self.gutter_bg = QColor(theme.color('bg'))
        self.marker = QColor(theme.color('clip_red'))
        self.set_error_line(self.error_line)
        self.update_height()


class ScriptPanel(QWidget):
    changed = Signal(object)
    automate = Signal(str, bool)
    variable_help = ('Time varying: an expression of t (seconds) and p (beats), evaluated once per pose and '
                     'clipped to min–max. No s. Press Enter to apply; right-click › Static for the slider.')

    def __init__(self, slider_class):
        super().__init__()
        self.slider_class = slider_class; self.script = ScriptCode(); self.applied = self.script.source
        self.reserved = set(); self.automation_allowed = False; self.variable_rows = []
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(6)
        row = FlowRow(); layout.addLayout(row)
        self.templates = QComboBox(); self.templates.setObjectName('script_templates')
        self.templates.addItems(['Templates…', *(name for name, _, _ in TEMPLATES)])
        self.templates.activated.connect(self.load_template); row.addWidget(self.templates, 1)
        caption = QLabel('Detail'); caption.setProperty('inlineCaption', True)
        caption.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred); row.addWidget(caption)
        self.detail = QSpinBox(); self.detail.setObjectName('script_detail'); self.detail.setRange(*DETAIL_RANGE)
        self.detail.setKeyboardTracking(False); self.detail.setToolTip('Detail: points along the path (2–4096)')
        self.detail.valueChanged.connect(lambda value: self.propose(replace(self.script, detail=value)))
        row.addWidget(self.detail)
        self.editor = ScriptEditor(); layout.addWidget(self.editor)
        self.editor.apply_requested.connect(self.apply)
        self.error = _Message(); self.error.setObjectName('script_error'); self.error.setWordWrap(True)
        self.status = _Message(); self.status.setObjectName('script_status'); self.status.setWordWrap(True)
        for message in (self.error, self.status): message.setText(''); layout.addWidget(message)
        self.variable_box = QWidget(); self.variable_layout = QVBoxLayout(self.variable_box)
        self.variable_layout.setContentsMargins(0, 0, 0, 0); self.variable_layout.setSpacing(4)
        layout.addWidget(self.variable_box)
        help = QLabel('x, y, z (s, t, p) · var(default, min, max) · Ctrl+Enter applies')
        help.setObjectName('script_help'); help.setWordWrap(True)
        help.setToolTip('s is 0–1 along the path (an array), t seconds, p beats.\n'
                        'sin cos tan asin acos atan atan2 sinh cosh tanh asinh acosh atanh exp log log2 log10 sqrt abs\n'
                        'floor ceil round sign hypot fmod min max clip square saw tri · pi tau e\n'
                        'array, linspace, zeros, where, cumsum, diff, sum, mean, interp, len\n'
                        'for … in range(…)\nNo imports, attributes or strings except dict keys.\n'
                        f'Limits per frame: {script_object.MAX_OPS:,} operations; '
                        f'{script_object.MAX_ELEMENTS:,} units of array work; {script_object.MAX_ARRAY:,} elements per array.')
        layout.addWidget(help)
        self._live_timer = QTimer(self); self._live_timer.setSingleShot(True); self._live_timer.setInterval(250)
        self._live_timer.timeout.connect(self.live_check)
        self.editor.textChanged.connect(self._live_timer.start)
        self._report_timer = QTimer(self); self._report_timer.setInterval(300)
        self._report_timer.timeout.connect(self.update_report)
        self.set_script(self.script, force=True)

    @property
    def reserved(self): return self._reserved

    @reserved.setter
    def reserved(self, names): self._reserved = set(names)

    @staticmethod
    def structure(script): return [(v.name, v.low, v.high) for v in script.variables]

    @staticmethod
    def error_text(error, line):
        text = str(error)
        if line and text.startswith(f'line {line}:'): text = text[len(f'line {line}:'):].strip()
        return f'Line {line}: {text}' if line else text

    def show_error(self, error):
        self.error.setText(self.error_text(error, getattr(error, 'line', None)))
        self.editor.set_error_line(getattr(error, 'line', None))

    def live_check(self):
        try:
            checked = check_script(self.editor.toPlainText())
            clash = next((name for name, *_ in checked.declarations if name in self.reserved), None)
            if clash is not None:
                self.error.setText(f'{clash} is a variable of this object (Transform › Variables); choose another name.')
                self.editor.set_error_line(None)
                return
        except ScriptError as error: self.show_error(error); return
        self.error.setText(''); self.editor.set_error_line(None)

    def apply(self):
        text = self.editor.toPlainText()
        if text == self.script.source: return
        try:
            check_script(text)
            new = ScriptCode(text, self.script.detail, synced_variables(text, self.script.variables))
        except ScriptError as error: self.show_error(error); return
        self.propose(new)

    def propose(self, script):
        clash = next((v.name for v in script.variables if v.name in self.reserved), None)
        if clash is not None:
            self.error.setText(f'{clash} is a variable of this object (Transform › Variables); choose another name.'); return False
        try: validate_script(script)
        except ScriptError as error: self.show_error(error); return False
        previous = self.script
        self.script = script
        if self.structure(previous) != self.structure(script): self.build_variables()
        self.error.setText(''); self.editor.set_error_line(None)
        if previous != script: self.changed.emit(script)
        return True

    def set_script(self, script, force=False, owner=None):
        force = force or owner != getattr(self, '_owner', None)
        self._owner = owner
        rebuild = force or self.structure(script) != self.structure(self.script)
        draft = script.source == self.applied and self.editor.toPlainText() != self.applied
        if force or not draft:
            if self.editor.toPlainText() != script.source:
                position = self.editor.textCursor().position()
                blocker = QSignalBlocker(self.editor); self.editor.setPlainText(script.source)
                cursor = self.editor.textCursor(); cursor.setPosition(min(position, len(script.source)))
                self.editor.setTextCursor(cursor)
            self._live_timer.stop(); self.error.setText(''); self.editor.set_error_line(None)
        self.script = script; self.applied = script.source
        blocker = QSignalBlocker(self.detail); self.detail.setValue(script.detail)
        if rebuild: self.build_variables()
        else:
            for variable, row in zip(script.variables, self.variable_rows):
                blocker = QSignalBlocker(row['value'])
                row['value'].set_param(Param(variable.value, variable.expression, variable.points))
        self.update_report()

    def build_variables(self):
        while self.variable_layout.count():
            item = self.variable_layout.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        self.variable_rows = []
        for index, variable in enumerate(self.script.variables):
            value = ParamField(self.slider_class, Field(variable.name, 'value', variable.value, variable.low, variable.high),
                               self.variable_help, 'f(t, p)', caption_width=44)
            value.setObjectName('variable_value'); value.set_param(Param(variable.value, variable.expression, variable.points))
            value.automation_allowed = self.automation_allowed
            value.automate.connect(lambda on, name=variable.name: self.automate.emit(name, on))
            value.changed.connect(lambda param, index=index: self.variable_param_edited(index, param))
            self.variable_layout.addWidget(value); self.variable_rows.append(dict(value=value))

    def variable_param_edited(self, index, param):
        variables = list(self.script.variables); variable = variables[index]
        variables[index] = replace(variable, value=min(max(param.value, variable.low), variable.high), expression=param.expression)
        if self.propose(replace(self.script, variables=tuple(variables))):
            self.variable_rows[index]['value'].set_param(Param(variables[index].value, variables[index].expression, variables[index].points))

    def set_automation(self, allowed):
        self.automation_allowed = allowed
        for row in self.variable_rows: row['value'].automation_allowed = allowed

    def load_template(self, index):
        if index > 0:
            _, source, detail = TEMPLATES[index-1]
            try:
                new = ScriptCode(source, detail, synced_variables(source, ()))
                notices = []
                new = renamed_clashes(new, self.reserved, notices)
                if self.propose(new):
                    self.set_script(new, force=True, owner=getattr(self, '_owner', None))
                    if notices: self.error.setText(' '.join(notices))
            except ScriptError as error: self.show_error(error)
        blocker = QSignalBlocker(self.templates); self.templates.setCurrentIndex(0)

    def flush(self):
        if self.isVisible() and self.editor.toPlainText() != self.applied:
            self.apply()
        return self.script.source == self.editor.toPlainText()

    def showEvent(self, event):
        super().showEvent(event); self._report_timer.start(); self.update_report()

    def hideEvent(self, event):
        self._report_timer.stop(); super().hideEvent(event)

    def update_report(self):
        report = script_object.report(self.script); text = ''; line = None
        if report is not None:
            if report.error:
                text = self.error_text(report.error, report.line) + ' — the object is not drawn while this error lasts'
                if self.editor.toPlainText() == self.applied: line = report.line
            elif report.average_ms > 4:
                text = f'This script takes {report.average_ms:.1f} ms per frame on average; playback may stutter.'
            elif report.nonfinite: text = 'Some points were not finite and are drawn at 0.'
        self.status.setText(text)
        if not self.error.text(): self.editor.set_error_line(line)
