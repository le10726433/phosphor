"""Hand checks for AN2L (lane layout) with real macOS input, beyond smoke_lane_layout.

an2l-01 a CoreGraphics right-click on a transform block's name opens the menu with Collapse lane;
an2l-02 CoreGraphics Command-wheel events over an audio lane, the velocity lane and a block change only that height,
and a new window reads the saved heights back. Native Mac only (CoreGraphics input).
"""
import _path  # noqa: F401
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication

import _handcheck as h
from _handcheck import bring_to_front, check, finish, on_primary_screen, to_screen, wait, wait_until
from phosphor.editor import composer_view as cv
from phosphor.editor import qt_app as q
from phosphor.editor.lane_strip import COLLAPSED_HEIGHT
from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.composition import COMPOSER, Note
from phosphor.storage import app_files

q.configure_graphics()
app = QApplication([])


NOTCHES = {}


def command_wheel(view, point, direction, value, label):
    """CoreGraphics wheel notches (line units, as a mouse wheel sends) with Command held at a view point, until
    value() changes (at most four). Records how many notches one step took: macOS gives a mouse-wheel notch a
    pixel delta (Qt: angle 120, pixel 20, device Mouse), which the roll reads as a trackpad's half notch."""
    x, y = to_screen(view, point)
    h.mouse_move(x, y)
    before = value()
    for count in range(1, 5):
        event = h._cg().CGEventCreateScrollWheelEvent2(None, 1, 2, direction, 0, 0)
        h._post(event, 'cmd')
        wait(40)
        if value() != before:
            NOTCHES[label] = count
            return
    NOTCHES[label] = None


def right_click_menu(view, point):
    """Right-click at a view point and return the texts of the popup that opens (closing it)."""
    seen = []

    def inspect():
        menu = QApplication.activePopupWidget()
        if menu is None:
            QTimer.singleShot(50, inspect); return
        seen.extend(action.text() for action in menu.actions())
        seen.append(menu)
        collapse = next((a for a in menu.actions() if a.text() == 'Collapse lane'), None)
        menu.close()
        if collapse is not None: QTimer.singleShot(0, collapse.trigger)

    QTimer.singleShot(150, inspect)
    x, y = to_screen(view, point)
    h.mouse_move(x, y); h.mouse_down(x, y, 'right'); h.mouse_up(x, y, 'right')
    wait_until(lambda: seen, 3000); wait(120)
    return [text for text in seen if isinstance(text, str)]


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    preferences = root / 'preferences.json'
    with patch.object(q, 'write_workspace', lambda *args: None), \
            patch.object(q.Window, 'remember_file', lambda *args: None), \
            patch.object(app_files, 'PREFERENCES_PATH', preferences), patch.object(q, 'PREFERENCES_PATH', preferences):
        w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
        try:
            on_primary_screen(w)
            w.resize(1220, 840); w.show(); wait(150); w.timer.stop()
            bring_to_front(w)
            total = sum(w.vsplit.sizes()); w.vsplit.setSizes([total - 600, 600]); wait(50)
            w.add_object('Cube'); w.transform_panel.add('Rotate'); wait(30)
            w.automate(('on', 0), True); w.automate(('transform', 0, 0, 'z'), True); wait(30)
            w.set_project(replace(w.project, notes=(Note(0., 2., 60),),
                                  audio_tracks=(AudioTrack('Lead'), AudioTrack('Bass')))); w.commit_history()
            view = w.composer_panel.timeline
            view.set_roll(cv.TRANSFORM_ROLL); view.set_audio_lane('gain'); wait(60)

            with check('an2l-01'):
                blocks = list(view.lane_blocks()); assert len(blocks) >= 2, blocks
                first, second = view.block_rect(0), view.block_rect(1)
                name = QPoint(view.gutter // 2, round(first.top() + 8))  # The block's name in the gutter.
                project = w.project
                texts = right_click_menu(view, name)
                assert 'Collapse lane' in texts, texts
                wait(60)
                assert blocks[0].key in view.collapsed_blocks, view.collapsed_blocks
                assert view.block_rect(0).height() == COLLAPSED_HEIGHT
                assert view.block_rect(1).top() == first.top() + COLLAPSED_HEIGHT, (view.block_rect(1), first)
                assert w.project is project
                # A real click on the strip expands it again.
                x, y = to_screen(view, view.block_rect(0).center().toPoint())
                wait(QApplication.doubleClickInterval() + 30); h.click(x, y); wait(60)
                assert blocks[0].key not in view.collapsed_blocks and view.block_rect(1).top() == second.top()

            with check('an2l-02'):
                lane = view.audio_lane_height
                command_wheel(view, view.gain_lane_rect(1).center().toPoint(), 1, lambda: view.audio_lane_height, 'audio lane')
                assert view.audio_lane_height == lane + cv.BLOCK_STEP, (view.audio_lane_height, lane)
                block = view.block
                command_wheel(view, view.block_rect(0).center().toPoint(), -1, lambda: view.block, 'block')
                assert view.block == block - cv.BLOCK_STEP and view.audio_lane_height == lane + cv.BLOCK_STEP
                view.set_roll(cv.NOTE_ROLL); wait(60)
                velocity = view.velocity_height
                command_wheel(view, view.velocity_lane_rect().center().toPoint(), 1, lambda: view.velocity_height, 'velocity')
                assert view.velocity_height > velocity and view.block == block - cv.BLOCK_STEP, view.velocity_height
                wanted = (view.audio_lane_height, view.velocity_height, view.block)
                print(f'an2l-02 Command-wheel notches per height step: {NOTCHES}', flush=True)
                wait(500)  # The heights reach the preferences once the gesture settles.
                saved = w.preferences
                assert (saved['roll_audio_lane_height'], saved['roll_velocity_height'], saved['roll_block_height']) == wanted
                w.save_preferences()
                wait(300)
                assert preferences.exists(), 'the preferences were not written'
                stored = app_files.read_preferences(preferences)
                assert (stored['roll_audio_lane_height'], stored['roll_velocity_height'], stored['roll_block_height']) == wanted
                # Restart: a new window reads the heights back.
                # (read_preferences binds its default path at import: point it at this run's file, as the app's
                # one preferences path is at a real restart.)
                with patch.object(q, 'read_preferences', lambda: app_files.read_preferences(preferences)):
                    again = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
                try:
                    other = again.composer_panel.timeline
                    assert (other.audio_lane_height, other.velocity_height, other.block) == wanted, \
                        ((other.audio_lane_height, other.velocity_height, other.block), wanted)
                finally:
                    again.history_timer.stop(); again.timer.stop(); again.force_close = True
                    again.shutdown_audio(); again.release_views(); again.close()
        finally:
            w.history_timer.stop(); w.timer.stop(); w.force_close = True
            w.shutdown_audio(); w.release_views(); w.close(); app.processEvents()
finish()
