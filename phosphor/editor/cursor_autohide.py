"""Cursor auto-hide (EF1): in Trace only and the pop-out's full screen the pointer shows while the
mouse moves and hides after `idle` seconds without movement.

Movement is seen two ways, each against its own last position: mouse and hover events on the
targets (by the event's global position, so Qt Quick's repeated hover events over a repainting
item never count), and a 250 ms check of QCursor.pos() for movement the targets don't see.
`clock` and `position` are injectable so smokes can run without waiting.
"""
import time

from PySide6.QtCore import QObject, QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QCursor


class CursorAutoHide(QObject):
    shown_changed = Signal(bool)

    def __init__(self, targets, restore=Qt.CursorShape.ArrowCursor, idle=3.0,
                 clock=time.monotonic, position=None, parent=None):
        super().__init__(parent)
        self.targets, self.restore, self.idle = targets, restore, idle
        self.clock, self.position = clock, position if position is not None else QCursor.pos
        self._active, self._hidden = False, False
        self.holds = []
        self._targets = ()
        self.timer = QTimer(self); self.timer.setInterval(250); self.timer.timeout.connect(self.check)

    @property
    def hidden(self):
        return self._hidden

    def _cursor(self, shape):
        for target in self._targets:
            target.unsetCursor() if shape is None else target.setCursor(shape)

    def set_active(self, on):
        on = bool(on)
        if on == self._active: return
        was_shown = self._active and not self._hidden
        self._active = on
        if on:
            self._targets = tuple(self.targets())
            self._last_position, self._last_event, self._last_move = self.position(), None, self.clock()
            self._hidden = False; self._cursor(Qt.CursorShape.ArrowCursor)
            for target in self._targets: target.installEventFilter(self)
            self.timer.start()
        else:
            self.timer.stop()
            for target in self._targets: target.removeEventFilter(self)
            self._cursor(self.restore); self._hidden = False; self._targets = ()
        shown = self._active and not self._hidden
        if shown != was_shown: self.shown_changed.emit(shown)

    def retarget(self):
        if not self._active: return
        self.set_active(False)
        self.set_active(True)

    def _moved(self):
        self._last_move = self.clock()
        if self._hidden:
            self._hidden = False; self._cursor(Qt.CursorShape.ArrowCursor)
            self.shown_changed.emit(True)

    def _polled(self):
        position = self.position()
        if position == self._last_position: return
        self._last_position = position; self._moved()

    def eventFilter(self, watched, event):
        if self._active and event.type() in (QEvent.Type.MouseMove, QEvent.Type.HoverMove, QEvent.Type.Enter):
            point = event.globalPosition().toPoint() if hasattr(event, 'globalPosition') else self.position()
            if point != self._last_event:
                self._last_event = point; self._moved()
        return False

    def check(self):
        if not self._active: return
        self._polled()
        if any(hold() for hold in self.holds):
            self._moved(); return
        if not self._hidden and self.clock() - self._last_move >= self.idle:
            self._hidden = True; self._cursor(Qt.CursorShape.BlankCursor)
            self.shown_changed.emit(False)
