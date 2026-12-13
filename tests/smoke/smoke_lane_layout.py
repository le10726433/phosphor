"""AN2L: per-lane collapse and the height gesture in every Composer lane area. Transform blocks and audio lane
slots collapse one by one to a 16 px strip (menu or click to expand), the height gesture sets the audio lane,
velocity lane and block heights, the heights are saved as preferences, and no layout change edits the project.

Native or --headless.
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

from PySide6.QtCore import Qt, QPoint, QPointF
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from phosphor.editor import qt_app as q
from phosphor.editor import composer_view as cv
from phosphor.engine.lane_access import block_of
from phosphor.editor.lane_strip import COLLAPSED_HEIGHT
from phosphor.engine.audio_clips import AudioTrack
from phosphor.engine.composition import COMPOSER, add_clip
from phosphor.storage import app_files

q.configure_graphics()
app = QApplication([])
HEIGHT_MODIFIER = Qt.KeyboardModifier.ControlModifier if sys.platform == 'darwin' else Qt.KeyboardModifier.AltModifier


def wheel(view, y, up=True, x=None):
    """One wheel notch with the Row/block height modifier (Command on macOS reads as Control in Qt)."""
    point = QPointF(x if x is not None else view.gutter + 200, y)
    event = QWheelEvent(point, QPointF(view.mapToGlobal(point.toPoint())), QPoint(0, 0), QPoint(0, 120 if up else -120),
                        Qt.MouseButton.NoButton, HEIGHT_MODIFIER, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(view, event); QTest.qWait(20)


with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    with patch.object(q, 'write_workspace', lambda *args: None), patch.object(q.Window, 'remember_file', lambda *args: None), \
            patch.object(app_files, 'PREFERENCES_PATH', root / 'preferences.json'), \
            patch.object(q, 'PREFERENCES_PATH', root / 'preferences.json'):
        w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=COMPOSER))
        try:
            w.resize(1220, 840); w.show(); w.activateWindow(); app.processEvents(); w.timer.stop()
            total = sum(w.vsplit.sizes()); w.vsplit.setSizes([total - 600, 600]); app.processEvents()
            w.add_object('Cube'); w.add_object('Cube'); QTest.qWait(30)
            for key in (('transform', 0, 0, 'z'), ):
                w.transform_panel.add('Rotate'); QTest.qWait(20)
            w.automate(('on', 0), True); w.automate(('on', 1), True); QTest.qWait(30)
            w.set_project(replace(w.project, audio_tracks=(AudioTrack('Lead'), AudioTrack('Bass')))); w.commit_history()
            view = w.composer_panel.timeline
            view.set_roll(cv.TRANSFORM_ROLL); view.set_audio_lane('gain'); app.processEvents()
            project = w.project
            blocks = list(view.lane_blocks()); assert len(blocks) >= 2, blocks
            first, second = view.block_rect(0), view.block_rect(1)
            assert first.height() == view.block - 6 and second.top() - first.top() == view.block

            # A block collapses to a strip from its menu; the next block moves up; nothing in the project changes.
            menu = view.build_lane_layout_menu('block', blocks[0].key)
            assert [a.objectName() for a in menu.actions()] == ['collapse_lane']
            menu.actions()[0].trigger(); app.processEvents()
            assert view.block_rect(0).height() == COLLAPSED_HEIGHT and view.block_rect(1).top() == first.top() + COLLAPSED_HEIGHT
            assert view.block_at(view.block_rect(0).center().y())[0] is None  # No node editing in a strip.
            assert w.project is project and not view.grab().isNull()
            # A click on the strip expands it.
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, view.block_rect(0).center().toPoint())
            app.processEvents(); assert blocks[0].key not in view.collapsed_blocks and view.block_rect(1).top() == second.top()

            # An audio lane slot collapses per track; the other track keeps its lane.
            lane0, lane1 = view.gain_lane_rect(0), view.gain_lane_rect(1)
            assert lane0.height() == cv.GAIN_LANE == lane1.height()
            view.build_lane_layout_menu('audio', 0).actions()[0].trigger(); app.processEvents()
            assert view.gain_lane_rect(0).height() == COLLAPSED_HEIGHT and view.gain_lane_rect(1).height() == cv.GAIN_LANE
            assert view.gain_lane_rect(1).top() == lane1.top() - (cv.GAIN_LANE - COLLAPSED_HEIGHT)
            assert view.track_at(view.gain_lane_rect(0).center().y())[1] == 'lane' and w.project is project
            assert not view.grab().isNull()
            view.set_audio_lane_collapsed(0, False); app.processEvents()

            # The height gesture over an audio lane sets every lane's height (and is saved).
            wheel(view, view.gain_lane_rect(1).center().y())
            assert view.audio_lane_height == cv.GAIN_LANE + cv.BLOCK_STEP and view.gain_lane_rect(0).height() == view.audio_lane_height
            # Over the transform roll it sets the block height, as before.
            block = view.block
            wheel(view, view.block_rect(0).center().y(), up=False)
            assert view.block == block - cv.BLOCK_STEP
            # Over the velocity lane, its height.
            view.set_roll(cv.NOTE_ROLL); app.processEvents()
            velocity = view.velocity_lane_rect(); assert velocity.height() == view.velocity_height == 60
            wheel(view, velocity.center().y())
            assert view.velocity_height == 70 and view.velocity_lane_rect().height() == 70
            assert w.project is project
            QTest.qWait(400); app.processEvents()  # The heights reach the preferences once the gesture settles.
            saved = w.preferences  # What the window saves (to disk when it remembers recent files).
            assert (saved['roll_audio_lane_height'], saved['roll_velocity_height'], saved['roll_block_height']) == \
                (cv.GAIN_LANE + cv.BLOCK_STEP, 70, block - cv.BLOCK_STEP), saved
            # A track layout change resets the per-session audio lane collapse, also from the timeline's own edits.
            view.set_roll(cv.TRANSFORM_ROLL); view.set_audio_lane_collapsed(1, True)
            view.delete_tracks({0}); w.commit_history(); app.processEvents()
            assert not view.collapsed_audio_lanes, view.collapsed_audio_lanes
            # Collapsing a lane drops a node selection inside it, so keys never edit a hidden lane.
            view.node_selection = (('on', 0), {0}); view.lane_target = ('on', 0); view.focus_kind = 'nodes'
            view.set_block_collapsed(block_of(('on', 0)), True)
            assert view.node_selection == (None, set()) and view.lane_target is None
            # Another clip: its blocks open expanded (block keys name objects by position).
            project, index = add_clip(w.project, w.project.clips[-1].end); w.set_project(project); w.commit_history()
            view.set_block_collapsed(block_of(('on', 0)), True); assert view.collapsed_blocks
            w.select_clip(index); app.processEvents(); assert not view.collapsed_blocks, view.collapsed_blocks
            print('smoke_lane_layout: ok', flush=True)
        finally:
            w.history_timer.stop(); w.timer.stop(); w.force_close = True
            w.shutdown_audio(); w.release_views(); w.close()
