"""Timeline cache parity and stopped scope signal updates."""
import _path
from smoke_hc_a1 import application, editor, render
from _handcheck import check, finish, wait, wait_until
from dataclasses import replace

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from phosphor.display.phosphor import PHOSPHOR_OFF
from phosphor.editor.wheel_mapping import qt_modifier
from phosphor.engine.composition import Note


def wheel(app, view, delta, modifier):
    at = QPoint(view.gutter + 120, view.roll_top + 20)
    event = QWheelEvent(QPointF(at), QPointF(view.mapToGlobal(at)), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, qt_modifier(modifier), Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(view, event)
    assert event.isAccepted()


def same_image(view, label):
    cached = view.grab().toImage()
    view.cache_static = False
    try:
        direct = view.grab().toImage()
    finally:
        view.cache_static = True
    assert not cached.isNull() and cached == direct, label


def drag_note(app, view, start, end):
    button = Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier
    QTest.mousePress(view, button, modifiers, start)
    assert view.drag is not None and view.drag[0] == 'note-move', (view.drag, start, view.note_hit(start.x(), start.y()))
    app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(end), QPointF(view.mapToGlobal(end)),
                                    Qt.MouseButton.NoButton, button, modifiers))
    QTest.mouseRelease(view, button, modifiers, end)


app = application()
with check('p7a-02'), editor(app) as w:
    w.add_object('Cube')
    notes = tuple(Note(float(i), 1.5, pitch, .55 + (i % 50) / 127.)
                  for i in range(700) for pitch in ((56, 59, 60, 62, 65, 68, 71) if i % 2
                                                    else (55, 57, 60, 64, 67, 69)))
    w.set_project(replace(w.project, notes=notes, chords=True, velocity=True))
    w.commit_history(force=True)
    view = w.composer_panel.timeline
    view.set_roll_option('roll_velocity_lane', True)
    view.set_roll_option('roll_velocity_collapsed', False)
    total = sum(w.vsplit.sizes())
    w.vsplit.setSizes([max(0, total - 550), 550])
    wait(30)
    assert view.velocity_lane_rect() is not None and view.dropped_voices()
    for playing in (False, True):
        view.scroll, view.scale, view.top_pitch = 0., 60., 72
        view.update()
        if playing:
            w.seek_song(0.)
            w.start_song(count_in=0)
            assert wait_until(lambda: w.audio.frames > 0, 2500)
        try:
            top = view.top_pitch
            wheel(app, view, -120, 'none')
            assert view.top_pitch < top
            same_image(view, ('pitch wheel', playing))
            wheel(app, view, -120, 'shift')
            assert view.scroll > 0.
            same_image(view, ('time wheel', playing))
            scale = view.scale
            wheel(app, view, 120, 'control')
            assert view.scale > scale
            same_image(view, ('zoom', playing))
            if playing:
                w.display_frame()
                assert w.audio.running
            previous = w.project
            visible = view.visible_notes()
            assert view.note_overlaps(visible) and view.dropped_voices()
            index, note = next((i, n) for i, n in visible
                               if view.gutter + 30 < view.note_rect(n).left() < view.width() - 160
                               and view.roll_top + 24 < view.note_rect(n).center().y() < view.note_bottom() - 20)
            view.note_selection = {i for i, n in visible if n.start == note.start}
            assert index in view.note_selection and view.selection_chord()
            view.update()
            same_image(view, ('selection chord', playing))
            rect = view.note_rect(note)
            start = QPoint(round(rect.left() + 10), round(rect.center().y()))
            drag_note(app, view, start, start + QPoint(30, -view.row))
            w.commit_history(force=True)
            assert w.project.notes != previous.notes, (playing, w.notice)
            same_image(view, ('drag', playing))
            w.undo()
            assert w.project == previous
            same_image(view, ('undo', playing))
        finally:
            if playing:
                w.stop_song()

with check('p7a-05'), editor(app) as w:
    w.add_object('Cube')
    w.apply_preferences(dict(w.preferences, trace_interpolation='Off', phosphor=PHOSPHOR_OFF))
    w.visualization_gain = 1.
    w.set_project(replace(w.project, notes=(Note(0., 1., 57), Note(2., 1., 64)), chords=False))
    expected_before = None
    for position, change in ((.1, False), (.7, False), (1.1, False), (1.1, True), (.1, False)):
        w.seek_song(position)
        if change:
            w.edit('position_x', .45)
        w.display_frame()
        scope = w.host.scope
        expected = np.clip(render(w, position, round(.04*w.audio.sample_rate)), -1., 1.)
        np.testing.assert_allclose(scope.signal, expected, rtol=0., atol=1e-6)
        if expected_before is not None:
            assert not np.array_equal(expected, expected_before)
        expected_before = expected
        for _ in range(3):
            wait(20)
            w.display_frame()
            np.testing.assert_allclose(scope.signal, expected, rtol=0., atol=1e-6)
        assert not w.audio.running and not w.composer_panel.cycle.isChecked()
finish()
