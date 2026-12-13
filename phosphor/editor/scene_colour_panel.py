"""Scene colour Params; all edits use the Window's scene and history path."""
from dataclasses import replace

from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QColorDialog

from phosphor.engine import beam_lanes as colour
from phosphor.engine.transforms import Param, Field
from phosphor.editor.transform_panel import ParamField, _Message
from phosphor.editor.phosphor_editor import swatch

NAMES = dict(intensity='Intensity', decay_time='Decay time', flash_color='Flash colour', decay_color='Decay colour')
HELP = ('Time varying: t = scene seconds · p = scene beats. '
        'Press Enter to apply; right-click › Static to go back.')


class SceneColourPanel(QWidget):
    def __init__(self, window, slider_class):
        super().__init__()
        self.window = window
        self.fields, self.powers, self.swatches = {}, {}, {}
        self.pick_color = lambda initial: QColorDialog.getColor(QColor(initial), self, 'Scene colour')
        layout = QVBoxLayout(self); layout.setContentsMargins(10, 8, 10, 8); layout.setSpacing(5)
        for name in colour.COLOUR_ROWS:
            header = QHBoxLayout(); layout.addLayout(header)
            power = QPushButton('⏻'); power.setCheckable(True); power.setFixedSize(28, 24)
            power.setToolTip('Power on/off'); power.setObjectName(name + '_power')
            power.clicked.connect(lambda on, name=name: self.power(name, on))
            self.powers[name] = power; header.addWidget(power); header.addWidget(QLabel(NAMES[name]), 1)
            if name in colour.COLOR_LANES:
                button = QPushButton(); button.setFixedSize(32, 24); button.setObjectName(name + '_swatch')
                button.setToolTip('Set ' + NAMES[name]); header.addWidget(button); self.swatches[name] = button
                button.clicked.connect(lambda checked=False, name=name: self.pick(name))
            for field in colour.COLOUR_FIELDS[name]:
                low, high = colour.SCALAR_RANGES[name] if field == 'value' else colour.COLOUR_RANGES[field]
                label = ('Intensity' if name == 'intensity' else 'Time (s)') if field == 'value' else {'hue': 'Hue (°)', 'chroma': 'Chroma', 'lightness': 'Lightness'}[field]
                widget = ParamField(slider_class, Field(field, label, low, low, high, curve=name == 'intensity'),
                                    help=HELP, placeholder='f(t, p)', caption_width=62)
                widget.setObjectName(name + '_' + field); layout.addWidget(widget)
                self.fields[name, field] = widget
                widget.changed.connect(lambda param, name=name, field=field: self.edit(name, field, param))
                widget.automate.connect(lambda on, name=name, field=field: window.automate(('scene_colour', name, field), on))
        self.error = _Message(); self.error.setWordWrap(True); self.error.setObjectName('scene_colour_error')
        self.error.hide(); layout.addWidget(self.error); layout.addStretch(1)

    def current_row(self, name):
        return next((row for row in self.window.scene.settings.colour if row.name == name), None)

    def starting_row(self, name, displayed=True):
        preferences = self.window.beam_preferences()
        key = colour.PREFERENCE_KEYS[name]
        state = getattr(self.window, 'beam_state', {}) if displayed else {}
        value = state.get(key, (preferences[key], ''))[0]
        values = ((value,) if name in colour.SCALAR_LANES else
                  colour.oklch_to_colour_units(colour.oklab_to_oklch(colour.srgb_to_oklab(colour.hex_to_srgb(value)))))
        return colour.SceneColourRow(name, False, tuple(Param(float(v)) for v in values))

    def save(self, row):
        rows = {r.name: r for r in self.window.scene.settings.colour}; rows[row.name] = row
        rows = tuple(rows[n] for n in colour.COLOUR_ROWS if n in rows)
        try: colour.validate_colour(rows)
        except ValueError as error:
            self.error.setText(str(error)); return False
        self.error.setText('')
        self.window.scene.settings = replace(self.window.scene.settings, colour=rows)
        self.window.sync()
        return True

    def edit(self, name, field, param):
        row = self.current_row(name)
        if row is None or not row.on: return
        params = list(row.params); params[colour.COLOUR_FIELDS[name].index(field)] = param
        self.save(replace(row, params=tuple(params)))

    def power(self, name, on):
        row = self.current_row(name) or self.starting_row(name)
        with self.window.undo_step(('Turn on ' if on else 'Turn off ') + NAMES[name]):
            self.save(replace(row, on=on))

    def pick(self, name):
        row = self.current_row(name)
        if row is None or not row.on: return
        chosen = self.pick_color(self.swatches[name].property('colour'))
        if not chosen: return
        chosen = QColor(chosen)
        if not chosen.isValid(): return
        values = colour.oklch_to_colour_units(colour.oklab_to_oklch(colour.srgb_to_oklab(colour.hex_to_srgb(chosen.name()))))
        if values[1] < 1e-4: values[0] = row.params[0].value
        params = tuple(replace(param, value=float(value)) for param, value in zip(row.params, values))
        with self.window.undo_step('Set ' + NAMES[name]): self.save(replace(row, params=params))

    def refresh(self):
        self.error.setText('')
        for name in colour.COLOUR_ROWS:
            row = self.current_row(name) or self.starting_row(name, displayed=False)
            blocker = QSignalBlocker(self.powers[name]); self.powers[name].setChecked(row.on); del blocker
            for field, param in zip(colour.COLOUR_FIELDS[name], row.params):
                widget = self.fields[name, field]
                blocker = QSignalBlocker(widget); widget.set_param(param); widget.setEnabled(row.on); del blocker
        self.refresh_swatches()

    def refresh_swatches(self):
        seconds = getattr(self, 'display_seconds', 0.)
        preferences = self.window.beam_preferences()
        settings = replace(self.window.scene.settings, tempo=self.window.project.bpm)
        if self.window.scene is getattr(self.window, 'clip_scene', None):
            from phosphor.engine.composition import clip_lane_clock, bake_colour
            project = self.window.project; clip = project.clips[self.window.clip_index]
            clock, tempo = clip_lane_clock(clip, project)
            settings = replace(settings, colour=bake_colour(settings.colour, clock), tempo=tempo)
            origin = clip.start - clip.time_offset if clip.local_time else 0.
            seconds = self.window.playhead - float(project.seconds(origin))
        tempo = settings.tempo
        beats = tempo.beats(seconds) if hasattr(tempo, 'beats') else seconds*tempo/60.
        for name, button in self.swatches.items():
            row = next((row for row in settings.colour if row.name == name), None)
            value = colour.colour_value(row, seconds, beats, preferences) if row else preferences[colour.PREFERENCE_KEYS[name]]
            if button.property('colour') != value:
                button.setIcon(swatch(value)); button.setProperty('colour', value)
            button.setEnabled(row is not None and row.on)

    def set_automation(self, allowed):
        for widget in self.fields.values(): widget.automation_allowed = allowed
