"""Hand checks for AN2 (one node controller) with real macOS input, beyond smoke_lane_nodes.

an2-02 CoreGraphics Shift- and Command-drags: only the value moves, Command moves a quarter as far and never snaps,
the tooltip follows; an2-03 an Option-drag bends a line, a click shows two hollow handles that drag on their own;
an2-04 ⌘A and ⌘D as key events; an2-05 arrow keys on an On/Off run and a velocity bar. Native Mac only.
"""
import _path  # noqa: F401
import os
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QToolTip

import _handcheck as h
from _handcheck import bring_to_front, check, finish, on_primary_screen, to_screen, wait
from phosphor.editor import composer_view as cv
from phosphor.editor import qt_app as q
from phosphor.engine.composition import COMPOSER, Note
from phosphor.engine.lane_access import block_of, get_points, set_points

q.configure_graphics()
app = QApplication([])
KEY = ('transform', 0, 0, 'z')


def at_global(view, point):
    return to_screen(view, point)


def native_drag(view, points, modifiers=(), hold=None):
    """A CoreGraphics drag through view points; hold(view) runs with the button still down."""
    path = [at_global(view, p) for p in points]
    wait(QApplication.doubleClickInterval() + 40)
    x, y = path[0]
    h.mouse_move(x, y); h.mouse_down(x, y, modifiers=modifiers)
    try:
        for start, end in zip(path, path[1:]):
            for step in range(1, 9):
                f = step / 8
                x, y = start[0] + (end[0]-start[0])*f, start[1] + (end[1]-start[1])*f
                h._mouse(6, x, y, modifiers=modifiers)
        if hold is not None: hold()
    finally:
        h.mouse_up(x, y, modifiers=modifiers)
    wait(60)


def native_click(view, point, modifiers=()):
    wait(QApplication.doubleClickInterval() + 40)
    x, y = at_global(view, point); h.click(x, y, modifiers); wait(40)


with patch.object(q, 'read_preferences', lambda: dict(q.DEFAULT_PREFERENCES)), \
        patch.object(q, 'read_signal_preferences', lambda: dict(q.DEFAULT_SIGNAL_PREFERENCES)), \
        patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
    try:
        on_primary_screen(w)
        w.resize(1220, 840); w.show(); wait(150); w.timer.stop()
        bring_to_front(w)
        total = sum(w.vsplit.sizes()); w.vsplit.setSizes([total - 600, 600]); wait(50)
        w.add_object('Cube'); w.transform_panel.add('Rotate'); wait(30)
        w.automate(KEY, True); wait(30)
        lane = ((0., .5, 'linear'), (4., .3, 'linear'), (8., .5, 'linear'))
        w.set_project(replace(w.project, bpm=120., clips=(set_points(w.project.clips[0], KEY, lane),)))
        w.commit_history()
        view = w.composer_panel.timeline
        view.roll_hear_notes = False; view.snap = cv.SNAPS['1/16']
        view.scale, view.scroll, view.lane_scroll = 40., 0., 0
        view.set_roll(cv.TRANSFORM_ROLL); wait(60)

        def rect():
            return view.block_rect(next(i for i, b in enumerate(view.lane_blocks()) if b.key == block_of(KEY)))

        def node(i, points=None):
            beat, value = (points or get_points(w.project.clips[0], KEY))[i][:2]
            return QPoint(round(view.x_of(beat)), round(view.gain_y(rect(), value)))

        def points():
            return get_points(w.project.clips[0], KEY)

        def reset(nodes=lane):
            wait(450)  # A separate Undo step from the last edit.
            w.set_project(replace(w.project, clips=(set_points(w.project.clips[0], KEY, nodes),))); w.commit_history()
            view.node_selection = (None, set()); wait(40)

        with check('an2-02'):
            reset()
            original = points()
            start = node(1)
            # Shift: mostly up first, then far sideways: only the value moves.
            native_drag(view, [start, start + QPoint(3, -18), start + QPoint(90, -26)], 'shift')
            moved = points()[1]
            assert moved[0] == original[1][0] and moved[1] > original[1][1], (moved, original[1])
            w.undo(); wait(30); assert points() == original
            # Command (Qt's Control on a Mac): a quarter as far as a plain drag, no snap.
            plain = view.gain_at_y(rect(), start.y() - 10) - original[1][1]
            native_drag(view, [start, start + QPoint(0, -20), start + QPoint(0, -40)], 'cmd')
            fine = points()[1]
            assert fine[0] == original[1][0] and abs((fine[1] - original[1][1]) - plain) < .02, (fine, plain)
            w.undo(); wait(30); assert points() == original
            # No snap: the reference line is the first node's gain (.5). Drag up through it one pixel at a time and read
            # the value after each move: a plain drag sits exactly on .5 near the line, a Command drag passes it.
            reset(((0., .5, 'linear'), (4., .3, 'linear'), (8., .3, 'linear')))
            near = node(1)
            pixels = view.gain_y(rect(), .3) - view.gain_y(rect(), .5)

            def sweep(modifiers, reach):
                values = []
                wait(QApplication.doubleClickInterval() + 40)
                x, y = at_global(view, near)
                h.mouse_move(x, y); h.mouse_down(x, y, modifiers=modifiers)
                try:
                    for step in range(1, reach + 1):
                        x, y = at_global(view, near - QPoint(0, step))
                        h._mouse(6, x, y, modifiers=modifiers); values.append(points()[1][1])
                finally:
                    h.mouse_up(x, y, modifiers=modifiers)
                wait(60); w.undo(); wait(30)
                return values

            plain = sweep((), round(pixels) + 8)
            fine = sweep('cmd', round(4 * pixels) + 24)
            # Snapping holds the value on the line over several pixels (SNAP_PIXELS); values are stored to four
            # decimals, so a free drag may land on .5 once in passing, never for consecutive pixels.
            assert plain.count(.5) >= 3, ('a plain drag snaps to the reference', plain)
            moving = fine[fine.index(next(v for v in fine if v != fine[0])):]
            assert min(fine) < .49 and max(fine) > .51 and fine.count(.5) <= 1, ('Command must not snap', fine)
            assert all(b > a for a, b in zip(moving, moving[1:])), ('Command drag must move every pixel', fine)
            w.undo(); wait(30)
            reset()
            # The tooltip follows the value while dragging.
            seen = []
            near = node(1)
            native_drag(view, [near, near - QPoint(0, 12), near - QPoint(0, 24)],
                        hold=lambda: seen.append((QToolTip.isVisible(), QToolTip.text(), points()[1][1])))
            visible, text, value = seen[0]
            assert visible and text, seen
            assert f'{value:.2f}'.rstrip('0').rstrip('.') in text or f'{value:.3g}' in text or f'{value:.4g}' in text, seen
            w.undo(); wait(30)

        with check('an2-03'):
            reset()
            original = points()
            a, b = node(0), node(1)
            middle = QPoint((a.x() + b.x()) // 2, (a.y() + b.y()) // 2)
            native_drag(view, [middle, middle + QPoint(0, -12), middle + QPoint(0, -24)], 'option')
            bent = points()
            assert bent[0][2] == 'curve' and len(bent[0]) == 5, bent
            native_click(view, node(0))
            assert view.node_selection[1] == {0}, view.node_selection
            handles = [(i, which, spot) for i, which, spot in view.curve_handles(KEY, rect(), bent) if i == 0]
            assert [which for _, which, _ in handles] == [1, 2], handles
            # Hollow: a 4 px ring with no fill. Its line runs from the node to the centre, so look inside the ring
            # on the far side and across: one of those points shows the dark background, the ring itself is bright.
            image = view.grab().toImage(); ratio = image.devicePixelRatio()
            for index, which, spot in handles:
                anchor = node(index if which == 1 else index + 1, bent)
                dx, dy = spot.x() - anchor.x(), spot.y() - anchor.y(); length = max(1e-9, (dx*dx + dy*dy) ** .5)
                ux, uy = dx / length, dy / length
                pixel = lambda x, y: image.pixelColor(round(x*ratio), round(y*ratio))
                inside = [pixel(spot.x() + ux*2, spot.y() + uy*2), pixel(spot.x() - uy*2, spot.y() + ux*2),
                          pixel(spot.x() + uy*2, spot.y() - ux*2)]
                ring = max((pixel(spot.x() + ex*4, spot.y() + ey*4) for ex, ey in ((ux, uy), (-uy, ux), (uy, -ux))),
                           key=lambda c: c.lightness())
                assert min(c.lightness() for c in inside) < ring.lightness() - 40, \
                    ([c.name() for c in inside], ring.name())
            # Each handle drags on its own.
            first = handles[0][2].toPoint()
            native_drag(view, [first, first + QPoint(0, 10), first + QPoint(0, 20)])
            one = points()[0]
            assert one[3] != bent[0][3] and one[4] == bent[0][4], (one, bent[0])
            second = [s for i, which, s in view.curve_handles(KEY, rect(), points()) if i == 0 and which == 2][0].toPoint()
            native_drag(view, [second, second + QPoint(0, -10), second + QPoint(0, -20)])
            two = points()[0]
            assert two[4] != one[4] and two[3] == one[3], (two, one)
            for _ in range(3): w.undo()
            wait(30); assert points() == original, points()

        with check('an2-04'):
            reset()
            original = points()
            native_click(view, node(0))
            h.key('a', 'cmd'); wait(40)
            assert view.node_selection[1] == {0, 1, 2}, view.node_selection
            view.node_selection = (view.node_selection[0], {1})  # A click on a picked node keeps the group.
            wait(450); w.commit_history(); size = w.history._index
            h.key('d', 'cmd'); wait(60); w.commit_history()
            assert len(points()) == 4 and w.history._index == size + 1, (points(), w.history._index - size)
            w.undo(); wait(30); assert points() == original

        with check('an2-05'):
            on_key = ('on', 0)
            view.set_lane(on_key, ((0., 1., 'hold'), (4., 0., 'hold'), (8., 1., 'hold'))); w.commit_history(); wait(40)
            index = [b.key for b in view.lane_blocks()].index(on_key)
            area = view.switch_rect(view.block_rect(index))
            run = QPoint(round(view.x_of(5.)), round(area.center().y()))
            native_click(view, run)  # Flips the 4–8 run on and picks it.
            w.undo(); wait(30)  # Off again, still picked.
            assert view.switch_pick == (on_key, 4., 8.), view.switch_pick
            h.key('right'); wait(40)
            assert get_points(w.project.clips[0], on_key) == ((0., 1., 'hold'), (4.25, 0., 'hold'), (8.25, 1., 'hold')), \
                get_points(w.project.clips[0], on_key)
            h.key('left'); wait(40)
            assert get_points(w.project.clips[0], on_key) == ((0., 1., 'hold'), (4., 0., 'hold'), (8., 1., 'hold'))
            # Velocity: ↑ and ↓ on a picked bar change velocity, not pitch.
            w.set_project(replace(w.project, notes=(Note(0., 1., 60, 100 / 127),))); w.commit_history()
            view.set_roll(cv.NOTE_ROLL); wait(60)
            strip = view.velocity_lane_rect(); view.velocity_strip.set_rect(strip)
            native_click(view, QPoint(round(view.x_of(0.)) + 1, round(view.velocity_strip.y_of(100 / 127)) + 2))
            assert view.velocity_focus and view.note_selection == {0}, (view.velocity_focus, view.note_selection)
            h.key('up'); wait(40)
            assert round(w.project.notes[0].velocity * 127) == 101 and w.project.notes[0].pitch == 60, w.project.notes
            h.key('down'); h.key('down'); wait(40)
            assert round(w.project.notes[0].velocity * 127) == 99 and w.project.notes[0].pitch == 60, w.project.notes
    finally:
        w.history_timer.stop(); w.timer.stop(); w.force_close = True
        w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
