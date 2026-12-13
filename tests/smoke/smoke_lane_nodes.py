"""AN2: one interaction script over every node-lane family (Object, Clip gain, Pan), asserting the approved
AN1 table: a click picks a node and takes keyboard focus; Delete removes the node, never the clip or track;
Shift-drag locks to the first direction moved; Ctrl/Cmd-drag is fine (1/4 speed); arrow nudge; Select all;
Duplicate; Copy/Paste between lanes of the same value space only; one Undo step per gesture or key.
Then the step-4 interactions: cubic handles, the Velocity arrow keys and On/Off runs.

The WAV is generated in a temporary folder. Native or --headless.
"""
import _path  # noqa: F401
import os
import sys
if '--headless' in sys.argv: os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile
from PySide6.QtCore import Qt, QPoint, QPointF, QEvent
from PySide6.QtGui import QKeySequence, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.editor import composer_view as cv
from phosphor.engine import audio_clips
from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.composition import COMPOSER, Note
from phosphor.engine.lane_access import get_points, set_points, block_of

q.configure_graphics()
app = QApplication([])
RATE = 48000
NONE, SHIFT = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier
FINE = Qt.KeyboardModifier.ControlModifier  # Command on macOS (Qt maps it to Control).


def move(view, target, modifiers):
    app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(target), QPointF(view.mapToGlobal(target)),
                                    Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, modifiers))


def click(view, point, modifiers=Qt.KeyboardModifier.NoModifier):
    """A single click: wait out the double-click interval first, so two clicks never make a double-click."""
    QTest.qWait(QApplication.doubleClickInterval() + 30)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, modifiers, point); QTest.qWait(20)


def keys(view, standard):
    sequence = QKeySequence(standard)[0]
    QTest.keyClick(view, sequence.key(), sequence.keyboardModifiers()); QTest.qWait(20)


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    path = root / 'tone.wav'
    mono = .3 * np.sin(2 * np.pi * 220 * np.arange(4 * RATE) / RATE)
    soundfile.write(path, np.column_stack((mono, mono)), RATE, subtype='FLOAT')
    with patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None):
        w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
        try:
            w.resize(1220, 840); w.show(); w.activateWindow(); app.processEvents(); w.timer.stop()
            total = sum(w.vsplit.sizes()); w.vsplit.setSizes([total - 600, 600]); app.processEvents()
            w.add_object('Cube'); w.transform_panel.add('Rotate'); QTest.qWait(30)
            key = ('transform', 0, 0, 'z'); w.automate(key, True); QTest.qWait(30)
            gain_lane = ((0., 1., 'linear'), (2., .5, 'linear'), (4., 1., 'linear'))
            pan_lane = ((0., .5, 'linear'), (2., .25, 'linear'), (4., .5, 'linear'))
            clip = replace(audio_clips.audio_clip_from_file(path, 0.), gain_points=gain_lane)
            scene = set_points(w.project.clips[0], key, ((0., .5, 'linear'), (4., 0., 'linear'), (8., .5, 'linear')))
            w.set_project(replace(w.project, bpm=120., clips=(scene,), audio_tracks=(AudioTrack('Lead', pan_points=pan_lane),),
                                  audio_clips=(clip,)))
            w.commit_history()
            view = w.composer_panel.timeline
            view.roll_hear_notes = False; view.snap = cv.SNAPS['1/16']
            view.scale, view.scroll, view.lane_scroll = 40., 0., 0
            view.set_roll(cv.TRANSFORM_ROLL)
            view.set_audio_lane('gain'); app.processEvents()

            def steps(action, count=1):
                view.setFocus(); w.commit_history(); size = w.history._index
                action(); w.commit_history(); app.processEvents()
                assert w.history._index == size + count, ('Undo steps', w.history.undo_label, w.history._index - size)

            # One family = how to find its points and where a node is on screen.
            def object_rect():  # The block may move when another (the On/Off lane) is added above it.
                return view.block_rect(next(i for i, b in enumerate(view.lane_blocks()) if b.key == block_of(key)))

            def object_family():
                rect = object_rect()
                return dict(name='Object', points=lambda: get_points(w.project.clips[0], key),
                            at=lambda b, v: QPoint(round(view.x_of(b)), round(view.gain_y(object_rect(), v))),
                            value_at=lambda y: view.gain_at_y(object_rect(), y), value_step=.02, beat=lambda t: t)

            def audio_family(name, points, t=0, start=0.):
                def at(seconds, value):
                    view.gain_strip.set_rect(view.gain_lane_rect(t))
                    return QPoint(round(view.x_of(float(w.project.beats(start + seconds)))), round(view.gain_strip.y_of(value)))
                def value_at(y):
                    view.gain_strip.set_rect(view.gain_lane_rect(t)); return view.gain_strip.value_at(y)
                return dict(name=name, points=points, at=at, value_at=value_at, value_step=.01, beat=lambda s: float(w.project.beats(start + s)))

            def run(family, others_refuse):
                points, at = family['points'], family['at']
                original = points(); clips, tracks = len(w.project.audio_clips), len(w.project.audio_tracks)
                node = lambda i: at(*points()[i][:2])
                # A click picks the node and takes the keyboard focus.
                click(view, node(1)); QTest.qWait(20)
                assert view.focus_kind == 'nodes' and view.node_selection[1] == {1}, (family['name'], view.focus_kind, view.node_selection)
                assert points() == original, (family['name'], 'a click moves nothing', points())
                # Delete removes the node, never the clip or the track (the AN1 hazard).
                steps(lambda: QTest.keyClick(view, Qt.Key.Key_Delete))
                assert len(points()) == 2 and len(w.project.audio_clips) == clips and len(w.project.audio_tracks) == tracks, family['name']
                w.undo(); app.processEvents(); assert points() == original, family['name']
                # Shift-drag mostly downwards: only the value changes (the first direction moved).
                click(view, node(1)); QTest.qWait(20)
                start = node(1); end = QPoint(start.x() + 6, start.y() - 30)
                def shift_drag():
                    QTest.qWait(QApplication.doubleClickInterval() + 30); QTest.mousePress(view, Qt.MouseButton.LeftButton, SHIFT, start)
                    move(view, QPoint(start.x() + 2, start.y() - 15), SHIFT); move(view, end, SHIFT)
                    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, SHIFT, end); QTest.qWait(20)
                steps(shift_drag)
                assert points()[1][0] == original[1][0] and points()[1][1] > original[1][1], (family['name'], points()[1], original[1])
                w.undo(); app.processEvents()
                # Ctrl/Cmd-drag is fine: 40 px up moves the value like 10 px would.
                plain = QPoint(start.x(), start.y() - 10)
                expected = points()[1][1]
                def fine_drag():
                    QTest.qWait(QApplication.doubleClickInterval() + 30); QTest.mousePress(view, Qt.MouseButton.LeftButton, NONE, start)
                    move(view, QPoint(start.x(), start.y() - 20), FINE); move(view, QPoint(start.x(), start.y() - 40), FINE)
                    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, FINE, QPoint(start.x(), start.y() - 40)); QTest.qWait(20)
                steps(fine_drag)
                fine = points()[1]; w.undo(); app.processEvents(); assert points() == original
                wanted = family['value_at'](plain.y())  # Where 10 px would put it.
                assert abs(fine[1] - wanted) < .03 and fine[0] == original[1][0] and fine[1] > expected, (family['name'], fine, wanted)
                # Arrow nudge: → one Snap step (a quarter beat), ↑ 1 % of the range; one Undo step each.
                click(view, node(1)); QTest.qWait(20)
                steps(lambda: QTest.keyClick(view, Qt.Key.Key_Right))
                assert abs(family['beat'](points()[1][0]) - family['beat'](original[1][0]) - view.snap_step(family['beat'](original[1][0]))) < 1e-6, (family['name'], points()[1])
                steps(lambda: QTest.keyClick(view, Qt.Key.Key_Up))
                assert abs(points()[1][1] - original[1][1] - family['value_step']) < 1e-6, (family['name'], points()[1])
                w.undo(); w.undo(); app.processEvents(); assert points() == original
                # Select all, Duplicate (copies right after the selection), Copy and Paste.
                click(view, node(0)); QTest.qWait(20)
                keys(view, QKeySequence.StandardKey.SelectAll)
                assert view.node_selection[1] == {0, 1, 2}, (family['name'], view.node_selection)
                view.node_selection = (view.node_selection[0], {1})  # A click on a picked node keeps the group (for dragging).
                steps(lambda: QTest.keyClick(view, Qt.Key.Key_D, FINE))
                assert len(points()) == 4 and len(view.node_selection[1]) == 1, (family['name'], points())
                w.undo(); app.processEvents(); assert points() == original
                click(view, node(1)); QTest.qWait(20)
                keys(view, QKeySequence.StandardKey.Copy)
                for refuse in others_refuse:  # Another value space refuses the paste and changes nothing.
                    refuse(); w.commit_history(); before = w.project; keys(view, QKeySequence.StandardKey.Paste)
                    assert w.project == before and 'Paste failed' in w.notice[0], (family['name'], w.notice)
                click(view, node(0)); QTest.qWait(20)
                view.set_playhead(family['beat'](original[2][0]) - .5)
                steps(lambda: keys(view, QKeySequence.StandardKey.Paste))
                assert len(points()) == 4, (family['name'], points())
                w.undo(); app.processEvents(); assert points() == original
                print(f'{family["name"]}: ok', flush=True)

            obj = object_family()
            gain = audio_family('Clip gain', lambda: w.project.audio_clips[0].gain_points)
            # Object first: its copy must not paste into the Clip gain lane.
            run(obj, [lambda: click(view, gain['at'](1., .9))])
            w.undo(); app.processEvents()  # That click added a gain node.
            run(gain, [lambda: click(view, obj['at'](2., .5))])
            w.undo(); app.processEvents()
            view.set_audio_lane('pan'); app.processEvents()
            pan = audio_family('Pan', lambda: w.project.audio_tracks[0].pan_points)
            run(pan, [lambda: click(view, obj['at'](2., .5))])
            w.undo(); app.processEvents()

            # The hazard once more, through the node menu: Delete node keeps the audio clip.
            view.set_audio_lane('gain'); app.processEvents()
            click(view, gain['at'](*gain_lane[1][:2])); QTest.qWait(20)
            steps(lambda: next(a for a in view.build_gain_menu(0, 1).actions() if a.text() == 'Delete node').trigger())
            assert len(w.project.audio_clips) == 1 and len(w.project.audio_clips[0].gain_points) == 2
            # Clip gain keeps its last node.
            view.node_selection = (('audio-gain', 0), {0}); view.focus_kind = 'nodes'
            steps(lambda: QTest.keyClick(view, Qt.Key.Key_Delete))
            assert len(w.project.audio_clips[0].gain_points) == 1, w.project.audio_clips[0].gain_points

            # Review fix: a reorder of the audio clips (here an outside edit) drops refs that now name another clip.
            click(view, gain['at'](*w.project.audio_clips[0].gain_points[0][:2]))
            assert view.audio_lane_target == ('audio-gain', 0)
            second = replace(w.project.audio_clips[0], start=0., gain_points=())
            moved = replace(w.project.audio_clips[0], start=8.)
            w.set_project(replace(w.project, audio_clips=(second, moved))); w.commit_history(); app.processEvents()
            assert view.audio_lane_target is None and view.node_selection == (None, set()), (view.audio_lane_target, view.node_selection)
            before = w.project; keys(view, QKeySequence.StandardKey.Paste)
            assert w.project == before, 'a stale lane target must not receive a paste'
            w.undo(); app.processEvents()

            # On/Off: a press takes the focus, so Delete no longer acts on the earlier selection.
            click(view, obj['at'](*get_points(w.project.clips[0], key)[1][:2])); QTest.qWait(20)
            assert view.focus_kind == 'nodes'
            on_key = ('on', 0)
            view.set_lane(on_key, ((0., 1., 'hold'), (4., 0., 'hold'), (8., 1., 'hold'))); w.commit_history(); QTest.qWait(30)
            blocks = [b.key for b in view.lane_blocks()]
            index = blocks.index(on_key); area = view.switch_rect(view.block_rect(index))
            run_at = QPoint(round(view.x_of(5.)), round(area.center().y()))
            before = w.project
            steps(lambda: click(view, run_at))  # Flips the 4–8 run on, picks it.
            assert view.focus_kind == 'switch' and view.switch_pick == (on_key, 4., 8.), (view.focus_kind, view.switch_pick)
            QTest.keyClick(view, Qt.Key.Key_Delete); QTest.qWait(20)
            assert get_points(w.project.clips[0], key) == get_points(before.clips[0], key) and 'On/Off' in w.notice[0], w.notice
            w.undo(); app.processEvents()
            steps(lambda: click(view, run_at))
            w.undo(); app.processEvents()  # Back to off from 4 to 8, the run still picked.
            assert view.switch_pick == (on_key, 4., 8.)
            steps(lambda: QTest.keyClick(view, Qt.Key.Key_Right))  # The off run moves one Snap step later.
            assert get_points(w.project.clips[0], on_key) == ((0., 1., 'hold'), (4.25, 0., 'hold'), (8.25, 1., 'hold')), get_points(w.project.clips[0], on_key)
            w.undo(); app.processEvents()
            # On/Off nodes copy only into On/Off lanes.
            keys(view, QKeySequence.StandardKey.Copy)
            assert w.notice[0].startswith('Copied'), (w.notice, view.focus_kind)
            click(view, obj['at'](*get_points(w.project.clips[0], key)[1][:2])); QTest.qWait(20)
            before = w.project; keys(view, QKeySequence.StandardKey.Paste)
            assert w.project == before and 'Paste failed' in w.notice[0], w.notice

            # Cubic handles: a picked Curve segment shows two handles that move independently.
            curved = ((0., .5, 'curve', .8, .2), (4., 0., 'linear'), (8., .5, 'linear'))
            view.set_lane(key, curved); w.commit_history(); QTest.qWait(30)
            click(view, obj['at'](0., .5)); QTest.qWait(20)
            rect = object_rect()
            handles = list(view.curve_handles(key, rect, get_points(w.project.clips[0], key)))
            assert [(i, which) for i, which, _ in handles] == [(0, 1), (0, 2)], handles
            first = handles[0][2].toPoint(); target = QPoint(first.x(), round(view.gain_y(rect, .6)))
            def handle_drag():
                QTest.qWait(QApplication.doubleClickInterval() + 30); QTest.mousePress(view, Qt.MouseButton.LeftButton, NONE, first)
                move(view, QPoint(first.x(), (first.y() + target.y()) // 2), NONE); move(view, target, NONE)
                QTest.mouseRelease(view, Qt.MouseButton.LeftButton, NONE, target); QTest.qWait(20)
            steps(handle_drag)
            node = get_points(w.project.clips[0], key)[0]
            assert node[:3] == (0., .5, 'curve') and abs(node[3] - .6) < .05 and node[4] == .2, node

            # Velocity: ↑↓ in the velocity lane change velocity by one MIDI step (Shift: 10); in the roll they transpose.
            w.set_project(replace(w.project, notes=(Note(0., 1., 60, 100 / 127),))); w.commit_history()
            view.set_roll(cv.NOTE_ROLL); app.processEvents()
            lane = view.velocity_lane_rect(); view.velocity_strip.set_rect(lane)
            bar = QPoint(round(view.x_of(0.)), round(view.velocity_strip.y_of(100 / 127)))
            click(view, bar)
            assert view.velocity_focus and view.note_selection == {0}
            steps(lambda: QTest.keyClick(view, Qt.Key.Key_Up))
            assert round(w.project.notes[0].velocity * 127) == 101 and w.project.notes[0].pitch == 60, w.project.notes
            steps(lambda: QTest.keyClick(view, Qt.Key.Key_Down, SHIFT))
            assert round(w.project.notes[0].velocity * 127) == 91, w.project.notes
            print('smoke_lane_nodes: ok', flush=True)
        finally:
            w.history_timer.stop(); w.timer.stop(); w.force_close = True
            w.shutdown_audio(); w.release_views(); w.close()
