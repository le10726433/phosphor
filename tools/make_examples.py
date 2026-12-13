"""Rebuild the bundled example projects, or check them without writing."""
import _path  # noqa: F401
import argparse
from dataclasses import replace
import json

from phosphor.engine.composition import Clip, Note, Project
from phosphor.engine.function_plot import PARAMETRIC_OBJECT, PRESETS as PLOTS
from phosphor.engine.recurrence import RECURRENCE_OBJECT, PRESETS as RECURRENCES
from phosphor.engine.signal_engine import Settings, Shape
from phosphor.engine.transforms import (NOISE, RADIAL_ARRAY, SPIN, NoiseOptions,
                                        Param, new_transform, resting_tilt_step)
from phosphor.storage.examples import EXAMPLES_DIR
from phosphor.storage.project_files import project_document, save_project


def _unversioned(value):
    if isinstance(value, dict):
        return {key: _unversioned(item) for key, item in value.items() if key != 'version'}
    if isinstance(value, list):
        return [_unversioned(item) for item in value]
    return value


def build() -> dict[str, Project]:
    spin = new_transform(SPIN).with_param('y', Param(.25))
    cube = Settings(shapes=(Shape(transforms=(resting_tilt_step(), spin)),), music_gain=.3)
    melody = []
    beat = 0.
    for pitch, length, velocity in ((57, 1., .65), (60, 1., .8), (64, 2., 1.),
                                    (69, 2., .9), (67, 2., .7), (64, 2., .85),
                                    (60, 2., .6), (57, 2., .75)):
        melody.append(Note(beat, length, pitch, velocity))
        beat += length

    lissajous = Settings(shapes=(Shape(solid=PARAMETRIC_OBJECT,
                                      plot=PLOTS['Lissajous 3:2'], shape_size=.6),), music_gain=.25)
    chords = tuple(Note(float(i * 4), 4., pitch,
                        glide=1. if i == 3 and j == 2 else 0.)
                   for i, triad in enumerate(((60, 64, 67), (57, 60, 64),
                                              (53, 57, 60), (55, 59, 62)))
                   for j, pitch in enumerate(triad))

    noise = replace(new_transform(NOISE), noise=NoiseOptions('Pink', 'Wobble'))
    noise = (noise.with_param('intensity', Param(.03)).with_param('speed', Param(8.))
             .with_param('detail', Param(3.)))
    text = Settings(shapes=(Shape(solid='Text', text='PHOSPHOR', shape_size=.5,
                                 transforms=(noise,)),))

    radial = (new_transform(RADIAL_ARRAY).with_param('count', Param(3.))
              .with_param('radius', Param(.6)))
    circle = Settings(shapes=(Shape(solid='Tilting circle', shape_size=.4,
                                   transforms=(radial,)),))
    lorenz = Settings(shapes=(Shape(solid=RECURRENCE_OBJECT,
                                   recurrence=RECURRENCES['Lorenz attractor']),))
    return {
        'spinning-cube': Project(notes=tuple(melody), velocity=True,
                                 clips=(Clip(0., 16., cube, 'mixed', 'Spinning cube'),)),
        'lissajous-chords': Project(notes=chords, chords=True,
                                    clips=(Clip(0., 16., lissajous, 'mixed', 'Lissajous chords'),)),
        'phosphor-text': Project(notes=(Note(0., 16., 57),),
                                clips=(Clip(0., 16., text, 'drawing', 'PHOSPHOR', lanes=(
                                    ('drawing_gain', ((0., .2, 'linear'), (8., 1., 'linear'))),)),)),
        'two-scenes': Project(bpm=100.,
                              notes=tuple(Note(float(i * 4), 4., pitch) for i, pitch in
                                          enumerate((45, 45, 48, 43, 45, 48, 43, 45))),
                              clips=(Clip(0., 16., circle, 'drawing', 'Tilting circle'),
                                     Clip(16., 16., lorenz, 'drawing', 'Lorenz')),
                              markers=((0., 'Intro'), (16., 'Lorenz')),
                              tempo_changes=((16., 110.),)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Compare shipped JSON without writing')
    args = parser.parse_args()
    projects = build()
    if not args.check:
        EXAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    different = []
    for slug, project in projects.items():
        path = EXAMPLES_DIR/f'{slug}.project.json'
        if args.check:
            try:
                matches = _unversioned(json.loads(path.read_text(encoding='utf-8'))) == _unversioned(project_document(project))
            except (OSError, ValueError):
                matches = False
            if not matches:
                different.append(slug)
        else:
            save_project(path, project)
    if different:
        print('Examples differ: ' + ', '.join(different))
        return 1
    print('Examples check OK (4 projects)' if args.check else 'Wrote 4 example projects')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
