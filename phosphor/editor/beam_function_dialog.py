"""Beam expressions modulate the editable node blend."""
from dataclasses import replace
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout
from phosphor.engine import beam_lanes


class BeamFunctionDialog(QDialog):
    def __init__(self, name, lane, parent=None):
        super().__init__(parent)
        self.name, self.lane = name, lane
        self.setWindowTitle('Beam function')
        layout = QVBoxLayout(self); form = QFormLayout(); layout.addLayout(form)
        scalar = name in beam_lanes.SCALAR_LANES
        self.fields = {}
        for field in (('Expression',) if scalar else ('L', 'C', 'h')):
            text = (lane.function or '') if scalar else (lane.function or {}).get(field, '')
            edit = QLineEdit(text); form.addRow(field, edit); self.fields[field] = edit
            edit.textChanged.connect(self.validate)
        help_text = 't: seconds; p: beats; v: node value. Empty uses nodes.' if scalar else 't: seconds; p: beats; l, c, h: node blend in OKLCh. Empty keeps that component.'
        help_line = QLabel(help_text); help_line.setWordWrap(True); layout.addWidget(help_line)
        self.error = QLabel(); self.error.setWordWrap(True); layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept); self.buttons.rejected.connect(self.reject); layout.addWidget(self.buttons)
        self.validate()

    def function(self):
        if self.name in beam_lanes.SCALAR_LANES: return self.fields['Expression'].text().strip() or None
        values = {key: edit.text().strip() for key, edit in self.fields.items() if edit.text().strip()}
        return values or None

    def validate(self):
        try:
            beam_lanes.set_lane((), self.name, replace(self.lane, function=self.function()))
            error = ''
        except (ValueError, SyntaxError) as exc: error = str(exc)
        self.error.setText(error)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not error)
