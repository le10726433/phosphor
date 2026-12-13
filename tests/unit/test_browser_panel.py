"""Library drags: the mime payloads, the window's drop calls and a scene file dropped on Composer."""
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from phosphor.editor.browser_panel import (FILE, KIND, LIBRARY_MIME, PATH, FileList, LibraryPage,
                                            library_mime, library_payload)


class LibraryMimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_round_trip_each_kind(self):
        for kind, data, expected in (
            ('scenes', '/tmp/one.scene', '/tmp/one.scene'),
            ('models', '/tmp/one.obj', '/tmp/one.obj'),
            ('objects', 'Cube', 'Cube'),
            ('equations', ('parametric', 'builtin', 'Circle'), ('parametric', 'builtin', 'Circle')),
            ('transforms', ('recipe', 'Spin'), ('recipe', 'Spin')),
        ):
            with self.subTest(kind=kind):
                self.assertEqual(library_payload(library_mime(kind, data)), (kind, expected))
                self.assertIsInstance(library_payload(library_mime(kind, data))[1], type(expected))

    def test_bad_payloads_are_none(self):
        from PySide6.QtCore import QByteArray, QMimeData
        bad = QMimeData(); bad.setData(LIBRARY_MIME, QByteArray(b'{'))
        self.assertIsNone(library_payload(bad))
        self.assertIsNone(library_payload(None))
        self.assertIsNone(library_payload(library_mime('files', 'x')))
        self.assertIsNone(library_payload(library_mime('scenes', 3)))
        self.assertIsNone(library_payload(library_mime('equations', ['a', 'b'])))
        self.assertIsNone(library_payload(library_mime('transforms', ['a', 'b', 'c'])))

    def test_scenes_carry_the_url_and_files_stay_urls_only(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtWidgets import QListWidgetItem
        page = LibraryPage('hint', 'button', lambda data: None)
        page.kind = 'scenes'
        page.set_entries([('Heading', '', None), ('One', '', '/tmp/one.scene')])
        heading = page.list.item(0); item = page.list.item(1)
        self.assertFalse(page.list.mimeData([heading]).hasFormat(LIBRARY_MIME))
        mime = page.list.mimeData([item])
        self.assertTrue(mime.hasFormat(LIBRARY_MIME))
        self.assertEqual([url.toLocalFile() for url in mime.urls()], [QUrl.fromLocalFile('/tmp/one.scene').toLocalFile()])
        self.assertEqual(library_payload(mime), ('scenes', '/tmp/one.scene'))
        files = FileList(); audio = QListWidgetItem('one.wav')
        audio.setData(PATH, '/tmp/one.wav'); audio.setData(KIND, FILE)
        audio_mime = files.mimeData([audio])
        self.assertFalse(audio_mime.hasFormat(LIBRARY_MIME))
        self.assertEqual([url.toLocalFile() for url in audio_mime.urls()], [QUrl.fromLocalFile('/tmp/one.wav').toLocalFile()])


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_window(self, workspace='Sandbox'):
        from phosphor.editor.qt_app import Window
        window = Window(SimpleNamespace(scene=None, ready_file=None, workspace=workspace))
        window.timer.stop()
        self.addCleanup(self.close_window, window)
        return window

    def close_window(self, window):
        from PySide6.QtCore import QCoreApplication, QEvent
        window.force_close = True; window.building = False; window.shutdown_audio()
        window.scene.mark_saved(); window.project_dirty = False
        window.release_views(); window.close(); window.deleteLater(); self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_object_drop_adds_to_the_scene(self):
        window = self.make_window()
        before = len(window.scene.settings.shapes)
        name = next(data for label, tip, data in window.browser_objects() if data is not None)
        self.assertTrue(window.drop_library('objects', name))
        self.assertEqual(len(window.scene.settings.shapes), before + 1)

    def test_transform_drop_selects_the_row_and_grows_its_stack(self):
        from phosphor.engine.transform_presets import BUILTIN_RECIPES
        window = self.make_window()
        window.add_object('Cube')
        before = len(window.scene.settings.shapes[0].transforms)
        recipe = next(iter(BUILTIN_RECIPES))
        self.assertTrue(window.drop_library('transforms', ('recipe', recipe), row=0))
        self.assertEqual(window.scene.selected, 0)
        self.assertGreater(len(window.scene.settings.shapes[0].transforms), before)

    def drag(self, target, mime, point):
        """Send a drag enter, move and drop to target (a QWindow or a widget), as Qt delivers an OS drag."""
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
        pos = QPoint(int(point[0]), int(point[1]))
        enter = QDragEnterEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(target, enter)
        move = QDragMoveEvent(pos, Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(target, move)
        drop = QDropEvent(QPointF(*point), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(target, drop)
        self.app.processEvents()
        return enter.isAccepted(), drop.isAccepted()

    def test_drops_reach_the_scope_and_the_lists_through_the_event_filter(self):
        from phosphor.editor.browser_panel import library_mime
        from phosphor.engine.transform_presets import BUILTIN_RECIPES
        window = self.make_window(); window.show(); self.app.processEvents()
        name = next(data for label, tip, data in window.browser_objects() if data is not None)
        before = len(window.scene.settings.shapes)
        self.assertEqual(self.drag(window.main_host.view, library_mime('objects', name), (100, 100)), (True, True))
        self.assertEqual(len(window.scene.settings.shapes), before + 1)
        self.assertEqual(self.drag(window.shape_list.viewport(), library_mime('objects', name), (10, 5)), (True, True))
        self.assertEqual(len(window.scene.settings.shapes), before + 2)
        stack = len(window.scene.settings.shapes[0].transforms)
        recipe = ('recipe', next(iter(BUILTIN_RECIPES)))
        window.shape_list.setCurrentRow(0); window.select_shape(0)
        self.assertEqual(self.drag(window.transform_panel.list.viewport(), library_mime('transforms', recipe), (10, 5)), (True, True))
        self.assertGreater(len(window.scene.settings.shapes[0].transforms), stack)
        # A transform is refused by the scope, and a plain file drag is not a library drop.
        from PySide6.QtCore import QMimeData, QUrl
        self.assertFalse(self.drag(window.main_host.view, library_mime('transforms', recipe), (100, 100))[0])
        plain = QMimeData(); plain.setUrls([QUrl.fromLocalFile('/tmp/x.wav')])
        shapes = len(window.scene.settings.shapes)
        self.drag(window.main_host.view, plain, (100, 100))
        self.assertEqual(len(window.scene.settings.shapes), shapes)

    def test_building_refuses_scope_drags(self):
        from phosphor.editor.browser_panel import library_mime
        window = self.make_window(); window.show(); self.app.processEvents()
        name = next(data for label, tip, data in window.browser_objects() if data is not None)
        before = len(window.scene.settings.shapes)
        window.building = True
        self.assertFalse(self.drag(window.main_host.view, library_mime('objects', name), (100, 100))[1])
        self.assertEqual(len(window.scene.settings.shapes), before)

    def test_transform_drags_need_an_object_row(self):
        from PySide6.QtCore import QPoint
        from phosphor.editor.browser_panel import library_mime
        from phosphor.editor.qt_app import PANEL_SCENE
        from phosphor.engine.transform_presets import BUILTIN_RECIPES
        window = self.make_window(); window.show_panel(PANEL_SCENE)
        window.shape_list.setMinimumHeight(240); window.show(); self.app.processEvents()
        window.add_object('Cube'); window.add_object('Cube')
        recipe = ('recipe', next(iter(BUILTIN_RECIPES)))
        mime = library_mime('transforms', recipe)
        viewport = window.shape_list.viewport()
        last = window.shape_list.visualItemRect(window.shape_list.item(window.shape_list.count()-1)).bottom()
        point = (10, min(viewport.height()-2, last+10))
        self.assertEqual(window.shape_list.indexAt(QPoint(*point)).row(), -1)
        before = len(window.scene.settings.shapes[0].transforms)
        self.assertEqual(self.drag(viewport, mime, point), (False, False))
        self.assertEqual(len(window.scene.settings.shapes[0].transforms), before)
        center = window.shape_list.visualItemRect(window.shape_list.item(0)).center()
        self.assertEqual(self.drag(viewport, mime, (center.x(), center.y())), (True, True))
        self.assertEqual(window.scene.selected, 0)
        self.assertGreater(len(window.scene.settings.shapes[0].transforms), before)

    def test_drops_are_ignored_in_the_builder(self):
        window = self.make_window()
        before = len(window.scene.settings.shapes)
        window.building = True
        self.assertFalse(window.drop_library('objects', 'Cube'))
        self.assertEqual(len(window.scene.settings.shapes), before)

    def test_scene_file_drop_adds_a_composer_clip_at_the_beat(self):
        from phosphor.editor.qt_scene import Scene
        window = self.make_window('Composer')
        window.set_project(replace(window.project, clips=(replace(window.project.clips[0], length=4.),)))
        before = len(window.project.clips)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'intro.scene.json'
            Scene().save(path)
            window.add_scene_file_clip(path, 8.0)
        clip = next(clip for clip in window.project.clips if clip.start == 8.0)
        self.assertEqual(clip.name, 'intro')
        self.assertEqual(len(window.project.clips), before + 1)

    def test_composer_scene_drag_drops_at_the_beat_and_refuses_a_clip(self):
        from phosphor.editor.browser_panel import library_mime
        from phosphor.editor.qt_scene import Scene
        window = self.make_window('Composer'); window.show(); self.app.processEvents()
        timeline = window.composer_panel.timeline
        window.set_project(replace(window.project, clips=(replace(window.project.clips[0], length=4.),)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'intro.scene.json'
            Scene().save(path)
            mime = library_mime('scenes', str(path))
            y = (timeline.metrics.ruler_height + timeline.audio_top) // 2
            self.assertEqual(self.drag(timeline, mime, (timeline.x_of(8.), y)), (True, True))
            clip = next(clip for clip in window.project.clips if clip.start == 8.0)
            index = window.project.clips.index(clip)
            self.assertEqual(timeline.selected_clip, index)
            self.assertEqual(window.clip_index, index)
            before = len(window.project.clips)
            self.assertFalse(self.drag(timeline, mime, (timeline.x_of(.5), y))[1])
            self.assertEqual(len(window.project.clips), before)
