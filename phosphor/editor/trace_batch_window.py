"""Sequential recipe rebakes, with all scene edits delivered on the GUI thread."""
import queue
import threading
import time

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QSpinBox, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from phosphor.engine import trace_batch, trace_budget, video_trace
from phosphor.engine.trace_bake import bake_in_process
from phosphor.engine.video_decode import probe


class TraceBatchWindow(QWidget):
    def __init__(self, owner, items, workspace, clip_index, ffmpeg):
        super().__init__(owner, Qt.WindowType.Window)
        self.setObjectName('batch_window'); self.setWindowTitle('Rebake video traces')
        self.owner, self.items = owner, tuple(items)
        self.workspace, self.clip_index, self.ffmpeg = workspace, clip_index, ffmpeg
        self._thread = None; self._active = False; self._delivered = True
        self._cancel = threading.Event(); self._messages = queue.Queue()
        self._results = []; self._reasons = []; self._discard = False
        layout = QVBoxLayout(self)
        self.batch_list = QTreeWidget(); self.batch_list.setObjectName('batch_list')
        self.batch_list.setHeaderLabels(['Name', 'In–out', 'Rate', 'Points', 'Smoothing', 'Status'])
        self.batch_list.setRootIsDecorated(False)
        self.batch_list.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.batch_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.batch_list)
        self._fill_rows()
        options = QHBoxLayout(); layout.addLayout(options)
        self.batch_smoothing = QComboBox(); self.batch_smoothing.setObjectName('batch_smoothing')
        self.batch_smoothing.addItems(['Keep each'] + [name for name, _ in trace_budget.SMOOTHING_PRESETS])
        self.batch_detail = QComboBox(); self.batch_detail.setObjectName('batch_detail')
        self.batch_detail.addItems(['Keep each', 'Auto', 'Number'])
        self.batch_points = QSpinBox(); self.batch_points.setObjectName('batch_points')
        self.batch_points.setRange(64, 4000); self.batch_points.setValue(256); self.batch_points.setEnabled(False)
        self.batch_detail.currentTextChanged.connect(lambda text: self.batch_points.setEnabled(text == 'Number'))
        for caption, control in [('Smoothing', self.batch_smoothing), ('Detail', self.batch_detail)]:
            label = QLabel(caption); label.setWordWrap(True); options.addWidget(label); options.addWidget(control)
        options.addWidget(self.batch_points); options.addStretch()
        self.batch_status = QLabel('Ready.'); self.batch_status.setObjectName('batch_status')
        self.batch_status.setWordWrap(True); layout.addWidget(self.batch_status)
        buttons = QHBoxLayout(); layout.addLayout(buttons)
        for name, caption, callback in [('bake', 'Rebake', self.bake), ('cancel', 'Cancel', self.cancel),
                                        ('close', 'Close', self.close)]:
            button = QPushButton(caption); button.setObjectName('batch_' + name)
            setattr(self, 'batch_' + name, button); buttons.addWidget(button)
            button.clicked.connect(callback)
        self.batch_cancel.setEnabled(False)
        self.timer = QTimer(self); self.timer.setInterval(50); self.timer.timeout.connect(self._poll)
        self._refresh_reasons(); self.resize(900, 420)

    @property
    def running(self): return self._active

    def _fill_rows(self):
        self.batch_list.clear()
        for item in self.items:
            trace = item.trace
            QTreeWidgetItem(self.batch_list, [trace.model.name, f'{trace.start:g}–{trace.end:g}',
                f'{trace.fps:g}', str(trace.settings.points),
                trace_budget.smoothing_preset(trace.settings.smoothing, trace.fps), 'Ready'])

    def landed(self, pairs):
        """The scene now holds the new traces: a later Rebake starts from them."""
        new = {id(original): replacement for original, replacement in pairs}
        statuses = [self.batch_list.topLevelItem(i).text(5) for i in range(len(self.items))]
        self.items = tuple(trace_batch.BatchItem(new.get(id(item.trace), item.trace), item.rows, item.reason)
                           for item in self.items)
        self._fill_rows()
        for index, status in enumerate(statuses): self._status(index, status)

    @property
    def failed(self):
        return sum(self.batch_list.topLevelItem(i).text(5).startswith('Failed') for i in range(len(self.items)))

    def _status(self, index, text):
        row = self.batch_list.topLevelItem(index)
        row.setText(5, text); row.setToolTip(5, text)

    def _refresh_reasons(self):
        try: import cv2  # noqa: F401
        except ImportError: opencv = False
        else: opencv = True
        tracer = getattr(self.owner, 'video_tracer', None)
        busy = (tracer.target.trace,) if tracer is not None and tracer.target.trace is not None else ()
        self._reasons = [trace_batch.skip_reason(item.trace, opencv=opencv, busy=busy) for item in self.items]
        for index, reason in enumerate(self._reasons): self._status(index, reason or 'Ready')

    def bake(self):
        if self.running: return
        self._refresh_reasons(); self._results = []; self._cancel.clear(); self._discard = False
        self._delivered = False; self._active = True
        smoothing = self.batch_smoothing.currentText()
        detail = self.batch_detail.currentText()
        jobs = []
        for index, item in enumerate(self.items):
            if self._reasons[index]: continue
            try:
                kwargs = {}
                if detail == 'Auto':
                    try: rate = self.owner.audio.expected_rate()
                    except Exception: rate = None
                    rate = rate or getattr(self.owner.audio, 'sample_rate', None) or 48000
                    note_range = (trace_budget.composer_range(self.owner.project, self.clip_index)
                                  if self.workspace == 'Composer' else trace_budget.sandbox_range(self.owner.scene.settings))
                    kwargs = dict(sample_rate=rate, note_range=note_range)
                settings = trace_batch.batch_settings(item.trace,
                    smoothing=None if smoothing == 'Keep each' else smoothing,
                    detail='auto' if detail == 'Auto' else self.batch_points.value() if detail == 'Number' else None,
                    **kwargs)
                jobs.append((index, item.trace, settings))
            except Exception as error: self._status(index, f'Failed: {error}')
        for control in (self.batch_bake, self.batch_smoothing, self.batch_detail, self.batch_points): control.setEnabled(False)
        self.batch_cancel.setEnabled(True); self.batch_status.setText('Rebaking…')
        # Snapshot all non-worker inputs here. The worker uses no Qt objects or methods.
        messages, cancel, ffmpeg = self._messages, self._cancel, self.ffmpeg
        store, audio = video_trace.store_dir(), self.owner.audio
        def run():
            try:
                for index, trace, settings in jobs:
                    if cancel.is_set():
                        messages.put((index, 'status', 'Cancelled')); continue
                    try:
                        def progress(done, total):
                            messages.put((index, 'status', f'Working {done} / {total}'))
                            if audio.running: time.sleep(.002)
                        info = probe(ffmpeg, trace.path)
                        if cancel.is_set(): raise ValueError('Trace cancelled.')
                        job = trace_batch.batch_job(trace, settings, ffmpeg, store, info)
                        result = bake_in_process(job, progress=progress, cancel=cancel.is_set)
                        messages.put((index, 'result', (trace, result)))
                    except Exception as error:
                        messages.put((index, 'status', 'Cancelled' if cancel.is_set() else f'Failed: {error}'))
            finally: messages.put((-1, 'done', None))
        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start(); self.timer.start()

    def cancel(self): self._cancel.set()

    def _poll(self):
        while True:
            try: index, kind, payload = self._messages.get_nowait()
            except queue.Empty: break
            if kind == 'result':
                self._results.append(payload); self._status(index, 'Baked')
            elif kind == 'status': self._status(index, payload)
        if self._active and self._thread is not None and not self._thread.is_alive(): self._finish()

    def _finish(self):
        self._active = False; self.timer.stop()
        if not self._delivered and not self._discard:
            self._delivered = True
            self.owner.trace_batch_done(self, list(self._results))
        self._delivered = True
        self.batch_bake.setEnabled(True); self.batch_cancel.setEnabled(False)
        self.batch_smoothing.setEnabled(True); self.batch_detail.setEnabled(True)
        self.batch_points.setEnabled(self.batch_detail.currentText() == 'Number')

    def stop(self, wait=True, land=True):
        self.cancel()
        if not land: self._discard = True
        if wait and self._thread is not None: self._thread.join(10)
        self._poll()
        # A slow probe can outlast the bounded join. Deliver completed work now,
        # once, while retaining the worker and timer until cancellation finishes.
        if land and self.running and not self._delivered:
            self._delivered = True
            self.owner.trace_batch_done(self, list(self._results))
        return not self.running

    def wait_idle(self, timeout=90):
        deadline = time.monotonic() + timeout
        while self.running and time.monotonic() < deadline:
            loop = QEventLoop(); QTimer.singleShot(20, loop.quit); loop.exec()
            self._poll()
        self._poll()
        return not self.running and self._messages.empty()

    def closeEvent(self, event):
        if self.running:
            if not self.owner.ask('Rebake video traces', 'Stop the batch? Traces already rebaked are added to the scene.'):
                event.ignore(); return
            if not self.stop(land=True): event.ignore(); return
        self.timer.stop()
        if getattr(self.owner, 'trace_batch', None) is self: self.owner.trace_batch = None
        event.accept(); self.deleteLater()
