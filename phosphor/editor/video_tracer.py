"""The non-modal Video Tracer. Target resolution deliberately needs neither Qt nor OpenCV."""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class TracerTarget:
    mode: str
    workspace: str
    trace: object = None
    rows: tuple = ()
    shapes: tuple = ()
    clip_index: int | None = None


def find_target(target, workspace, shapes, clip_index=None, clip_count=None):
    """Resolve a captured target; identity takes precedence over a restored equal trace.

    Add has no existing row, and resolves to an empty tuple in the captured workspace/clip.
    Replace requires the original objects at every captured row, by identity.
    """
    if target.workspace != workspace or (workspace == 'Composer' and target.clip_index != clip_index):
        return None
    if (workspace == 'Composer' and target.mode != 'update' and clip_count is not None
            and (clip_index is None or not 0 <= clip_index < clip_count)):
        return None
    if target.mode == 'add':
        return ()
    if target.mode == 'update':
        if target.trace is None:
            return None
        for i, shape in enumerate(shapes):
            if getattr(shape, 'solid', None) == 'Video trace' and getattr(shape, 'trace', None) is target.trace:
                return i
        for i, shape in enumerate(shapes):
            if getattr(shape, 'solid', None) == 'Video trace' and getattr(shape, 'trace', None) == target.trace:
                return i
        return None
    if target.mode == 'replace' and target.rows and len(target.rows) == len(target.shapes):
        if all(0 <= i < len(shapes) and shapes[i] is shape
               for i, shape in zip(target.rows, target.shapes)):
            return target.rows
    return None


def find_project_target(target, clips, current_index, current_shapes):
    """Find an update across clips, preferring identity anywhere over equality."""
    if target.mode != 'update' or target.trace is None: return None
    candidates = [(i, current_shapes if i == current_index else clip.settings.shapes)
                  for i, clip in enumerate(clips)]
    for identity in (True, False):
        for index, shapes in candidates:
            for row, shape in enumerate(shapes):
                trace = getattr(shape, 'trace', None)
                if (getattr(shape, 'solid', None) == 'Video trace' and
                        (trace is target.trace if identity else trace == target.trace)):
                    return index, row
    return None


def __getattr__(name):
    # State tests can import this module with Qt blocked. Only opening a tracer loads Qt/cv2.
    if name in ('FrameView', 'ScopePreview', 'RangeScrubber', 'ConfidenceStrip', 'VideoTracerWindow'):
        classes = _qt_classes()
        globals().update(classes)
        return classes[name]
    raise AttributeError(name)


def _qt_classes():
    import pathlib
    import time
    import threading
    import subprocess
    import numpy as np
    import cv2
    from scipy.ndimage import binary_fill_holes
    from PySide6.QtCore import Qt, QTimer, Signal, QPointF, QRectF, QEventLoop, QEvent
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QShortcut, QKeySequence
    from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QCheckBox,
        QComboBox, QSpinBox, QDoubleSpinBox, QVBoxLayout, QHBoxLayout, QGridLayout,
        QSplitter, QScrollArea, QButtonGroup, QSizePolicy, QAbstractSpinBox, QLineEdit, QMessageBox)
    from phosphor.engine.trace_bake import BakeJob, bake_in_process
    from phosphor.engine import trace_brush as brush
    from phosphor.engine import trace_ai
    from phosphor.engine.trace_session import TraceSession, FrameCache, Workers, TrackCancelled, clean_stale
    from phosphor.engine.trace_mask import BrushMask, MaskKey
    from phosphor.engine.trace_geometry import TraceSettings, MODES, WORK_SIZES, max_points, frame_strokes
    from phosphor.engine.trace_budget import (SMOOTHING_PRESETS, CUSTOM, smoothing_value,
        smoothing_preset, composer_range, sandbox_range, auto_points, describe)
    from phosphor.engine.video_decode import (probe, trace_rate, frame_total, working_size,
        decode_frames, decode_still, has_audio, extract_audio)
    from phosphor.engine import video_trace
    from phosphor.storage.app_paths import USER_DIR

    # Stands in for the saved keyframes while previewing one frame: a brush trace's settings carry its
    # BrushMask, and frame_strokes only takes a supplied mask for brush traces.
    PREVIEW_BRUSH = BrushMask((MaskKey.from_mask(0., np.zeros((16, 16), bool)),))

    class FrameView(QWidget):
        painted = Signal(object, bool)
        clicked = Signal(object, bool)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.image = self.overlay = None
            self.crop = (0., 0., 1., 1.)
            self.wand = False
            self.subtract = False
            self.radius = 12
            self.points = []
            self.cursor = None
            self.setMouseTracking(True)
            self.setMinimumSize(220, 100)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        def image_rect(self):
            if self.image is None: return QRectF()
            scale = min(self.width()/self.image.width(), self.height()/self.image.height())
            w, h = self.image.width()*scale, self.image.height()*scale
            return QRectF((self.width()-w)/2, (self.height()-h)/2, w, h)

        def point(self, position):
            rect = self.image_rect()
            if rect.isEmpty() or not rect.contains(position): return None
            return ((position.x()-rect.x())*self.image.width()/rect.width(),
                    (position.y()-rect.y())*self.image.height()/rect.height())

        def set_frame(self, rgb):
            rgb = np.ascontiguousarray(rgb)
            self.image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                                QImage.Format.Format_RGB888).copy()
            self.update()

        def paintEvent(self, event):
            p = QPainter(self); p.fillRect(self.rect(), Qt.GlobalColor.black)
            r = self.image_rect()
            if r.isEmpty(): return
            p.drawImage(r, self.image)
            if self.overlay is not None: p.drawImage(r, self.overlay)
            x0, y0, x1, y1 = self.crop
            crop = QRectF(r.x()+x0*r.width(), r.y()+y0*r.height(), (x1-x0)*r.width(), (y1-y0)*r.height())
            outside = QPainterPath(); outside.addRect(r)
            inside = QPainterPath(); inside.addRect(crop)
            p.fillPath(outside.subtracted(inside), QColor(0, 0, 0, 150))
            p.setPen(QPen(QColor(220, 220, 220), 1)); p.drawRect(crop)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.points:
                path = QPainterPath()
                for i, (x, y) in enumerate(self.points):
                    point = QPointF(r.x()+x*r.width()/self.image.width(), r.y()+y*r.height()/self.image.height())
                    if i: path.lineTo(point)
                    else: path.moveTo(point)
                p.setPen(QPen(QColor(255, 100, 100, 150) if self._drag_subtract else QColor(57, 255, 106, 150),
                              max(1., 2*self.radius*r.width()/self.image.width()), Qt.PenStyle.SolidLine,
                              Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPath(path)
            if self.cursor is not None and not self.wand:
                radius = self.radius*r.width()/self.image.width()
                p.setPen(QPen(QColor('white'), 1)); p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(self.cursor, radius, radius)

        def mousePressEvent(self, event):
            point = self.point(event.position())
            if event.button() != Qt.MouseButton.LeftButton or point is None: return
            subtract = self.subtract or bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
            if self.wand: self.clicked.emit(point, subtract)
            else: self._drag_subtract = subtract; self.points = [point]; self.update()

        def mouseMoveEvent(self, event):
            self.cursor = event.position()
            point = self.point(event.position())
            if self.points and point is not None: self.points.append(point)
            self.update()

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and self.points:
                points, self.points = self.points, []
                self.painted.emit(points, self._drag_subtract); self.update()

        def leaveEvent(self, event):
            self.cursor = None; self.update()

    class ScopePreview(QWidget):
        def __init__(self):
            super().__init__()
            self.strokes = ([], [])
            self.extent = (1, 1)
            self.mirror = False
            self.setMinimumSize(220, 100)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        def paintEvent(self, event):
            p = QPainter(self); p.fillRect(self.rect(), Qt.GlobalColor.black)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w, h = self.extent; scale = .92*min(self.width(), self.height())/max(w, h)
            paths = []
            for closed, strokes in ((True, self.strokes[0]), (False, self.strokes[1])):
                for stroke in strokes:
                    path = QPainterPath()
                    for i, (x, y) in enumerate(stroke):
                        point = QPointF(self.width()/2+(x-w/2)*scale*(-1 if self.mirror else 1),
                                        self.height()/2+(y-h/2)*scale)
                        if i: path.lineTo(point)
                        else: path.moveTo(point)
                    if closed: path.closeSubpath()
                    paths.append(path)
            for color, width in ((QColor(57, 255, 106, 48), 6), (QColor('#39ff6a'), 1.2)):
                p.setPen(QPen(color, width))
                for path in paths: p.drawPath(path)

    class RangeScrubber(QWidget):
        sought = Signal(float)
        rangeChanged = Signal(float, float)

        def __init__(self):
            super().__init__(); self.setMinimumHeight(30)
            self.duration = 1.; self.start = 0.; self.end = 1.; self.time = 0.
            self.fps = 30.; self.ready = []; self.drag = None

        def x(self, t): return 8+(self.width()-16)*t/max(.001, self.duration)

        def paintEvent(self, event):
            p = QPainter(self); p.fillRect(self.rect(), QColor('#252525'))
            p.fillRect(QRectF(self.x(self.start), 7, self.x(self.end)-self.x(self.start), 16), QColor('#555555'))
            if len(self.ready):
                for i, ready in enumerate(self.ready):
                    if ready:
                        a = self.start+i/self.fps
                        p.fillRect(QRectF(self.x(a), 9, max(1., (self.width()-16)/self.duration/self.fps), 12), QColor('#428755'))
            for t in (self.start, self.end):
                p.setPen(QPen(QColor('#39ff6a'), 4)); p.drawLine(QPointF(self.x(t), 2), QPointF(self.x(t), 28))
            p.setPen(QPen(QColor('white'), 1)); p.drawLine(QPointF(self.x(self.time), 0), QPointF(self.x(self.time), 30))

        def mousePressEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton: return
            x = event.position().x()
            a, b = abs(x-self.x(self.start)), abs(x-self.x(self.end))
            self.drag = ('in' if a < b else 'out') if min(a, b) < 7 else 'seek'
            self.mouseMoveEvent(event)

        def mouseMoveEvent(self, event):
            if self.drag is None: return
            t = max(0., min(self.duration, (event.position().x()-8)/max(1, self.width()-16)*self.duration))
            if self.drag == 'seek': self.sought.emit(t)
            else:
                if self.drag == 'in': self.start = max(0., self.end-60., min(t, self.end-1/self.fps))
                else: self.end = min(self.start+60., max(t, self.start+1/self.fps), self.duration)
                self.rangeChanged.emit(self.start, self.end)
            self.update()

        def mouseReleaseEvent(self, event): self.drag = None

    class ConfidenceStrip(QWidget):
        sought = Signal(int)

        def __init__(self):
            super().__init__(); self.session = None; self.current = 0; self.setMinimumHeight(24)

        def paintEvent(self, event):
            p = QPainter(self); p.fillRect(self.rect(), QColor('#282828'))
            if self.session is None: return
            width = self.width()/self.session.count
            for i in range(self.session.count):
                state = self.session.state(i)
                r = QRectF(i*width, 3, max(1., width-1), self.height()-6)
                color = {'key': '#39ff6a', 'tracked': '#999999', 'low': '#ed5656', 'none': '#444444'}[state]
                if state != 'key': p.fillRect(r, QColor(color))
                if state == 'key':
                    path = QPainterPath(); path.moveTo(r.center().x(), 0)
                    path.lineTo(r.right(), self.height()/2); path.lineTo(r.center().x(), self.height())
                    path.lineTo(r.left(), self.height()/2); path.closeSubpath(); p.fillPath(path, QColor(color))
                if i == self.current: p.setPen(QPen(QColor('white'), 1)); p.drawRect(r)

        def mousePressEvent(self, event):
            if self.session is not None:
                self.sought.emit(min(self.session.count-1, max(0, int(event.position().x()/max(1, self.width())*self.session.count))))

    class VideoTracerWindow(QWidget):
        def __init__(self, owner, path, target, ffmpeg):
            super().__init__(owner, Qt.WindowType.Window)
            self.owner = owner; self.path = str(path); self.target = target; self.ffmpeg = ffmpeg
            self.workers = Workers(); self.cache = None; self.session = None; self.info = None
            self._retired = []; self.bake_pid = None
            self.current = 0; self.current_time = 0.; self._version = -1; self._ready_count = -1
            self._frame_signature = None; self._maps = None; self._undo = []; self._redo = []
            self._dirty = False; self._closed = False; self._allow_close = False; self._has_audio = False
            self._progress = ''; self._baking = False; self._preview_signature = None
            self._smart = None; self._segmenter = None; self._segmenter_lock = threading.Lock()
            self._ai_status = ''
            self._session_serial = 0
            self._download_job = self._observed_download = self._reported_download = None
            self.setWindowTitle('Video Tracer — '+pathlib.Path(path).name)
            self.setMinimumSize(900, 600)
            self.resize(1180, 760)
            screen = self.screen().availableGeometry()
            self.resize(min(1180, screen.width()), min(760, screen.height()))
            self.move(screen.center()-self.rect().center())
            self._build()
            self.debounce = QTimer(self); self.debounce.setSingleShot(True); self.debounce.setInterval(300)
            self.debounce.timeout.connect(self._rebase)
            self.timer = QTimer(self); self.timer.setInterval(30); self.timer.timeout.connect(self._poll); self.timer.start()
            clean_stale()
            self.workers.submit('probe', self._probe)

        @property
        def unbaked_work(self): return self._dirty or self._baking or self.workers.busy('tool') or self.workers.busy('audio')

        def _drain_tools(self):
            if getattr(self, '_draining_tools', False) or self._closed: return False
            self._draining_tools = True
            try:
                deadline = time.monotonic()+2
                self._poll()
                while self.workers.busy('tool') and time.monotonic() < deadline:
                    QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 20)
                    if self._closed: return False
                    self._poll(); time.sleep(.005)
                if self.workers.busy('tool'):
                    self.tracer_status.setText('Wait for the brush tool to finish.'); return False
                return not self._closed
            finally:
                self._draining_tools = False

        def _retire(self, cache=None):
            workers = self.workers
            self.workers = Workers()
            if self._ai_status and self.tracer_status.text() == self._ai_status:
                self.tracer_status.clear()
            self._ai_status = ''
            if workers.close(timeout=.2):
                if cache is not None: cache.close()
            else: self._retired.append((workers, cache))

        def _clean_retired(self):
            remaining = []
            for workers, cache in self._retired:
                if workers.exited():
                    if cache is not None: cache.close()
                else: remaining.append((workers, cache))
            self._retired = remaining

        def retarget(self, path, target, ffmpeg):
            """Reuse this top-level window after its owner has confirmed any brush loss."""
            if not self._drain_tools(): return False
            self._retire(self.cache)
            self._smart = None
            with self._segmenter_lock:
                self._segmenter = None
            self._ai_status = ''
            self.debounce.stop()
            self.path, self.target, self.ffmpeg = str(path), target, ffmpeg
            self.workers = Workers(); self.cache = self.session = self.info = None
            self._session_serial += 1
            self.current = 0; self.current_time = 0.; self._version = self._ready_count = -1
            self._frame_signature = self._preview_signature = self._maps = None
            self._undo.clear(); self._redo.clear(); self._dirty = False; self._has_audio = False
            self._progress = ''; self._set_baking(False)
            self.frame_view.image = self.frame_view.overlay = None; self.frame_view.update()
            self.scope_preview.strokes = ([], []); self.scope_preview.update()
            self.strip.session = None; self.strip.update()
            self.scrubber.ready = []; self.scrubber.update()
            self.tracer_sound.setChecked(False); self.tracer_bake.setEnabled(False)
            self.tracer_bake.setText('Update object' if target.mode == 'update' else 'Bake')
            self.tracer_status.setText('Reading video…'); self.frame_status.setText('Reading video…')
            self.setWindowTitle('Video Tracer — '+pathlib.Path(path).name)
            self.workers.submit('probe', self._probe)
            return True

        def _probe(self, cancel):
            info = probe(self.ffmpeg, self.path, runner=self._runner(cancel))
            return info, has_audio(self.ffmpeg, self.path, runner=self._runner(cancel))

        @staticmethod
        def _runner(cancel):
            def run(command, **options):
                options.pop('capture_output', None); options.pop('timeout', None)
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
                try:
                    while True:
                        if cancel(): raise ValueError('Trace cancelled.')
                        try:
                            out, err = process.communicate(timeout=.05); break
                        except subprocess.TimeoutExpired: pass
                    return subprocess.CompletedProcess(command, process.returncode, out, err)
                finally:
                    if process.poll() is None: process.kill()
                    process.wait()
                    process.stdout.close(); process.stderr.close()
            return run

        def _build(self):
            self._ai = trace_ai.runtime_available()
            layout = QVBoxLayout(self); layout.setSpacing(5)
            self.tools = QWidget(); tools = QGridLayout(self.tools); tools.setContentsMargins(0, 0, 0, 0)
            def button(text, name, callback, check=False):
                b = QPushButton(text); b.setObjectName('tracer_'+name); b.setCheckable(check)
                b.clicked.connect(callback); setattr(self, 'tracer_'+name, b); return b
            self.tool_group = QButtonGroup(self); self.tool_group.setExclusive(True)
            for i, (text, name) in enumerate((('Brush', 'brush'), ('Wand', 'wand'))):
                b = button(text, name, self._tool_changed, True); self.tool_group.addButton(b); tools.addWidget(b, 0, i)
            self.tracer_brush.setChecked(True)
            if self._ai:
                b = button('Smart', 'smart', self._smart_clicked, True)
                b.setToolTip('Smart select (S): click the subject; Alt-click excludes a part. Uses the AI pack.')
                self.tool_group.addButton(b); tools.addWidget(b, 0, 2)
            self.operation_group = QButtonGroup(self)
            for i, (text, name) in enumerate((('Add', 'add'), ('Subtract', 'subtract'))):
                b = button(text, name, self._tool_changed, True); self.operation_group.addButton(b); tools.addWidget(b, 0, i+2+int(self._ai))
            self.tracer_add.setChecked(True)
            self.tracer_size = QSpinBox(); self.tracer_size.setObjectName('tracer_size'); self.tracer_size.setRange(1, 200); self.tracer_size.setValue(24)
            self.tracer_tolerance = QSpinBox(); self.tracer_tolerance.setObjectName('tracer_tolerance'); self.tracer_tolerance.setRange(0, 100); self.tracer_tolerance.setValue(20)
            tools.addWidget(QLabel('Size px'), 0, 4+int(self._ai)); tools.addWidget(self.tracer_size, 0, 5+int(self._ai))
            tools.addWidget(QLabel('Tolerance ΔE'), 0, 6+int(self._ai)); tools.addWidget(self.tracer_tolerance, 0, 7+int(self._ai))
            self.tracer_snap = QCheckBox('Snap to edges'); self.tracer_snap.setObjectName('tracer_snap')
            self.tracer_edge_stop = QCheckBox('Edge stop'); self.tracer_edge_stop.setObjectName('tracer_edge_stop'); self.tracer_edge_stop.setChecked(True)
            tools.addWidget(self.tracer_snap, 1, 0, 1, 2); tools.addWidget(self.tracer_edge_stop, 1, 2, 1, 2)
            for i, (text, name, callback) in enumerate((('Refine', 'refine', self.refine), ('Clear frame', 'clear', self.clear_frame),
                    ('Undo', 'undo', self.mask_undo), ('Redo', 'redo', self.mask_redo))):
                tools.addWidget(button(text, name, callback), 1, i+4)
            self.tracer_size.valueChanged.connect(self._tool_changed)
            self.tracer_refine.setToolTip('Refine the mask with GrabCut.')
            layout.addWidget(self.tools)
            splitter = QSplitter(); self.frame_view = FrameView(); splitter.addWidget(self.frame_view)
            right = QWidget(); r = QVBoxLayout(right); r.setContentsMargins(0, 0, 0, 0)
            self.scope_preview = ScopePreview(); r.addWidget(self.scope_preview, 1)
            caption = QLabel("This frame's strokes, before smoothing and the point budget"); caption.setWordWrap(True)
            r.addWidget(caption); self.budget = QLabel(); self.budget.setWordWrap(True); r.addWidget(self.budget)
            splitter.addWidget(right); layout.addWidget(splitter, 1)
            self.frame_view.painted.connect(self.apply_paint); self.frame_view.clicked.connect(self.apply_wand)
            self.scrubber = RangeScrubber(); layout.addWidget(self.scrubber)
            timing = QHBoxLayout(); layout.addLayout(timing)
            def number(name, value, low, high, decimals=2):
                b = QDoubleSpinBox(); b.setObjectName('tracer_'+name); b.setDecimals(decimals)
                b.setRange(low, high); b.setKeyboardTracking(False); b.setValue(value)
                setattr(self, 'tracer_'+name, b); return b
            for name, label in (('in', 'In s'), ('out', 'Out s')):
                timing.addWidget(QLabel(label)); timing.addWidget(number(name, 0 if name == 'in' else 1, 0, 1e8, 3))
                timing.addWidget(button('Set '+label.split()[0], 'set_'+name, lambda _=False, name=name: self._set_boundary(name)))
            timing.addStretch()
            self.strip = ConfidenceStrip(); self.strip.sought.connect(self.seek_frame); layout.addWidget(self.strip)
            navigation = QHBoxLayout(); layout.addLayout(navigation)
            for text, name, callback in (('◀', 'previous', lambda: self.seek_frame(self.current-1)),
                    ('▶', 'next', lambda: self.seek_frame(self.current+1)),
                    ('Previous keyframe', 'previous_key', lambda: self._seek_key(-1)),
                    ('Next keyframe', 'next_key', lambda: self._seek_key(1))):
                navigation.addWidget(button(text, name, callback))
            self.frame_status = QLabel('Reading video…'); navigation.addWidget(self.frame_status, 1)
            navigation.addWidget(button('Track', 'track', self._track))
            navigation.addWidget(button('Remove keyframe', 'remove_key', self.remove_keyframe))
            self.settings_area = QScrollArea(); self.settings_area.setObjectName('tracer_settings')
            self.settings_area.setWidgetResizable(True); self.settings_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.settings_area.setMinimumHeight(80); self.settings_area.setMaximumHeight(290)
            settings_widget = QWidget(); grid = QGridLayout(settings_widget); self.settings_area.setWidget(settings_widget)
            layout.addWidget(self.settings_area)
            self.tracer_rate = QComboBox(); self.tracer_rate.setObjectName('tracer_rate')
            for text, data in (('Source (≤ 30 fps)', None), ('15 fps', 15.), ('24 fps', 24.), ('30 fps', 30.)): self.tracer_rate.addItem(text, data)
            self.tracer_points = QSpinBox(); self.tracer_points.setRange(64, 4000); self.tracer_points.setValue(600)
            self.tracer_auto_detail = QCheckBox('Auto')
            self.tracer_auto_detail.setChecked(self.target.trace is None)
            self._auto_text = ''
            self.tracer_points.setEnabled(not self.tracer_auto_detail.isChecked())
            self.tracer_smoothing_preset = QComboBox()
            self.tracer_smoothing_preset.addItems([name for name, _ in SMOOTHING_PRESETS] + [CUSTOM])
            self.tracer_mode = QComboBox(); self.tracer_mode.addItems(MODES)
            self.tracer_strokes = QSpinBox(); self.tracer_strokes.setRange(1, 32); self.tracer_strokes.setValue(8)
            self.tracer_mask = QComboBox(); self.tracer_mask.addItems(('Brush', 'Brightness'))
            self.tracer_work_size = QComboBox()
            for size in WORK_SIZES: self.tracer_work_size.addItem(str(size), size)
            self.tracer_work_size.setCurrentIndex(1)
            fields = [('Rate', 'rate'), ('Detail', 'points'), ('Auto detail', 'auto_detail'), ('Mode', 'mode'), ('Strokes', 'strokes'),
                ('Minimum length %', 'min_length'), ('Smoothing', 'smoothing_preset'), ('Smoothing %', 'smoothing'), ('Mask', 'mask'),
                ('Brightness threshold %', 'threshold'), ('Invert', 'invert'), ('Fill holes', 'fill_holes'),
                ('Mirror', 'mirror'), ('Working size', 'work_size'), ('Crop left %', 'crop_left'),
                ('Crop top %', 'crop_top'), ('Crop right %', 'crop_right'), ('Crop bottom %', 'crop_bottom')]
            self.threshold_labels = []
            if self._ai:
                self.tracer_tracker = QComboBox()
                for text, data in (('Optical flow', 'flow'), ('Smart track (AI)', 'smart')):
                    self.tracer_tracker.addItem(text, data)
                self.tracer_precision = QComboBox()
                for text, data in (('Half (fp16)', 'half'), ('Full (fp32)', 'full')):
                    self.tracer_precision.addItem(text, data)
                self.tracer_precision.setCurrentIndex(self.tracer_precision.findData(trace_ai.default_precision()))
                self.tracer_precision.setToolTip('Half is faster on a graphics card; Full is the exact model and is faster on the CPU.')
                self._tracker_value = 'flow'
                self._precision_value = self.tracer_precision.currentData()
                fields.insert(7, ('Tracker', 'tracker'))
                fields.insert(8, ('Precision', 'precision'))
            self._fields = []; self._settings_grid = grid
            for i, (label, name) in enumerate(fields):
                if name in ('min_length', 'smoothing', 'threshold', 'crop_left', 'crop_top', 'crop_right', 'crop_bottom'):
                    number(name, 2 if name == 'min_length' else 50 if name == 'threshold' else 0, 0, 50 if name == 'min_length' else 100)
                elif name in ('invert', 'fill_holes', 'mirror'): setattr(self, 'tracer_'+name, QCheckBox())
                widget = getattr(self, 'tracer_'+name); widget.setObjectName('tracer_'+name)
                if isinstance(widget, QSpinBox): widget.setKeyboardTracking(False)
                row, col = divmod(i, 3); caption = QLabel(label); caption.setWordWrap(True)
                grid.addWidget(caption, row, col*2); grid.addWidget(widget, row, col*2+1)
                self._fields.append((name, caption, widget))
                if name in ('threshold', 'invert'): self.threshold_labels.extend((caption, widget))
                if isinstance(widget, QComboBox): widget.currentIndexChanged.connect(self._mask_changed if name == 'mask' else self._tracker_changed if name in ('tracker', 'precision') else self._settings_changed)
                elif isinstance(widget, QCheckBox): widget.toggled.connect(self._settings_changed)
                else: widget.valueChanged.connect(self._settings_changed)
            for col in (1, 3, 5): grid.setColumnStretch(col, 1)
            self._update_smoothing()
            self._update_auto()
            self.tracer_sound = QCheckBox("Also add the video's sound at the playhead"); self.tracer_sound.setObjectName('tracer_sound'); layout.addWidget(self.tracer_sound)
            bottom = QHBoxLayout(); layout.addLayout(bottom)
            self.tracer_status = QLabel('Reading video…'); self.tracer_status.setObjectName('tracer_status'); self.tracer_status.setWordWrap(True)
            bottom.addWidget(self.tracer_status, 1)
            bottom.addWidget(button('Update object' if self.target.mode == 'update' else 'Bake', 'bake', self.bake))
            bottom.addWidget(button('Close', 'close', self.close))
            self.tracer_bake.setEnabled(False)
            self.tracer_in.valueChanged.connect(lambda: self._range_changed('in'))
            self.tracer_out.valueChanged.connect(lambda: self._range_changed('out'))
            self.scrubber.sought.connect(self.seek_time); self.scrubber.rangeChanged.connect(self._handle_range)
            self._shortcuts = []
            for key, callback in (('B', self.tracer_brush.click), ('W', self.tracer_wand.click),
                    ('[', lambda: self.tracer_size.setValue(self.tracer_size.value()-1)),
                    (']', lambda: self.tracer_size.setValue(self.tracer_size.value()+1)),
                    ('Left', lambda: self.seek_frame(self.current-1)), ('Right', lambda: self.seek_frame(self.current+1)),
                    ('Ctrl+Z', self.mask_undo), ('Ctrl+Shift+Z', self.mask_redo)):
                shortcut = QShortcut(QKeySequence(key), self); shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(callback); self._shortcuts.append((key, shortcut))
            QApplication.instance().focusChanged.connect(self._shortcut_focus)
            if self._ai:
                shortcut = QShortcut(QKeySequence('S'), self); shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(self.tracer_smart.click); self._shortcuts.append(('S', shortcut))
            self._tool_changed(); self._mask_visibility(); self.refresh_sound()

        def _shortcut_focus(self, *_):
            focus = QApplication.focusWidget()
            editing = isinstance(focus, (QAbstractSpinBox, QLineEdit, QComboBox))
            for key, shortcut in self._shortcuts:
                shortcut.setEnabled(not editing and (key in ('Left', 'Right') or self.tracer_mask.currentText() == 'Brush'))

        def refresh_sound(self):
            composer = self.owner.workspace == 'Composer'
            self.tracer_sound.setEnabled(composer and self._has_audio and not self._baking)
            self.tracer_sound.setText("Also add the video's sound at the playhead" +
                (' (no sound in this video)' if self.info is not None and not self._has_audio else ''))
            self.tracer_sound.setToolTip('Sound can only be added in Composer.' if not composer else
                                        '' if self._has_audio else 'This video has no sound.')

        def _tool_changed(self, *_):
            tool = self.tool_group.checkedButton()
            if not self._ai or tool is not self.tracer_smart:
                self._previous_tool = tool
            self.frame_view.wand = self.tracer_wand.isChecked() or (self._ai and self.tracer_smart.isChecked())
            self.frame_view.subtract = self.tracer_subtract.isChecked()
            self.frame_view.radius = self.tracer_size.value()/2
            self.frame_view.update()

        def _smart_clicked(self, *_):
            self._ensure_models('tool', ('select',))
            if not self._closed: self._tool_changed()

        def _mask_visibility(self):
            brightness = self.tracer_mask.currentText() == 'Brightness'
            self.tools.setVisible(not brightness)
            for widget in self.threshold_labels: widget.setVisible(brightness)
            visible = [(c, w) for n, c, w in self._fields
                       if (n not in ('tracker', 'precision') if brightness else n not in ('threshold', 'invert'))
                       and (n != 'precision' or self.tracer_tracker.currentData() == 'smart')]
            if self._ai:
                for n, c, w in self._fields:
                    if n in ('tracker', 'precision'):
                        show = not brightness and (n == 'tracker' or self.tracer_tracker.currentData() == 'smart')
                        c.setVisible(show); w.setVisible(show)
            for _, c, w in self._fields:
                self._settings_grid.removeWidget(c); self._settings_grid.removeWidget(w)
            for i, (c, w) in enumerate(visible):
                row, col = divmod(i, 3)
                self._settings_grid.addWidget(c, row, col*2); self._settings_grid.addWidget(w, row, col*2+1)
            self.settings_area.setMinimumHeight(min(250, self.settings_area.widget().sizeHint().height()+4))
            self._shortcut_focus()

        def _mask_changed(self, *_):
            if self.info is None: return
            self.tracer_fill_holes.setChecked(self.tracer_mask.currentText() == 'Brightness')
            self._settings_changed()

        def _tracker(self):
            if not self._ai or self.tracer_tracker.currentData() == 'flow': return 'flow'
            return 'sam2-' + self.tracer_precision.currentData()

        def _tracker_changed(self, *_):
            trigger = 'precision' if self.sender() is self.tracer_precision else 'tracker'
            if self._tracker() != 'flow':
                self._ensure_models(trigger, (trace_ai.track_part(self.tracer_precision.currentData()),))
                if self._closed: return
                if (self.tracer_tracker.currentData(), self.tracer_precision.currentData()) == (
                        self._tracker_value, self._precision_value): return
            self._tracker_value = self.tracer_tracker.currentData()
            self._precision_value = self.tracer_precision.currentData()
            self._mask_visibility()
            if self.session is not None:
                self.workers.submit('track', lambda cancel: None)
                self.session.clear_tracked()
                self._auto_track(); self._preview()

        def _ensure_models(self, trigger, parts):
            def revert():
                if trigger == 'tool':
                    previous = getattr(self, '_previous_tool', self.tracer_brush)
                    blocked = previous.blockSignals(True)
                    previous.setChecked(True); previous.blockSignals(blocked)
                    self._tool_changed()
                elif trigger in ('tracker', 'precision'):
                    widget = getattr(self, 'tracer_'+trigger)
                    blocked = widget.blockSignals(True)
                    widget.setCurrentIndex(widget.findData(getattr(self, '_'+trigger+'_value')))
                    widget.blockSignals(blocked)
                    self._mask_visibility()
            missing = tuple(p for p in parts if not trace_ai.installed((p,)))
            if not missing: return True
            if trace_ai.current_download() is not None:
                self.tracer_status.setText('Wait for the AI models to finish downloading.')
                revert()
                return False
            box = QMessageBox(self); box.setObjectName('tracer_ai_consent')
            box.setWindowTitle('Download the AI models'); box.setIcon(QMessageBox.Icon.Question)
            box.setText('This action needs ' + ', '.join(
                f'{p} ({trace_ai.PART_BYTES[p]/1e6:.0f} MB)' for p in missing)
                + f' from {trace_ai.model_host()}. '
                + "These are Meta's SAM 2.1 model under the Apache License 2.0, "
                + "exported by phosphor from Meta's checkpoint, and stored in the app's data folder. "
                + 'Show Details… for the full licence.')
            box.setDetailedText(trace_ai.license_text())
            accept = box.addButton('Download', QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            self.owner.run_dialog(box)
            if self._closed: return False
            accepted = box.clickedButton() is accept
            box.deleteLater()
            if accepted:
                job = trace_ai.current_download()
                if job is not None and not set(missing).issubset(job.parts):
                    self.tracer_status.setText('Wait for the AI models to finish downloading.')
                    revert()
                    return False
                if job is None:
                    self._download_job = job = trace_ai.start_download(missing)
                self._observed_download = job
            else:
                revert()
            return False

        def _get_segmenter(self, cancel, workers, part):
            if cancel(): raise TrackCancelled()
            with self._segmenter_lock:
                if cancel(): raise TrackCancelled()
                if self._segmenter is None:
                    segmenter = trace_ai.Segmenter()
                    if cancel(): raise TrackCancelled()
                    self._segmenter = segmenter
                segmenter = self._segmenter
            if not segmenter.loaded(part):
                status = 'Loading the AI model…'
                if workers is self.workers: self._ai_status = status
                try:
                    segmenter.load(part)
                finally:
                    if workers is self.workers and self._ai_status == status: self._ai_status = ''
            if cancel(): raise TrackCancelled()
            return segmenter if part == 'select' else segmenter.tracker(part)

        def _auto_track(self):
            if self._tracker() == 'flow': self._track()

        def _settings(self):
            brightness = self.tracer_mask.currentText() == 'Brightness'
            preset = self.tracer_smoothing_preset.currentText()
            fps = trace_rate(self.tracer_rate.currentData(), self.info.fps) if self.info else 30
            smoothing = self.tracer_smoothing.value()/100 if preset == CUSTOM else smoothing_value(preset, fps)
            return TraceSettings(points=self.tracer_points.value(), mode=self.tracer_mode.currentText(),
                simplify=getattr(self, '_simplify', .5),
                max_strokes=self.tracer_strokes.value(), min_length=self.tracer_min_length.value()/100,
                smoothing=smoothing, fill_holes=self.tracer_fill_holes.isChecked(),
                mirror=self.tracer_mirror.isChecked(), threshold=self.tracer_threshold.value()/100 if brightness else .5,
                invert=self.tracer_invert.isChecked() if brightness else False,
                work_size=self.tracer_work_size.currentData(),
                crop=(self.tracer_crop_left.value()/100, self.tracer_crop_top.value()/100,
                      1-self.tracer_crop_right.value()/100, 1-self.tracer_crop_bottom.value()/100))

        def _settings_changed(self, *_):
            self._update_smoothing(); self._update_auto()
            if self.info is None: return
            self._mask_visibility()
            fps = trace_rate(self.tracer_rate.currentData(), self.info.fps)
            size = working_size(self.info, self.tracer_work_size.currentData())
            if self.session and (fps != self.session.fps or size != (self.session.width, self.session.height)):
                self.debounce.start()
            self._preview_signature = None; self._preview(); self._budget()

        def _update_smoothing(self):
            preset = self.tracer_smoothing_preset.currentText()
            self.tracer_smoothing.setEnabled(preset == CUSTOM)
            if preset != CUSTOM:
                fps = trace_rate(self.tracer_rate.currentData(), self.info.fps) if self.info else 30
                blocked = self.tracer_smoothing.blockSignals(True)
                self.tracer_smoothing.setValue(smoothing_value(preset, fps)*100)
                self.tracer_smoothing.blockSignals(blocked)

        def _update_auto(self):
            auto = self.tracer_auto_detail.isChecked()
            self.tracer_points.setEnabled(not auto)
            tooltip = ('Detail from the playback rate and the highest note that drives the trace: '
                       'two points per sample of one cycle, 128 to 1,500.')
            self.tracer_auto_detail.setToolTip(tooltip)
            try:
                try:
                    rate = self.owner.audio.expected_rate()
                except Exception:
                    rate = getattr(getattr(self.owner, 'audio', None), 'sample_rate', 48000)
                notes = (composer_range(self.owner.project, self.target.clip_index)
                         if self.owner.workspace == 'Composer' else sandbox_range(self.owner.scene.settings))
                fps = trace_rate(self.tracer_rate.currentData(), self.info.fps) if self.info else 30
                frames = self.session.count if self.session else frame_total(self.tracer_in.value(), self.tracer_out.value(), fps)
                points = auto_points(rate, notes.top_hz, frames, self.tracer_strokes.value())
                self._auto_text = describe(rate, notes, points)
                self.tracer_auto_detail.setToolTip(tooltip + '\n' + self._auto_text)
                if auto:
                    blocked = self.tracer_points.blockSignals(True)
                    self.tracer_points.setValue(points)
                    self.tracer_points.blockSignals(blocked)
                return points
            except (TypeError, ValueError):
                return None

        def changeEvent(self, event):
            super().changeEvent(event)
            if (event.type() == QEvent.Type.ActivationChange and self.isActiveWindow()
                    and hasattr(self, 'tracer_auto_detail')):
                self._update_auto(); self._budget()

        def _budget(self):
            if self.session is None or self.cache is None: return False
            try:
                settings = self._settings(); settings.validate()
                count = self.session.count; budget = max_points(count)
                if settings.points > budget:
                    raise ValueError(f'At this length a trace holds at most {budget:,} points per frame. Lower the detail or shorten the trace.')
                self.budget.setText(f'{count:,} frames · up to {budget:,} points per frame')
                valid = True
            except (TypeError, ValueError) as error:
                self.budget.setText(str(error)); valid = False
            if self.tracer_auto_detail.isChecked():
                self.budget.setText(self.budget.text() + ' · Auto: ' + self._auto_text)
            self.tracer_bake.setEnabled(valid and not self._baking and not self.debounce.isActive())
            return valid

        def _load_recipe(self):
            trace = self.target.trace
            start, end = (trace.start, trace.end) if trace else (0., min(self.info.duration, 10.))
            settings = trace.settings if trace else TraceSettings(fill_holes=False)
            self._simplify = settings.simplify
            widgets = [getattr(self, 'tracer_'+name) for name in ('in', 'out', 'rate', 'points', 'mode', 'strokes', 'mask',
                'min_length', 'smoothing_preset', 'smoothing', 'auto_detail', 'threshold', 'invert', 'fill_holes', 'mirror', 'work_size',
                'crop_left', 'crop_top', 'crop_right', 'crop_bottom')]
            if self._ai: widgets.extend((self.tracer_tracker, self.tracer_precision))
            for widget in widgets: widget.blockSignals(True)
            self.tracer_in.setMaximum(self.info.duration); self.tracer_out.setMaximum(self.info.duration)
            self.tracer_in.setValue(start); self.tracer_out.setValue(end)
            self.tracer_rate.setCurrentIndex(max(0, self.tracer_rate.findData(trace.fps if trace else None)))
            fps = trace_rate(self.tracer_rate.currentData(), self.info.fps)
            self.tracer_smoothing_preset.setCurrentText(smoothing_preset(settings.smoothing, trace.fps if trace else fps))
            # Keep a stored detail untouched until the load-time Auto comparison below.
            self.tracer_auto_detail.setChecked(False)
            self.tracer_points.setValue(settings.points); self.tracer_mode.setCurrentText(settings.mode)
            self.tracer_strokes.setValue(settings.max_strokes)
            for name in ('min_length', 'smoothing', 'threshold'): getattr(self, 'tracer_'+name).setValue(getattr(settings, name)*100)
            for name in ('invert', 'fill_holes', 'mirror'): getattr(self, 'tracer_'+name).setChecked(getattr(settings, name))
            self.tracer_work_size.setCurrentIndex(self.tracer_work_size.findData(settings.work_size))
            for name, value in zip(('crop_left', 'crop_top', 'crop_right', 'crop_bottom'),
                    (settings.crop[0], settings.crop[1], 1-settings.crop[2], 1-settings.crop[3])):
                getattr(self, 'tracer_'+name).setValue(value*100)
            self.tracer_mask.setCurrentText('Brightness' if trace and settings.brush is None else 'Brush')
            self._update_smoothing()
            smart = bool(settings.brush and settings.brush.tracker.startswith('sam2-'))
            if self._ai:
                self.tracer_tracker.setCurrentIndex(1 if smart else 0)
                self.tracer_precision.setCurrentIndex(self.tracer_precision.findData(
                    trace_ai.tracker_precision(settings.brush.tracker) if smart else trace_ai.default_precision()))
                self._tracker_value = self.tracer_tracker.currentData()
                self._precision_value = self.tracer_precision.currentData()
            for widget in widgets: widget.blockSignals(False)
            self._mask_visibility(); self._rebase()
            if self.session is not None and trace and settings.brush:
                self.session.load_keys((key.time, key.mask()) for key in settings.brush.keyframes)
                self._auto_track()
            if smart and not self._ai:
                self.tracer_status.setText('This trace was made with Smart track; without the AI pack it is tracked with optical flow.')
            points = self._update_auto()
            blocked = self.tracer_auto_detail.blockSignals(True)
            self.tracer_auto_detail.setChecked(self.target.trace is None or settings.points == points)
            self.tracer_auto_detail.blockSignals(blocked)
            self._update_auto(); self._budget()

        def _handle_range(self, start, end):
            for widget, value in ((self.tracer_in, start), (self.tracer_out, end)):
                widget.blockSignals(True); widget.setValue(value); widget.blockSignals(False)
            self.debounce.start(); self.tracer_bake.setEnabled(False)

        def _range_changed(self, changed):
            if self.info is None or self._baking: return
            start, end = self.tracer_in.value(), self.tracer_out.value()
            step = 1/trace_rate(self.tracer_rate.currentData(), self.info.fps)
            if changed == 'in': start = max(0., min(start, self.info.duration-step)); end = min(self.info.duration, max(start+step, min(end, start+60)))
            else: end = min(self.info.duration, max(step, end)); start = max(0., min(end-step, max(start, end-60)))
            self._handle_range(start, end)
            self.scrubber.start, self.scrubber.end = start, end; self.scrubber.update()

        def _set_boundary(self, name):
            getattr(self, 'tracer_'+name).setValue(self.current_time)

        def _rebase(self):
            if self.info is None or self._baking: return
            if not self._drain_tools(): self.debounce.start(); return
            self._smart = None
            self.debounce.stop()
            try:
                start, end = self.tracer_in.value(), self.tracer_out.value()
                fps = trace_rate(self.tracer_rate.currentData(), self.info.fps)
                count = frame_total(start, end, fps); size = working_size(self.info, self.tracer_work_size.currentData())
                session = self.session.rebased(start, fps, count, *size) if self.session else TraceSession(start, fps, count, *size)
                cache = FrameCache(count, *size)
            except (OSError, ValueError) as error:
                self.tracer_status.setText(str(error)); self.tracer_bake.setEnabled(False); return
            self._retire(self.cache)
            self.session, self.cache = session, cache
            self._session_serial += 1
            self._update_auto()
            self._undo.clear(); self._redo.clear(); self._maps = None
            self.strip.session = self.session; self._version = -1; self._ready_count = -1
            self.scrubber.duration = self.info.duration; self.scrubber.start = start; self.scrubber.end = end; self.scrubber.fps = fps
            self.scrubber.ready = self.cache.ready_copy()
            session, cache, path, ffmpeg = self.session, self.cache, self.path, self.ffmpeg
            def decode(cancel):
                # Never retain the memmap as a Workers result: Windows must delete it on close.
                decode_frames(ffmpeg, path, start, end, fps, size,
                              pix_fmt='rgb24', out=cache.data, sink=cache.mark_ready, cancel=cancel)
            self.workers.submit('decode', decode)
            self.seek_frame(min(self.current, count-1)); self._auto_track(); self._budget()

        def seek_time(self, t):
            if self.session is None: return
            self.current_time = t; self.scrubber.time = t; self.scrubber.update()
            index = round((t-self.session.start)*self.session.fps)
            if 0 <= index < self.session.count: self.seek_frame(index)
            else:
                self._smart = None
                self.frame_view.setEnabled(False)
                self.frame_view.overlay = None
                self.frame_view.update(); self.frame_status.setText('Outside In–Out')
                self.scope_preview.strokes = ([], []); self.scope_preview.update()
                self.workers.submit('still', self._still, t)

        def _still(self, t, cancel):
            return t, decode_still(self.ffmpeg, self.path, t, (self.session.width, self.session.height), cancel=cancel)

        def seek_frame(self, i):
            if self.session is None: return
            if self.current != max(0, min(self.session.count-1, int(i))): self._smart = None
            self.current = max(0, min(self.session.count-1, int(i)))
            self.current_time = float(self.session.times[self.current]); self.scrubber.time = self.current_time
            self.strip.current = self.current; self.strip.update(); self.scrubber.update()
            self.frame_view.setEnabled(not self._baking)
            self._maps = None; self._frame_signature = None; self._preview_signature = None
            self._display_frame(); self._preview()

        def _seek_key(self, direction):
            if not self.session: return
            keys = sorted(i for i in self.session.key_frames() if (i-self.current)*direction > 0)
            if keys: self.seek_frame(keys[0] if direction > 0 else keys[-1])

        def _display_frame(self):
            if self.session is None or self.cache is None: return
            if abs(self.current_time-self.session.times[self.current]) > .0001: return
            signature = (self.current, bool(self.cache.ready_copy()[self.current]))
            if signature == self._frame_signature: return
            self._frame_signature = signature
            frame = self.cache.frame(self.current)
            if frame is not None: self.frame_view.set_frame(frame)
            else: self.workers.submit('still', self._still, self.current_time)

        def _preview(self):
            if self.session is None or self.cache is None or self._baking: return
            try: self._settings().validate()
            except (TypeError, ValueError) as error:
                self.tracer_status.setText(str(error)); self._validation_error = True; return
            if getattr(self, '_validation_error', False):
                self.tracer_status.clear(); self._validation_error = False
            if abs(self.current_time-self.session.times[self.current]) > .0001: return
            i, session, cache, settings = self.current, self.session, self.cache, self._settings()
            if not cache.ready_copy()[i]: return
            signature = (i, session.version, settings, self.tracer_mask.currentText())
            if signature == self._preview_signature: return
            self._preview_signature = signature
            brush_mode = self.tracer_mask.currentText() == 'Brush'
            if brush_mode: settings = replace(settings, brush=PREVIEW_BRUSH)  # frame_strokes takes masks only for brush traces.
            def work(cancel):
                gray = cache.gray(i); mask = session.mask_at(i) if brush_mode else None
                if brush_mode and mask is None: mask = np.zeros(gray.shape, bool)
                strokes = frame_strokes(gray, settings, mask=mask)
                if mask is None:
                    mask = gray >= settings.threshold*255
                    if settings.invert: mask = ~mask
                if settings.fill_holes: mask = binary_fill_holes(mask)
                # A one-pixel outline in the source mask, with a translucent interior.
                outline = mask & ~cv2.erode(mask.astype(np.uint8), np.ones((3, 3), np.uint8),
                                           borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
                rgba = np.zeros((*mask.shape, 4), np.uint8); rgba[mask] = (57, 255, 106, 65); rgba[outline] = (57, 255, 106, 230)
                self._pace()
                return signature, strokes, rgba
            self.workers.submit('preview', work)

        def _pace(self):
            if getattr(self.owner.audio, 'running', False): time.sleep(.002)

        def _track(self):
            if self.session is None or self.cache is None or self._baking: return
            part = trace_ai.track_part(trace_ai.tracker_precision(self._tracker())) if self._tracker() != 'flow' else None
            smart = part is not None
            if smart and not self._ensure_models('work', (part,)): return
            session, cache, near = self.session, self.cache, self.current
            if session.key_frames():
                workers = self.workers
                def work(cancel):
                    start = session.key_serial
                    session.track(cache, cancel=(lambda: cancel() or session.key_serial != start) if smart else cancel,
                                  order_near=near, pace=self._pace,
                                  tracker=self._get_segmenter(cancel, workers, part) if smart else None)
                self.workers.submit('track', work)

        def _edit(self, kind, points=None, subtract=False):
            if self.session is None or self.cache is None or self._baking or self.debounce.isActive(): return
            if abs(self.current_time-self.session.times[self.current]) > .0001: return
            if self.tracer_mask.currentText() != 'Brush': return
            i, session, cache = self.current, self.session, self.cache
            if not cache.ready_copy()[i]: return
            request = None
            frame_key = (self._session_serial, i)
            if kind == 'smart':
                if not self._ensure_models('work', ('select',)): return
                previous = self._smart[2] if self._smart is not None and self._smart[:2] == frame_key else ()
                smart_points = previous + ((points[0], points[1], not subtract),)
                request = self._smart = (*frame_key, smart_points)
            else: self._smart = None
            maps = self._maps
            size, tolerance = self.tracer_size.value()/2, self.tracer_tolerance.value()
            snap, edge_stop = self.tracer_snap.isChecked(), self.tracer_edge_stop.isChecked()
            workers = self.workers
            def work(cancel):
                rgb = cache.frame(i); before = session.key_frames().get(i)
                before = None if before is None else before.copy()
                mask = session.mask_at(i)
                if mask is None: mask = np.zeros(rgb.shape[:2], bool)
                if kind in ('wand', 'paint') and (kind == 'wand' or snap):
                    if maps is not None and maps[0] == (id(session), i): _, lab, edges = maps
                    else: lab, edges = brush.lab_image(rgb), brush.edge_map(rgb)
                if kind == 'smart':
                    if cancel(): raise TrackCancelled()
                    result = self._get_segmenter(cancel, workers, 'select').select(rgb, smart_points, frame_key=frame_key)
                elif kind == 'wand': result = brush.magic_wand(mask, lab, edges, points, tolerance, add=not subtract, edge_stop=edge_stop)
                elif kind == 'paint':
                    result = brush.snap_stamp(mask, lab, edges, points, size, tolerance, add=not subtract) if snap else brush.stamp(mask, points, size, add=not subtract)
                elif kind == 'refine': result = brush.grabcut_refine(mask, rgb)
                else: result = np.zeros(mask.shape, bool)
                if kind == 'smart' and cancel(): raise TrackCancelled()
                session.set_key(i, result)
                computed = ((id(session), i), lab, edges) if kind == 'wand' or (kind == 'paint' and snap) else maps
                return session, i, before, computed, request, None
            def requested_work(cancel):
                try:
                    return work(cancel)
                except Exception as error:
                    return session, i, None, None, request, error
            self.workers.submit('tool', requested_work, queue=True)

        def apply_wand(self, point, subtract=False):
            self._edit('smart' if self._ai and self.tracer_smart.isChecked() else 'wand', point, subtract)
        def apply_paint(self, points, subtract=False): self._edit('paint', points, subtract)
        def refine(self): self._edit('refine')
        def clear_frame(self): self._edit('clear')

        def _remember(self, entry):
            self._undo.append(entry); self._undo[:] = self._undo[-100:]; self._redo.clear(); self._dirty = True

        def remove_keyframe(self):
            if self.session is None or self._baking or self.debounce.isActive() or not self._drain_tools(): return
            self._smart = None
            before = self.session.key_frames().get(self.current)
            if before is None: return
            self._cancel_smart_track()
            self._remember((self.current, before.copy())); self.session.remove_key(self.current); self._auto_track(); self._preview()

        def _cancel_smart_track(self):
            if self._tracker() != 'flow' and self.workers.busy('track'):
                self.workers.submit('track', lambda cancel: None)

        def _restore(self, source, destination):
            self._smart = None
            if not source or self.session is None or self._baking or self.debounce.isActive() or not self._drain_tools(): return
            i, mask = source.pop(); current = self.session.key_frames().get(i)
            destination.append((i, None if current is None else current.copy())); destination[:] = destination[-100:]
            self._cancel_smart_track()
            if mask is None: self.session.remove_key(i)
            else: self.session.set_key(i, mask)
            self._dirty = True; self.seek_frame(i); self._auto_track(); self._preview()

        def mask_undo(self): self._restore(self._undo, self._redo)
        def mask_redo(self): self._restore(self._redo, self._undo)

        def _set_baking(self, value):
            self._baking = value
            for widget in (self.tools, self.settings_area, self.scrubber, self.strip, self.tracer_in, self.tracer_out,
                           self.tracer_set_in, self.tracer_set_out, self.tracer_remove_key, self.tracer_track, self.frame_view): widget.setEnabled(not value)
            self.refresh_sound(); self._budget()

        def bake(self):
            self._update_auto()
            if self._baking or self.session is None: return
            if not self._drain_tools(): return
            if self.debounce.isActive(): self._rebase()
            if self.debounce.isActive(): return
            if not self._budget() or self.cache is None: return
            tracker = self._tracker()
            part = trace_ai.track_part(trace_ai.tracker_precision(tracker)) if tracker != 'flow' else None
            if self.tracer_mask.currentText() == 'Brush' and part and not self._ensure_models('work', (part,)): return
            # Latest wins cancels tracking/preview; decoding retains the one colour cache.
            self.workers.submit('track', lambda cancel: None)
            self.workers.submit('preview', lambda cancel: None)
            session, cache, settings = self.session, self.cache, self._settings()
            path, ffmpeg, target = self.path, self.ffmpeg, self.target
            start, end = self.tracer_in.value(), self.tracer_out.value()
            brush_mode = self.tracer_mask.currentText() == 'Brush'
            add_sound = self.tracer_sound.isChecked() and self.tracer_sound.isEnabled()
            workers = self.workers
            self.tracer_status.setText('Baking…')
            self._set_baking(True)
            def work(cancel):
                if brush_mode:
                    self._progress = 'Tracking…'
                    session.track(cache, cancel=cancel, order_near=self.current, pace=self._pace,
                                  tracker=self._get_segmenter(cancel, workers, part) if part else None)
                    saved = BrushMask(tuple(MaskKey.from_mask(t, m) for t, m in session.saved_keys()), tracker)
                    actual = replace(settings, brush=saved)
                else: actual = settings
                def progress(done, total):
                    self._progress = f'Bake {done} / {total}'; self._pace()
                progress.started = lambda pid: setattr(self, 'bake_pid', pid)
                masks = tuple(np.packbits(m.ravel()).tobytes() for m in session.all_masks()) if brush_mode else None
                job = BakeJob(str(ffmpeg), path, pathlib.Path(path).name, pathlib.Path(path).stat().st_size,
                    '', start, end, session.fps, (session.width, session.height), actual,
                    masks, (session.height, session.width), str(video_trace.store_dir()))
                trace = bake_in_process(job, progress=progress, cancel=cancel)
                # Decode the baked frames here: done lazily, the GUI thread's first plan after the bake spent
                # about 300 ms in ModelAnimation.frames for a 1,801-frame trace (HF5, vt1-04).
                animation = getattr(getattr(trace, 'model', None), 'animation', None)
                if animation is not None: animation.frames
                return trace, target, add_sound
            self.workers.submit('bake', work)

        def add_sound(self, trace):
            if self.owner.workspace != 'Composer' or not self._has_audio: return
            beat = float(self.owner.project.beats(self.owner.playhead))
            def work(cancel):
                folder = USER_DIR/'trace-audio'; folder.mkdir(parents=True, exist_ok=True)
                path = folder/f'{pathlib.Path(trace.name).stem}-{trace.fingerprint[:12]}-{round(trace.start*1000)}-{round(trace.end*1000)}.flac'
                if not path.is_file(): extract_audio(self.ffmpeg, trace.path, trace.start, trace.end, path, runner=self._runner(cancel))
                return path, beat
            self.workers.submit('audio', work)

        def _poll(self):
            self._clean_retired()
            if self._closed: return
            for channel, token, result, error in self.workers.take():
                if channel != 'tool' and token != self.workers.latest(channel): continue
                if channel == 'tool' and error is None:
                    session, i, before, maps, request, error = result
                    if error is not None and self._smart == request: self._smart = None
                if error is not None:
                    if not isinstance(error, (TrackCancelled, trace_ai.DownloadCancelled)): self.tracer_status.setText(str(error))
                    if channel == 'bake': self._set_baking(False)
                    continue
                if channel == 'probe':
                    self.info, self._has_audio = result; self.refresh_sound(); self._load_recipe()
                    if self.tracer_status.text() == 'Reading video…':
                        self.tracer_status.setText('Paint the subject with the Brush or the Wand on any frame; '
                                                   'tracking carries it through the others.')
                elif channel == 'still':
                    t, rgb = result
                    if abs(t-self.current_time) < .0001: self.frame_view.set_frame(rgb)
                elif channel == 'tool':
                    if session is self.session:
                        self._cancel_smart_track()
                        self._maps = maps
                        self._remember((i, before)); self._auto_track(); self._preview()
                elif channel == 'preview':
                    if result is None: continue
                    signature, strokes, rgba = result
                    if signature == self._preview_signature:
                        self.scope_preview.strokes = strokes; settings = signature[2]
                        x0, y0, x1, y1 = settings.crop
                        self.scope_preview.extent = (max(1, int(x1*self.session.width)-int(x0*self.session.width)),
                                                     max(1, int(y1*self.session.height)-int(y0*self.session.height)))
                        self.scope_preview.mirror = settings.mirror; self.scope_preview.update()
                        self.frame_view.overlay = QImage(rgba.data, rgba.shape[1], rgba.shape[0], rgba.strides[0], QImage.Format.Format_RGBA8888).copy()
                        self.frame_view.crop = settings.crop; self.frame_view.update()
                elif channel == 'bake':
                    self._set_baking(False)
                    if self.owner.tracer_baked(*result):
                        self._dirty = False; self.tracer_status.setText('Baked.')
                elif channel == 'audio':
                    path, beat = result
                    if self.owner.workspace == 'Composer': self.owner.add_audio_clip_files([str(path)], beat=beat)
            if self._ai_status:
                self.tracer_status.setText(self._ai_status)
            elif self.tracer_status.text() == 'Loading the AI model…':
                self.tracer_status.setText('Baking…' if self._baking else '')
            job = trace_ai.current_download() if self._ai else None
            if job is not None: self._observed_download = job
            job = job or self._observed_download or self._download_job
            if job is not None:
                if not job.done:
                    done, total = job.progress()
                    if job.running:
                        self.tracer_status.setText(f'Downloading the AI models… {done/1e6:.0f} / {total/1e6:.0f} MB')
                elif job is not self._reported_download:
                    self._reported_download = job
                    if job.error is None: self.tracer_status.setText('AI models installed.')
                    elif not isinstance(job.error, trace_ai.DownloadCancelled): self.tracer_status.setText(str(job.error))
                    elif self.tracer_status.text().startswith(('Downloading the AI models…', 'Wait for the AI models')):
                        self.tracer_status.clear()
            if self.session is not None and self.cache is not None:
                ready_count = self.cache.ready_count()
                self.scrubber.ready = self.cache.ready_copy()
                if self._version != self.session.version or ready_count != self._ready_count:
                    self._version = self.session.version; self._ready_count = ready_count
                    self._display_frame(); self._preview(); self.strip.update(); self.scrubber.update()
                state = self.session.state(self.current)
                text = f'Frame {self.current+1} / {self.session.count} · '+('untracked' if state == 'none' else state)
                if abs(self.current_time-self.session.times[self.current]) > .0001: text = 'Outside In–Out'
                if self.frame_status.text() != text: self.frame_status.setText(text)
                outside = self.session.outside_count()
                status = self.tracer_status.text()
                changed = outside != getattr(self, '_outside_count', None)
                smart_hint = 'Press Track to carry the mask through the other frames with Smart track.'
                idle = not status or 'keyframes are outside' in status or (self._ai and status == smart_hint)
                if self._tracker() != 'flow' and status.startswith('Paint the subject with the Brush'): idle = True
                if changed and status.startswith('Paint the subject with the Brush'): idle = True
                if not self._baking and idle:
                    if outside:
                        message = f'{outside} keyframes are outside In–Out and will not be saved'
                        if status != message: self.tracer_status.setText(message)
                    elif (self._tracker() != 'flow' and not self.workers.busy('track')
                            and self.tracer_mask.currentText() == 'Brush' and self.session.pending_segments()):
                        if status != smart_hint: self.tracer_status.setText(smart_hint)
                    elif status: self.tracer_status.clear()
                self._outside_count = outside
                progress = f'Track {self.session.tracked_count()} / {self.session.count}'
                label = (progress if self._progress == 'Tracking…' else self._progress) if self._baking else progress if self.workers.busy('track') else 'Track'
                if self.tracer_track.text() != label: self.tracer_track.setText(label)

        def wait_idle(self, timeout=30.):
            """Smoke hook: pump events until queued results and all visible work have landed."""
            deadline = time.monotonic()+timeout
            while time.monotonic() < deadline:
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
                self._poll()
                if not self.debounce.isActive() and not any(self.workers.busy(c) for c in
                        ('probe', 'still', 'decode', 'tool', 'track', 'preview', 'bake', 'audio')) and (
                        self._download_job is None or self._download_job.done):
                    self._poll(); return True
                time.sleep(.005)
            raise TimeoutError('Video Tracer workers did not become idle: '+self.tracer_status.text())

        def confirm_close(self):
            if not self._drain_tools(): return False
            return not self.unbaked_work or self.owner.ask('Close the Video Tracer',
                'Close without baking? Your brush work is lost.')

        def dispose(self):
            """An already-approved owner shutdown, before releasing native views."""
            self._allow_close = True; self.close()

        def closeEvent(self, event):
            if not (self._allow_close or getattr(self.owner, 'force_close', False)) and not self.confirm_close(): event.ignore(); return
            self.timer.stop(); self.debounce.stop()
            if self._download_job is not None: self._download_job.cancel()
            self._retire(self.cache); self.cache = None
            self._clean_retired()
            # Keep retired mappings alive until their daemon readers exit, even after UI deletion.
            retired = self._retired; self._retired = []
            def cleanup():
                for workers, cache in retired:
                    while not workers.exited(): time.sleep(.05)
                    if cache is not None: cache.close()
            if retired: threading.Thread(target=cleanup, daemon=True).start()
            self._closed = True
            if getattr(self.owner, 'video_tracer', None) is self: self.owner.video_tracer = None
            event.accept(); self.deleteLater()

    return {cls.__name__: cls for cls in (FrameView, ScopePreview, RangeScrubber, ConfidenceStrip, VideoTracerWindow)}
