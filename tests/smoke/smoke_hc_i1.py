import _path
import os
import sys
from dataclasses import replace
from types import SimpleNamespace

if '--headless' in sys.argv:
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import numpy as np
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from _handcheck import check, finish, wait, wait_until
from phosphor.audio.simulated_output import SimulatedDevice
from phosphor.editor import qt_app as q
from phosphor.editor.composer_view import TRANSFORM_ROLL
from phosphor.engine import cycle_inspection as ci
from phosphor.engine.composition import Note
from phosphor.engine.lane_access import get_points
from phosphor.engine.signal_engine import posed_object
from phosphor.engine.transforms import ROTATE, SPIN, FIELDS, Param


q.configure_graphics()
app = QApplication([])
w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace='Sandbox'))
w.remember_workspace = False
w.audio.device = SimulatedDevice(48000)
w.apply_signal_preferences(q.DEFAULT_SIGNAL_PREFERENCES)
w.resize(1000, 700)
w.show()
w.add_object('Cube')
w.edit('source', q.FREQUENCY_SOURCE)
w.edit('frequency', 220.)
inspector = w.inspector


def cycle():
    wait(100)
    assert inspector.inspection is not None, inspector.error
    return inspector.inspection


def table_row(name):
    names = [inspector.table.item(row, 0).text().split(' · ')[-1].split(':')[0]
             for row in range(inspector.table.rowCount())]
    assert name in names, (name, names)
    return names.index(name)


def faint():
    return [points for points, colour in w.host.scope.overlays
            if abs(colour.alphaF() - .22) < .001 and len(points)]


w.inspect_action.trigger()
with check('i1-02'):
    w.transform_panel.add(SPIN)
    w.transform_panel.param_edited('z', Param(.5))
    before = cycle()
    before_motion = inspector.frozen[2] + inspector.frozen[3]
    try:
        w.play()
        shape = w.scene.shape
        assert wait_until(
            lambda: w.audio.running and .3 < inspector.last_pose[0] < 3.
            and not np.allclose(posed_object(sum(inspector.last_pose), shape)[0],
                                posed_object(before_motion, shape)[0]),
            3000), 'Playback did not display a pose different from the frozen pose'
        assert not np.allclose(posed_object(0., shape)[0], posed_object(.3, shape)[0])
        assert inspector.inspection is before
        inspector.freeze_button.click()
        after = cycle()
        assert inspector.frozen[2] + inspector.frozen[3] != before_motion
        assert not np.allclose(after.samples, before.samples)
    finally:
        w.audio.stop()
        w.transform_panel.action('remove')

with check('i1-03'):
    w.add_object('Tetrahedron')
    before = cycle()
    inspector.scrub(0)
    wait(45)
    ring = w.host.scope.overlays[-1][0][-120:].copy()
    inspector.slider.setFocus()
    QTest.keyClick(inspector.slider, Qt.Key.Key_Right)
    wait(45)
    assert inspector.index == inspector.sample_box.value() == 1
    assert not np.allclose(ring, w.host.scope.overlays[-1][0][-120:])
    w.apply_signal_preferences(dict(q.DEFAULT_SIGNAL_PREFERENCES, shape_redraw=True, shape_redraw_count=2))
    after = cycle()
    assert len(after.edge) > len(before.edge)
    index = next(i for i in range(after.count) if not ci.sample_info(after, i).travel
                 and ci.sample_info(after, i).shape == 0
                 and ci.sample_info(after, i).visits >= 2 and ci.next_visit(after, i) is not None)
    inspector.scrub(index)
    start = ci.sample_info(after, index)
    inspector.next_button.click()
    end = ci.sample_info(after, inspector.index)
    assert after.edge[start.segment] == after.edge[end.segment] and start.visit != end.visit
    assert f'visit {end.visit} of {end.visits}' in inspector.info.text()
    assert end.visits == 2 * np.count_nonzero(before.edge == after.edge[end.segment])
w.select_shape(1)
w.remove_button.click()
w.apply_signal_preferences(q.DEFAULT_SIGNAL_PREFERENCES)
with check('i1-04'):
    w.add_object('Text')
    w.apply_signal_preferences(dict(q.DEFAULT_SIGNAL_PREFERENCES, corner_dwell_us=30.))
    w.edit('travel_mode', 'Faster travel')
    w.edit('travel_speed', 64.)
    fast = cycle()
    for name in ('Cube', 'Text', 'Travel', 'Corner dwell'):
        assert inspector.table.item(table_row(name), 1).text().endswith('%')
    w.edit('travel_speed', 4.)
    slow = cycle()
    assert slow.travel_share > fast.travel_share
    assert all(a.share < b.share for a, b in zip(slow.shares, fast.shares))
    travel_sample = next(i for i in range(slow.count) if (
        (info := ci.sample_info(slow, i)).travel and not info.held and info.shape != info.target))
    inspector.scrub(travel_sample)
    assert 'Travel: ' in inspector.info.text() and ' → ' in inspector.info.text(), inspector.info.text()
    row = table_row('Text')
    item = inspector.table.item(row, 0)
    inspector.table.scrollToItem(item)
    QTest.mouseClick(inspector.table.viewport(), Qt.MouseButton.LeftButton,
                     pos=inspector.table.visualItemRect(item).center())
    assert inspector.index == ci.first_sample_of(slow, 1)
    assert 'Text:' in inspector.info.text() and '· drawing' in inspector.info.text()
    w.toggle_objects('mute', 1)
    cycle()
    assert 'Not drawn' in inspector.table.item(table_row('Text'), 0).toolTip()

with check('i1-05'):
    inspector.source_button.click()
    low = cycle()
    dots = len(w.host.scope.overlays[-2][0])
    inspector.pitch.setValue(880.)
    high = cycle()
    assert high.count < low.count and len(w.host.scope.overlays[-2][0]) < dots
    inspector.source_button.click()
    assert inspector.pitch.value() == 220. and cycle().count == low.count

with check('i1-06'):
    w.select_shape(0)
    inspector.pin_button.click()
    reference = inspector.reference
    assert reference is not None
    w.transform_panel.add(ROTATE)
    field = w.transform_panel.editors[ROTATE][1][[f.name for f in FIELDS[ROTATE]].index('z')]
    field.make_varying('35')
    current = cycle()
    assert inspector.reference is reference and current.pose_seconds == reference.pose_seconds
    assert 'up to' in inspector.reference_info.text() and 'up to 0.0000' not in inspector.reference_info.text()
    assert len(w.host.scope.overlays[-5][0])
    inspector.reference_box.setChecked(False)
    wait(40)
    assert not len(w.host.scope.overlays[-5][0])
    inspector.reference_box.setChecked(True)
    wait(40)
    assert len(w.host.scope.overlays[-5][0])
    w.inspect_action.trigger()
    assert not inspector.active and inspector.reference is reference
    w.inspect_action.trigger()
    assert cycle().pose_seconds == reference.pose_seconds
    inspector.clear_button.click()
    assert inspector.reference is None and not inspector.clear_button.isEnabled()

w.set_workspace(q.COMPOSER)
w.add_object('Cube')
w.store_clip_scene()
w.set_project(replace(w.project, notes=(Note(0., 4., 57),)))
timeline = w.composer_panel.timeline
timeline.set_lane(('on', 0), ((0., 1., 'hold'), (1., 0., 'hold'), (3., 1., 'hold')))
wait(80)

with check('i1-07'):
    w.seek_song(.25)
    menu = w.build_object_menu(0)
    next(a for a in menu.actions() if a.text() == 'Inspect one cycle').trigger()
    on = cycle()
    assert not on.empty and np.any(w.host.scope.signal)
    inspector.set_active(False)
    w.seek_song(.75)
    menu = w.build_object_menu(0)
    next(a for a in menu.actions() if a.text() == 'Inspect one cycle').trigger()
    inspection = cycle()
    assert 'clip time' in inspector.pose_label.text() and abs(inspection.pose_seconds - .75) < 1e-9
    assert 'switched Off at this pose' in inspector.table.item(table_row('Cube'), 0).toolTip()
    assert inspection.empty and not np.any(w.host.scope.signal)

with check('i1-08'):
    inspector.set_active(False)
    key = ('on', 0)
    timeline.set_lane(key, ())
    menu = w.build_object_menu(0)
    next(a for a in menu.actions() if a.text() == 'Automate On/Off').trigger()
    timeline.set_roll(TRANSFORM_ROLL)
    timeline.lane_scroll = 0
    wait(45)
    row = next(i for i, block in enumerate(timeline.lane_blocks()) if block.key == key)
    y = round(timeline.switch_rect(timeline.block_rect(row)).center().y())
    clip = w.project.clips[0]
    start = QPoint(round(timeline.x_of(clip.start + 1.)), y)
    end = QPoint(round(timeline.x_of(clip.start + 3.)), y)
    assert timeline.rect().contains(start) and timeline.rect().contains(end), (start, end)
    QTest.mousePress(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(timeline, end)
    QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    points = get_points(w.project.clips[0], key)
    assert [point[1] for point in points] == [1., 0., 1.], points
    assert abs(points[1][0] - 1.) <= .25 and abs(points[2][0] - 3.) <= .25, points
    on_to_off, off_to_on = (float(w.project.seconds(beat)) for beat, _, _ in points[1:])
    margin = 2. / w.scene.settings.drawing_hz
    for seconds, off in ((on_to_off - margin, False), (on_to_off + margin, True),
                         (off_to_on - margin, True), (off_to_on + margin, False)):
        w.seek_song(seconds)
        wait(50)
        assert bool(faint()) == off, (seconds, off)
    w.seek_song(0.)
    try:
        w.start_song(count_in=0)
        for seconds, off in ((.15, False), (.65, True), (1.15, True), (1.65, False)):
            assert wait_until(lambda: w.audio.running and w.playhead >= seconds, 3000)
            assert w.playhead < seconds + .25 and bool(faint()) == off, (w.playhead, off)
    finally:
        w.stop_song()

w.timer.stop()
w.shutdown_audio()
w.force_close = True
w.release_views()
w.close()
finish()
