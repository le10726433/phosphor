import _path  # noqa: F401

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from _handcheck import EnvironmentSkip, check, finish, wait
import subprocess
import time

import numpy as np
import soundfile
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractScrollArea

from _handcheck import bring_to_front, key, wait_until

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    os.environ['PHOSPHOR_USER_DIR'] = folder
    from phosphor.editor import qt_app as q

    q.configure_graphics()
    app = QApplication([])

    def open_window(workspace='Sandbox'):
        window = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
        window.browser_places_path = root / 'browser.json'
        window.remember_recent = True
        window.recent_path = root / 'recent-files.json'
        window.error = lambda error: (_ for _ in ()).throw(AssertionError(str(error)))
        window.confirm_save = lambda *args, **kwargs: True
        window.confirm_project = lambda *args, **kwargs: True
        window.resize(1100, 760)
        window.show()
        window.browser.rebuild_places()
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
        from dataclasses import replace

        from phosphor.audio.simulated_output import SimulatedDevice
        from phosphor.engine.transforms import ROTATE
        from phosphor.storage.app_files import atomic_json, scene_document
        from phosphor.storage import browser_places

        samples = root / 'Samples'
        samples.mkdir()
        rate = 48000
        tone = .2 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
        stereo = np.column_stack((tone, -tone))
        soundfile.write(samples / 'a.wav', stereo, rate)
        soundfile.write(samples / 'b.wav', stereo * .5, rate)

        def show_browser():
            if not w.browser.isVisible():
                w.bar_buttons[q.BROWSER].click()
            return w.browser

        def open_files():
            browser = show_browser()
            browser.tabs.setCurrentIndex(0)
            browser.open_folder(samples)
            assert wait_until(lambda: browser.list.findItems('a.wav', Qt.MatchFlag.MatchExactly), 2500)
            assert wait_until(browser.star.isEnabled, 2500), browser.message.text()
            return browser

        def named(widget, name):
            return widget.findItems(name, Qt.MatchFlag.MatchExactly)[0]

        with check('aw4-01'):
            browser = open_files()
            before = w.browser_split.sizes()[0]
            handle = w.browser_split.handle(1)
            center = handle.rect().center()
            QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=center)
            QTest.mouseMove(handle, center + QPoint(60, 0), 20)
            QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=center)
            width = w.browser_split.sizes()[0]
            assert abs(width - before - 60) <= 3, (before, width)
            w.save_preferences()
            close_window(w)
            w = open_window()
            assert w.browser.isVisible() and abs(w.browser_split.sizes()[0] - width) <= 3
            assert w.preferences['browser_folder'] == str(samples)
            assert wait_until(lambda: w.browser.list.findItems('a.wav', Qt.MatchFlag.MatchExactly), 2500)

        with check('aw4-02'):
            browser = open_files()
            places = [browser.places.itemText(i) for i in range(browser.places.count())]
            assert 'Home' in places and 'Music' in places, places
            if Path('/Volumes').is_dir():
                expected = {p.name for p in Path('/Volumes').iterdir() if p.is_dir() and not p.name.startswith('.')}
                assert expected <= set(places), (expected, places)
            assert not browser.star.isChecked()
            browser.star.click()
            assert browser.star.isChecked()
            close_window(w)
            w = open_window()
            browser = open_files()
            assert browser.star.isChecked()
            assert any(browser.places.itemText(i) == '★ Samples' for i in range(browser.places.count()))
            browser.star.click()
            assert not browser.star.isChecked() and not browser_places.read_favourites(w.browser_places_path)

        with check('aw4-04'):
            soundfile.write(samples / 'c.flac', stereo, rate)
            soundfile.write(samples / 'd.aiff', stereo, rate)
            from phosphor.engine.video_export import find_ffmpeg
            ffmpeg = find_ffmpeg()  # Homebrew on the Mac, WinGet on Windows (HF5).
            if not ffmpeg: raise EnvironmentSkip('ffmpeg is not installed on this machine')
            subprocess.run([ffmpeg, '-v', 'error', '-i', str(samples / 'a.wav'),
                            str(samples / 'e.mp3')], check=True, timeout=10, capture_output=True)
            browser = open_files()
            for name in ('a.wav', 'c.flac', 'd.aiff', 'e.mp3'):
                assert wait_until(lambda: browser.list.findItems(name, Qt.MatchFlag.MatchExactly), 3000), name
                browser.list.setCurrentItem(named(browser.list, name))
                assert wait_until(lambda: browser.info.text() == '1.0 s · 48 kHz · stereo', 3000), (name, browser.info.text())

        with check('aw4-05'):
            path = samples / 'long.wav'
            with soundfile.SoundFile(path, 'w', rate, 2) as audio:
                chunk = np.tile(stereo, (10, 1))
                for _ in range(60):
                    audio.write(chunk)
            w.set_workspace('Composer')
            w.audio.device = SimulatedDevice(rate)
            browser = open_files()
            w.add_audio_clip_file(samples / 'a.wav')
            browser.list.setCurrentItem(named(browser.list, 'a.wav'))
            browser.auto.setChecked(True)
            displayed = w.fresh_playback_windows
            QTest.keyClick(browser.list, Qt.Key.Key_Down)
            assert browser.list.currentItem().text() == 'b.wav'
            assert wait_until(lambda: w.audio.preview_running, 2500)
            assert browser.preview_path.resolve() == (samples / 'b.wav').resolve()
            assert wait_until(lambda: w.fresh_playback_windows > displayed, 500)
            w.play_button.click()
            assert w.audio.running and w.audio.composer is not None and not w.audio.preview_running
            w.stop_song()
            browser.auto.setChecked(False)
            started = time.monotonic()
            browser.start_preview(path)
            assert wait_until(lambda: w.audio.preview_running, 1000), browser.message.text()
            assert time.monotonic() - started <= 1.
            playing = time.monotonic()
            assert wait_until(lambda: not w.audio.preview_running, 33000), 'preview exceeded 33 s'
            assert 29.5 <= time.monotonic() - playing <= 33.
            assert wait_until(lambda: browser.play.text() == '▶', 1000)

        with check('aw4-06'):
            browser = open_files()
            w.set_workspace('Composer')
            w.load_project(replace(w.project, audio_tracks=(), audio_clips=()), None)
            w.seek_song(float(w.project.seconds(2.)))
            browser.list.setCurrentItem(named(browser.list, 'a.wav'))
            browser.add.click()
            assert wait_until(lambda: len(w.project.audio_clips) == 1, 2500), (
                w.workspace, browser.message.text(), browser.list.selected_files())
            assert w.project.audio_clips[0].start == 2., w.project.audio_clips
            assert w.history._index == 1
            w.undo()
            assert not w.project.audio_clips
            assert QGuiApplication.platformName() == 'cocoa', 'needs native: Enter activation'
            bring_to_front(w)
            w.seek_song(float(w.project.seconds(3.)))
            browser.list.setCurrentItem(named(browser.list, 'b.wav'))
            browser.list.setFocus()
            key('return')
            if not wait_until(lambda: len(w.project.audio_clips) == 1, 300):
                key(76, 'keypad')  # The dedicated macOS Enter key.
            assert wait_until(lambda: len(w.project.audio_clips) == 1, 1000), 'Enter did not add the selected file'
            clip = w.project.audio_clips[0]
            assert clip.start == 3. and clip.name == 'b.wav'
            assert w.history._index == 1
            w.undo()
            assert not w.project.audio_clips

        with check('aw4-07'):
            browser = open_files()
            w.set_workspace('Sandbox')
            w.add_object('Cube')
            scene_path = samples / 'cube.scene.json'
            atomic_json(scene_path, scene_document(w.scene.settings, w.scene.mode, ''))
            (samples / 'triangle.obj').write_text(
                '\n'.join(('v 0 0 0', 'v 1 0 0', 'v 0 1 0', 'f 1 2 3', '')), encoding='utf-8')

            def activate(page, name):
                browser.tabs.setCurrentWidget(page)
                assert wait_until(lambda: page.item_named(name) is not None, 3000), (name, page.names())
                item = page.item_named(name)
                page.list.scrollToItem(item)
                position = page.list.visualItemRect(item).center()
                QTest.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton, pos=position)
                QTest.mouseDClick(page.list.viewport(), Qt.MouseButton.LeftButton, pos=position)
                wait(60)

            def equation():
                count = len(w.scene.settings.shapes)
                activate(browser.equations, 'Helix')
                assert len(w.scene.settings.shapes) == count + 1 and w.scene.shape.solid == q.PARAMETRIC_OBJECT
                w.undo()
                assert len(w.scene.settings.shapes) == count

            equation()
            w.transform_panel.set_presets_path(root / 'transform-presets.json')
            w.transform_panel.add(ROTATE)
            assert w.transform_panel.save_step(0, name='Tilt')
            assert w.transform_panel.save_stack(name='Saved stack')
            before = len(w.scene.shape.transforms)
            activate(browser.transforms, 'Tilt')
            assert len(w.scene.shape.transforms) == before + 1
            before = len(w.scene.shape.transforms)
            activate(browser.transforms, 'Saved stack')
            assert len(w.scene.shape.transforms) == before + 1
            w.set_workspace('Composer')
            w.append_clip()
            assert w.clip_index is not None
            equation()
            browser.open_folder(samples)
            w.ask = lambda title, message: True
            activate(browser.scenes, scene_path.name)
            assert w.workspace == 'Sandbox' and w.scene.shape.solid == 'Cube'
            assert w.sandbox_scene.path.resolve() == scene_path.resolve()
            opened = []
            original_dialog = w.model_import_dialog

            def model_dialog(mesh, triangles, clips=None):  # EF2 added the clips argument.
                dialog = original_dialog(mesh, triangles, clips)
                opened.append(triangles)
                QTimer.singleShot(0, dialog.reject)
                return dialog

            w.model_import_dialog = model_dialog
            activate(browser.models, 'triangle.obj')
            assert opened == [1], opened

        with check('aw4-08'):
            browser = show_browser()
            w.resize(1000, 700)
            w.set_immersive(True)
            assert wait_until(lambda: w.isFullScreen() and not w.left_panel.isVisible(), 3000)
            w.set_immersive(False)
            assert wait_until(lambda: not w.isFullScreen() and browser.isVisible(), 3000)
            wait(100)
            # macOS may restore a slightly different frame after full screen: the item is about the
            # layout at 1000x700, so set the size again before checking it.
            w.resize(1000, 700)
            wait(150)
            assert browser.isVisible() and (w.width(), w.height()) == (1000, 700), (w.width(), w.height())
            for index in range(browser.tabs.count()):
                browser.tabs.setCurrentIndex(index)
                wait(40)
                page = browser.tabs.currentWidget()
                assert page.width() <= browser.width() and not page.rect().isEmpty()
                for scroll in page.findChildren(QAbstractScrollArea):
                    if scroll.isVisible():
                        assert scroll.horizontalScrollBar().maximum() == 0, browser.tabs.tabText(index)
    finally:
        close_window(w)

finish()
