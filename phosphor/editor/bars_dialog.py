"""Insert bars and Delete bars dialogs (Composer): the count, the bar and a summary."""
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QSpinBox, QVBoxLayout
from phosphor.engine import song_edit


class BarsDialog(QDialog):
    """Ask for a bar count and a bar; the summary says what the edit would do."""

    def __init__(self, parent, project, kind, bar, last_bar):
        super().__init__(parent)
        self.project = project; self.kind = kind
        self.setWindowTitle('Insert bars' if kind == 'insert' else 'Delete bars')
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel('Insert' if kind == 'insert' else 'Delete'))
        self.count_box = QSpinBox(); self.count_box.setObjectName('bars_count')
        self.count_box.setRange(1, 64); self.count_box.setValue(1)
        row.addWidget(self.count_box)
        row.addWidget(QLabel('bars before bar' if kind == 'insert' else 'bars starting at bar'))
        self.bar_box = QSpinBox(); self.bar_box.setObjectName('bars_bar')
        self.bar_box.setRange(1, max(1, int(last_bar))); self.bar_box.setValue(int(bar))
        row.addWidget(self.bar_box)
        layout.addLayout(row)
        self.summary = QLabel(); self.summary.setObjectName('bars_summary'); self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Insert' if kind == 'insert' else 'Delete')
        self.buttons.accepted.connect(self.accept); self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.count_box.valueChanged.connect(lambda value: self.update_summary())
        self.bar_box.valueChanged.connect(lambda value: self.update_summary())
        self.update_summary()

    def update_summary(self):
        """Say how long the bars last and where they go; a rejected range disables OK."""
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(True)
        count, bar = self.count(), self.bar()
        try:
            if self.kind == 'insert':
                _start, beats, seconds = song_edit.insert_info(self.project, bar, count)
                self.summary.setText(f'Adds {beats:g} beats ({seconds:.3f} s) before bar {bar}.')
            else:
                _start, beats, seconds = song_edit.bar_range_info(self.project, bar, count)
                self.summary.setText(f'Removes {beats:g} beats ({seconds:.3f} s) from bar {bar}.')
        except ValueError as error:
            self.summary.setText(str(error)); ok.setEnabled(False)

    def count(self): return int(self.count_box.value())

    def bar(self): return int(self.bar_box.value())
