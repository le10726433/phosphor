"""View › Performance HUD (UI3): a non-modal tool window with the Window's live timing rows."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QGridLayout, QLabel, QWidget

from phosphor.editor.performance_stats import RECENT

LABELS = ('Audio block', 'Audio write wait', 'Sample prep', 'GPU upload', 'Frames', 'Deferred frames',
          'Underruns', 'Hidden-line misses', 'Backend')
NOTE = f'p50 / p95 of the last {RECENT} samples. Upload timing excludes GPU completion.'


class PerformanceHud(QWidget):
    """A tool window owned by the main window, so it stays on top while the scene keeps running."""
    closed = Signal()

    def __init__(self, owner):
        super().__init__(owner, Qt.WindowType.Tool)
        self.setWindowTitle('Performance — phosphor')
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)  # Stays shown while phosphor is in front.
        self.values = {}
        grid = QGridLayout(self)
        grid.setContentsMargins(14, 12, 14, 10); grid.setHorizontalSpacing(20); grid.setVerticalSpacing(4)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        for row, label in enumerate(LABELS):
            name, value = QLabel(label), QLabel('—')
            value.setFont(font)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(name, row, 0); grid.addWidget(value, row, 1)
            self.values[label] = value
        note = QLabel(NOTE); note.setWordWrap(True)
        grid.addWidget(note, len(LABELS), 0, 1, 2)
        self.resize(380, 270)

    def set_rows(self, rows):
        """Update the value labels, touching only the text that changed."""
        for label, text in rows:
            value = self.values.get(label)
            if value is not None and value.text() != text: value.setText(text)

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)
