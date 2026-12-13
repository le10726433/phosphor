import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait
from dataclasses import replace

import numpy as np
import soundfile
from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from _handcheck import bring_to_front, native_drag, to_screen, wait_until

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    os.environ['PHOSPHOR_USER_DIR'] = folder
    from phosphor.editor import qt_app as q

    q.configure_graphics()
    app = QApplication([])

    def open_window(workspace='Composer'):
        window = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
        window.resize(1100, 760)
        window.show()
        wait(70)
        return window

    def close_window(window):
        window.history_timer.stop()
        window.timer.stop()
        window.shutdown_audio()
        window.force_close = True
        window.close()
        wait(30)

    w = open_window()
    try:
        from phosphor.audio.simulated_output import SimulatedDevice
        from phosphor.engine.composition import AudioTrack
        from phosphor.engine.track_effects import effect_value, new_effect

        delay = new_effect('delay')
        lead, bass = (AudioTrack(name, effects=(delay,)) for name in ('Lead', 'Bass'))

        def load(tracks):
            w.load_project(replace(w.project, audio_tracks=tracks), None)
            total = sum(w.vsplit.sizes())
            w.vsplit.setSizes([total - 530, 530])
            wait(40)
            return w.composer_panel.timeline, w.effects_panel

        with check('aw6-01'):
            path = root / 'preview.wav'
            soundfile.write(path, np.tile([.1, -.1], (48000 * 3, 1)), 48000)
            w.audio.device = SimulatedDevice(48000)
            w.bar_buttons[q.BROWSER].click()
            w.browser.start_preview(path)
            assert wait_until(lambda: w.audio.preview_running, 2000)
            w.bar_buttons[q.EFFECTS].click()
            assert w.effects_panel.isVisible() and w.audio.preview_running
            w.bar_buttons[q.EFFECTS].click()
            assert not w.left_panel.isVisible() and not w.audio.preview_running
            w.bar_buttons[q.EFFECTS].click()
            w.save_preferences()
            close_window(w)
            w = open_window()
            assert w.left_panel.isVisible() and w.left_panel.stack.currentWidget() is w.effects_panel

        with check('aw6-02'):
            view, fx = load((lead, bass))
            menu = view.build_track_menu(1)
            menu.effects.trigger()
            assert fx.isVisible() and fx.track == 1
            fx.track_box.setCurrentIndex(0)
            assert fx.track == 0
            view.scroll_tracks(40)
            row = view.track_row(1)
            position = view.name_rect(row).center().toPoint()
            assert view.rect().contains(position) and view.audio_top <= position.y() < view.audio_end, (
                position, view.audio_top, view.audio_end)
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=position)
            wait(50)
            assert fx.track == 1 and fx.track_box.currentIndex() == 1, (view.track_picks, fx.track)

        with check('aw6-03'):
            view, fx = load((lead, bass))
            fx.set_track(0)
            slider = fx.rows['time'].slider
            slider.setSliderDown(True)
            slider.setValue(300)
            first = effect_value(w.project.audio_tracks[0].effects[0], 'time')
            assert first != effect_value(delay, 'time')
            fx.track_box.setCurrentIndex(1)
            slider.setValue(800)
            slider.setSliderDown(False)
            assert w.project.audio_tracks[1] == bass
            assert effect_value(w.project.audio_tracks[0].effects[0], 'time') == first
            assert w.history._index == 1
            w.undo()
            assert w.project.audio_tracks == (lead, bass)
            chained = replace(lead, effects=(delay, new_effect('filter')))
            view, fx = load((chained, bass))
            fx.set_track(0)
            cocoa = QGuiApplication.platformName() == 'cocoa'
            if cocoa:
                bring_to_front(w)
                chain = fx.chain
                viewport = chain.viewport()
                first, last = (chain.visualItemRect(chain.item(i)) for i in (0, 1))
                start = first.center()
                end = QPoint(start.x(), min(last.bottom() + 5, viewport.height() - 2))
                assert end.y() > last.bottom() and viewport.rect().contains(start)
                native_drag((to_screen(viewport, start), to_screen(viewport, end)))
            else:
                assert fx.chain.model().moveRow(QModelIndex(), 0, QModelIndex(), 2)
            wait(50)
            assert w.project.audio_tracks[0].effects == chained.effects[::-1]
            assert w.history._index == 1
            w.undo()
            assert w.project.audio_tracks == (chained, bass)
            assert cocoa, 'needs native: effect-list pointer drag'

        with check('aw6-04'):
            tracks = tuple(replace(lead, name=f'Track {i}', collapsed=True) for i in range(32))
            view, fx = load(tracks)
            last = len(tracks) - 1
            fx.set_track(last)
            view.scroll_tracks(-view.track_scroll)
            assert view.track_row(last).top >= view.audio_end
            fx.rows['time'].lane.click()
            lane = view.gain_lane_rect(last)
            assert not w.project.audio_tracks[last].collapsed
            assert view.lane_for(last) == ('fx', 0, 'time')
            assert view.audio_top <= lane.top() <= lane.bottom() <= view.audio_end
    finally:
        close_window(w)

finish()
