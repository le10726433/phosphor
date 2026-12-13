"""Composer On/Off controls, cycle timing, playback, and scene-clip mute."""
import _path
from smoke_hc_a1 import RATE, application, editor, match_live, playback_export, q, record_paint, render
from _handcheck import check, finish, wait
from dataclasses import replace
from pathlib import Path
import tempfile

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from phosphor.engine import switch_lane as sw
from phosphor.engine.composition import Note, clip_settings, render_song, song_cycle
from phosphor.engine.cycle_inspection import inspect_cycle
from phosphor.engine.lane_access import get_points
from phosphor.engine.signal_engine import posed_object, posed_shapes
from phosphor.storage.app_files import atomic_json
from phosphor.storage.project_files import project_document

KEY = ('on', 1)
STEP = ('on', 0, 0)
LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier


def action(menu, caption):
    return next(item for item in menu.actions() if item.text() == caption)


def prepare(w):
    w.add_object('Cube')
    w.add_object('Tetrahedron')
    w.set_project(replace(w.project, notes=(Note(0., 16., 57),), bpm=120., chords=False))
    w.commit_history(force=True)
    view = w.composer_panel.timeline
    view.scale, view.scroll = 60., 0.
    return view


def add_lane(w, view, key=KEY, start=4., end=8.):
    if key == KEY:
        action(w.build_object_menu(1), 'Automate On/Off').trigger()
    else:
        action(w.transform_panel.build_step_menu(0), 'Automate On/Off').trigger()
    view.set_lane(key, sw.paint(sw.DEFAULT, start, end, False))
    w.commit_history(force=True)


def gesture(app, view, start, end):
    QTest.mousePress(view, LEFT, NONE, start)
    if end != start:
        app.sendEvent(view, QMouseEvent(QEvent.Type.MouseMove, QPointF(end), QPointF(view.mapToGlobal(end)),
                                        Qt.MouseButton.NoButton, LEFT, NONE))
    QTest.mouseRelease(view, LEFT, NONE, end)


def paint_lane(view):
    return record_paint(view, lambda log, colors: view.paint_switch(
        log, colors, view.block_rect(0), get_points(view.clip, KEY), colors['trace']))


app = application()
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)

    with check('m2-01'), editor(app) as w:
        view = prepare(w)
        action(w.build_object_menu(1), 'Automate On/Off').trigger()
        points = get_points(w.project.clips[0], KEY)
        assert list(sw.blocks(points, w.project.clips[0].length)) == [(0., w.project.clips[0].length, True)]
        assert view.lane_blocks()[0].title == 'Tetrahedron › On/Off'
        log = paint_lane(view)
        assert not log.outlines and any(box.left() == view.x_of(0.) and box.right() == view.x_of(view.clip.end)
                                        and color.alpha() > 0 for box, color in log.fills)

    with check('m2-02'), editor(app) as w:
        view = prepare(w)
        action(w.build_object_menu(1), 'Automate On/Off').trigger()
        w.commit_history(force=True)
        rect = view.switch_rect(view.block_rect(0))
        at = lambda beat: QPoint(round(view.x_of(beat)) + 1, round(rect.center().y()))
        for start, end, expected in (
            (4., 7.97, ((0., 1., 'hold'), (4., 0., 'hold'), (8., 1., 'hold'))),
            (6., 6., sw.DEFAULT),
            (10., 10., ((0., 0., 'hold'),)),
            (4., 7.97, ((0., 0., 'hold'), (4., 1., 'hold'), (8., 0., 'hold'))),
        ):
            before = w.project
            index = w.history._index
            gesture(app, view, at(start), at(end))
            w.commit_history(force=True)
            assert get_points(w.project.clips[0], KEY) == expected
            assert w.history._index == index + 1 and w.history.undo_label == 'Edit On/Off'
            w.undo()
            assert w.project == before
            w.redo()
        for palette in q.PALETTES:
            w.apply_preferences(dict(w.preferences, palette=palette))
            wait(15)
            assert not view.grab().isNull(), palette
            log = paint_lane(view)
            assert any(box.left() == view.x_of(4.) and box.right() == view.x_of(8.)
                       and color.alpha() > 0 for box, color in log.fills)
            assert [box.left() for box, pen in log.outlines] == [view.x_of(0.), view.x_of(8.)]

    with check('m2-03'), editor(app) as w:
        view = prepare(w)
        # Distinct centers make the hard cut detectable independently of point provenance.
        clip = w.project.clips[0]
        shapes = tuple(replace(shape, position_x=x, shape_size=.2)
                       for shape, x in zip(clip.settings.shapes, (-.65, .65), strict=True))
        w.set_project(replace(w.project, clips=(replace(clip, settings=replace(clip.settings, shapes=shapes)),)))
        add_lane(w, view)
        clip = w.project.clips[0]
        settings = clip_settings(clip, w.output_settings(), w.project)
        for beat, off in ((3.9, False), (4., True), (6., True), (7.9, True), (8., False)):
            cycle = inspect_cycle(settings, beat / 2, 220.)
            if off:
                assert (1, 'off') in cycle.absent and {s.shape for s in cycle.shares} == {0}
                assert cycle.shares[0].share > on_share
            else:
                assert {s.shape for s in cycle.shares} == {0, 1}
                on_share = cycle.shares[0].share
        samples = render(w, frames=RATE*5)
        solo_clip = replace(clip, settings=replace(clip.settings, shapes=shapes[:1]))
        expected = render_song(np.arange(len(samples))/RATE, replace(w.project, clips=(solo_clip,)), w.output_settings())
        assert w.output_settings().switch_sweep_ms == 0
        np.testing.assert_array_equal(samples[2*RATE:4*RATE], expected[2*RATE:4*RATE])
        assert not np.array_equal(samples[2*RATE-480:2*RATE], expected[2*RATE-480:2*RATE])
        assert not np.array_equal(samples[4*RATE:4*RATE+480], expected[4*RATE:4*RATE+480])

    with check('m2-04'), editor(app) as w:
        view = prepare(w)
        w.shape_list.setCurrentRow(0)
        w.show_panel(q.PANEL_SCENE)
        w.scene_sections.setCurrentIndex(1)
        panel = w.transform_panel
        base = w.scene.shape
        panel.add('Map')
        panel.add('Map')
        for index, formula in enumerate(('x + 0.25', 'x * 0.5')):
            panel.select(index)
            field = panel.editors['Map'][1][0]
            field.expression.setText(formula)
            field.expression.editingFinished.emit()
        add_lane(w, view, STEP)

        def samples(beat):
            clip = w.output_project().clips[0]
            shape = posed_shapes(clip_settings(clip, w.output_settings(), w.project).shapes, beat/2)[0]
            return posed_object(beat/2, shape)[0]

        early, off = samples(2.), samples(6.)
        assert not np.allclose(early, off)
        power = panel.list.itemWidget(panel.list.item(0)).power
        power.click()
        np.testing.assert_allclose(samples(2.), off)
        panel.list.itemWidget(panel.list.item(0)).power.click()
        QTest.keyPress(panel, Qt.Key.Key_Alt)
        try:
            QTest.mouseClick(panel.list.itemWidget(panel.list.item(0)).power, LEFT, Qt.KeyboardModifier.AltModifier)
        finally:
            QTest.keyRelease(panel, Qt.Key.Key_Alt)
        assert panel.list.itemWidget(panel.list.item(0)).power.text() == 'S'
        first = replace(base, transforms=w.scene.shape.transforms[:1])
        np.testing.assert_allclose(samples(2.), posed_object(1., first)[0])
        np.testing.assert_allclose(samples(6.), posed_object(3., base)[0])
        w.solo_transform(0)
        panel.bypass_button.click()
        np.testing.assert_allclose(samples(2.), posed_object(1., base)[0])
        np.testing.assert_allclose(samples(6.), posed_object(3., base)[0])
        assert not np.allclose(samples(2.), early)

    with check('m2-05'), editor(app) as w:
        view = prepare(w)
        add_lane(w, view)
        action(view.build_switch_menu(KEY, 1.), 'Turn off here').trigger()
        assert not sw.state_at(get_points(view.clip, KEY), 1.)
        action(view.build_switch_menu(KEY, 5.), 'Turn on here').trigger()
        assert sw.state_at(get_points(view.clip, KEY), 5.)
        view.set_lane(KEY, sw.paint(sw.DEFAULT, 4., 8., False))
        action(view.build_switch_menu(KEY, 5.), 'Turn all on').trigger()
        assert get_points(view.clip, KEY) == sw.DEFAULT
        action(view.build_switch_menu(KEY, 5.), 'Remove On/Off automation').trigger()
        assert get_points(view.clip, KEY) == ()

    with check('m2-06'), editor(app) as w:
        view = prepare(w)
        add_lane(w, view)
        samples = playback_export(w, root / 'Switching.wav')
        match_live(w, samples, 4.1)
        original = w.project.clips[0]
        view.focus_kind = 'clips'
        view.set_playhead(6.)
        action(view.build_clip_menu(0)[0], 'Split at playhead').trigger()
        assert len(w.project.clips) == 2
        y = view.metrics.ruler_height + 12
        gesture(app, view, QPoint(round(view.x_of(6.)) + 2, y), QPoint(round(view.x_of(7.)), y))
        left, right = w.project.clips
        assert right.start == 7., right.start
        for clip in (left, right):
            for absolute in np.arange(clip.start, clip.end, .125):
                assert sw.state_at(get_points(clip, KEY), absolute - clip.start) == sw.state_at(
                    get_points(original, KEY), absolute - original.start), absolute

    with check('m2-07'), editor(app) as w:
        view = prepare(w)
        w.seek_song(.5)
        assert song_cycle(w.project, .5, w.output_settings())[0] is not None
        w.commit_history(force=True)
        menu, _ = view.build_clip_menu(0)
        menu.mute.trigger()
        assert w.project.clips[0].muted
        w.commit_history(now=10000., force=True)
        assert w.history.undo_label == 'Mute clip', w.history.undo_label
        samples = playback_export(w, root / 'Muted.wav', silent=True)
        match_live(w, samples, .3)
        w.composer_panel.cycle.setChecked(True)
        w.display_frame()
        assert not w.audio.cycle_running and not w.audio.running
        assert song_cycle(w.project, .5, w.output_settings())[0] is None
        log = record_paint(view, view.paint_static)
        assert f'{view.clip.name} (muted)' in log.text
        rect = next(rect for rect, pen in log.outlines if pen.style() == Qt.PenStyle.DashLine
                    and rect.top() == view.metrics.ruler_height + 3)
        muted_fill = next(color for box, color in log.fills if box == rect)
        w.composer_panel.cycle.setChecked(False)
        w.undo()
        assert not w.project.clips[0].muted and np.any(render(w))
        normal = record_paint(view, view.paint_static)
        assert next(color for box, color in normal.fills if box == rect).alpha() > muted_fill.alpha()

    with check('m2-08'), editor(app) as w:
        view = prepare(w)
        old = w.project
        legacy = project_document(old)
        legacy['version'] = 6
        old_path = root / 'Legacy.project.json'
        atomic_json(old_path, legacy)
        add_lane(w, view)
        menu, _ = view.build_clip_menu(0)
        menu.mute.trigger()
        assert w.project.clips[0].muted
        w.project_path = root / 'Switching.project.json'
        assert w.save_project()
        new = w.project
        w.open_project_path(str(w.project_path))
        assert w.project == new
        w.open_project_path(str(old_path))
        assert w.project == old and not w.project.clips[0].muted
        assert not get_points(w.project.clips[0], KEY)
        assert np.any(render(w))
finish()
