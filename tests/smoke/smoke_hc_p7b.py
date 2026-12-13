"""Check redraw budget feedback and audition cache invalidation across projects."""
import _path
from smoke_hc_a1 import RATE, application, editor, match_live, render
from _handcheck import check, finish
from dataclasses import replace
from pathlib import Path
import tempfile

import numpy as np
from phosphor.engine.composition import Note, SANDBOX, render_song
from phosphor.engine.model_object import MODEL_OBJECT, Model
from phosphor.engine.route_plan import SHORTEST_PATH
from phosphor.engine.signal_engine import Shape, render as render_scene


app = application()
with check('p7b-05'), editor(app, SANDBOX) as w:
    angle = np.arange(30001, dtype=float) * .17
    vertices = tuple(map(tuple, np.column_stack((np.cos(angle), np.sin(angle), np.zeros_like(angle))).tolist()))
    model = Model('Dense route', vertices, tuple((i, i + 1) for i in range(len(vertices) - 1)))
    shapes = tuple(Shape(solid=MODEL_OBJECT, model=model, position_x=x, shape_size=.2)
                   for x in (-.6, 0., .6))
    w.scene.settings = replace(w.scene.settings, shapes=shapes)
    w.signal_preferences.update(shape_redraw=True, shape_redraw_count=3)
    assert w.output_settings().shape_redraw_count == 1
    w.last_status = 0
    w.housekeeping(display=False)
    assert 'Redraw inactive: Shape redraw exceeds the path detail budget' in w.status.text(), w.status.text()
    w.signal_preferences['shape_redraw'] = False
    assert w.output_settings().shape_redraw_count == 1
    w.last_status = 0
    w.housekeeping(display=False)
    assert 'Redraw inactive:' not in w.status.text()

    w.scene.settings = replace(w.scene.settings, shapes=(Shape(solid='Tetrahedron'),))
    times = np.arange(RATE // 40) / RATE
    before = render_scene(times, w.output_settings())[0]
    w.apply_signal_preferences(dict(w.signal_preferences, route_mode=SHORTEST_PATH))
    settings = w.output_settings()
    after = render_scene(times, settings)[0]
    assert settings.route_mode == SHORTEST_PATH and not np.allclose(before, after)

with check('p7b-06'), editor(app) as w, tempfile.TemporaryDirectory() as folder:
    root = Path(folder)

    def make(name, kind, x):
        w.new_project()
        w.add_object(kind)
        w.add_object('Tetrahedron')
        w.shape_list.setCurrentRow(0)
        w.edit('position_x', x)
        w.set_project(replace(w.project, notes=(Note(0., 8., 57),), chords=False))
        w.project_path = root / f'{name}.project.json'
        assert w.save_project()
        return w.project_path

    first_path = make('First', 'Cube', -.5)
    second_path = make('Second', 'Octahedron', .5)
    previous = None
    for path in (first_path, second_path):
        w.open_project_path(str(path))
        assert not w.solo_ids
        original = w.project
        w.shape_list.setCurrentRow(0)
        w.toggle_objects('solo')
        assert len(w.solo_ids) == 1
        clip = original.clips[0]
        only = replace(clip, settings=replace(clip.settings, shapes=clip.settings.shapes[:1]))
        solo_project = replace(original, clips=(only,))
        expected = render_song(.5 + np.arange(2000)/RATE, solo_project, w.output_settings())
        samples = render(w, .5, 2000)
        np.testing.assert_array_equal(samples, expected)
        assert np.any(samples) and (previous is None or not np.array_equal(samples, previous))
        start = render_song(np.arange(RATE//4)/RATE, solo_project, w.output_settings()).astype('float32')
        match_live(w, start, .25)
        previous = samples
finish()
