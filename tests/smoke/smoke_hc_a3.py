"""Relink and collect coverage, missing-video warning, and click-free switching."""
import _path
from smoke_hc_a1 import RATE, application, editor, record_paint, render, video_export
from _handcheck import PlaybackCapture, StallProbe, check, click_report, finish, wait_until
from dataclasses import replace
from pathlib import Path
import tempfile
import time

import numpy as np
import soundfile
from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from phosphor.display import theme
from phosphor.engine import audio_clips
from phosphor.engine.composition import Note
from phosphor.storage.project_files import read_project


def write(path, level):
    path.parent.mkdir(parents=True, exist_ok=True)
    soundfile.write(path, np.full(RATE * 2, level), RATE, subtype='FLOAT')
    return path


def clip_paint(w, index):
    view = w.composer_panel.timeline
    view.scale, view.scroll = 100., 0.
    clip = w.project.audio_clips[index]
    rect = view.audio_rect(clip)
    return rect, record_paint(view, lambda painter, colors: view.paint_audio_clip(
        painter, colors, index, clip, rect))


app = application()
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)

    with check('a3-01'), editor(app) as w:
        paths = [write(root / 'from' / f'{name}.wav', level)
                 for name, level in zip(('first', 'second', 'third'), (.125, .25, .375), strict=True)]
        assert w.add_audio_clip_files(paths, 0.)
        path = root / 'Relink.project.json'
        w.project_path = path
        assert w.save_project()
        same = root / 'same'
        nested = root / 'search' / 'nested'
        same.mkdir()
        nested.mkdir(parents=True)
        assert audio_clips.wait_idle(10)
        for wav, target in zip(paths, (same, same, nested), strict=True):
            wav.rename(target / wav.name)
        seen = []
        prompts = []
        w.pick_audio_file = lambda name, folder='': str(same / name)
        w.pick_folder = lambda title: str(nested.parent)
        w.ask = lambda title, message: (prompts.append(message), True)[1]

        def relink(dialog):
            seen.append(len(dialog.keys()))
            dialog.locate_button.click()
            seen.append(len(dialog.keys()))
            dialog.search_button.click()
            seen.append(len(dialog.keys()))
            return dialog.result()

        w.run_dialog = relink
        with StallProbe(app) as probe:
            w.open_project_path(str(path))
        assert probe.longest_ms <= 250, probe.longest_ms
        assert seen == [3, 1, 0] and any('other missing audio file' in p for p in prompts), (seen, prompts)
        assert all(not c.missing and audio_clips.waveform(c.path, c.fingerprint) is not None
                   for c in w.project.audio_clips)
        for seconds, level in enumerate((.125, .25, .375)):
            np.testing.assert_array_equal(render(w, seconds * 2), level)
        w.undo()
        assert [c.missing for c in w.project.audio_clips] == [False, False, True]

    with check('a3-02'), editor(app) as w:
        wav = write(root / 'skip.wav', .25)
        assert w.add_audio_clip_files([wav], 0.)
        w.project_path = root / 'Skip.project.json'
        assert w.save_project()
        wav.unlink()
        seen = []
        w.run_dialog = lambda dialog: (seen.append(dialog.keys()), dialog.skip_button.click(), dialog.result())[2]
        w.open_project_path(str(w.project_path))
        assert not np.any(render(w))
        view = w.composer_panel.timeline
        clip_rect = view.audio_rect(w.project.audio_clips[0])
        tooltip = view.audio_tooltip(clip_rect.center().x(), clip_rect.center().y())[0]
        assert str(wav.resolve()) in tooltip, tooltip
        _, painted = clip_paint(w, 0)
        assert 'Missing' in painted.text
        assert any(isinstance(fill, QBrush) and fill.style() == Qt.BrushStyle.BDiagPattern
                   for _, fill in painted.fills)
        assert any(isinstance(fill, QColor) and fill == QColor(theme.for_widget(view).colors['clip_red'])
                   for _, fill in painted.fills)
        w.missing_audio_action.trigger()
        assert len(seen) == 2 and seen[0] == seen[1]

    with check('a3-03'), editor(app) as w:
        wav = write(root / 'missing-video.wav', .25)
        assert w.add_audio_clip_files([wav], 0.)
        w.project_path = root / 'Missing Video.project.json'
        assert w.save_project()
        wav.unlink()
        w.open_project_path(str(w.project_path))
        assert w.project.audio_clips[0].missing
        warnings = []
        w.warn = lambda title, message: warnings.append((title, message))
        video_export(w)
        assert len(warnings) == 1
        assert warnings[0][0] == 'Missing audio files'
        assert '1 audio clip is missing and will be silent in this export' in warnings[0][1]

    with check('a3-04'), editor(app) as w:
        first = write(root / 'first' / 'name.wav', .125)
        second = write(root / 'second' / 'name.wav', .25)
        assert w.add_audio_clip_files([first, second], 0.)
        questions = []
        w.ask = lambda title, message: (questions.append(message), False)[1]
        assert not w.collect_media()
        assert len(questions) == 1 and 'Save the project first?' in questions[0]
        original = root / 'original'
        original.mkdir()
        w.project_path = original / 'Collect.project.json'
        assert w.save_project() and w.collect_media()
        media = original / 'Collect media'
        assert sorted(path.name for path in media.iterdir()) == ['name (2).wav', 'name.wav']
        assert not w.project_dirty
        moved = root / 'collected'
        original.rename(moved)
        first.unlink()
        second.unlink()
        w.open_project_path(str(moved / 'Collect.project.json'))
        assert all(not c.missing and Path(c.path).parent == (moved / 'Collect media').resolve()
                   for c in w.project.audio_clips)
        np.testing.assert_array_equal(render(w), .125)
        np.testing.assert_array_equal(render(w, 2.), .25)

    with check('a3-05'), editor(app) as w:
        wav = write(root / 'split.wav', .4)
        assert w.add_audio_clip_files([wav], 0.)
        view = w.composer_panel.timeline
        view.set_playhead(2.)
        view.build_audio_menu(0).split.trigger()
        w.commit_history(force=True)
        rect, normal = clip_paint(w, 1)
        view.build_audio_menu(1).mute.trigger()
        w.commit_history(force=True)
        assert w.history.undo_label == 'Mute audio clip'
        muted_rect, muted = clip_paint(w, 1)
        assert rect == muted_rect
        assert any(box == rect and pen.style() == Qt.PenStyle.DashLine for box, pen in muted.outlines)
        assert muted.fills[0][1].alpha() < normal.fills[0][1].alpha()
        w.signal_preferences['switch_sweep_ms'] = 5.
        smooth = render(w, frames=2*RATE)
        w.signal_preferences['switch_sweep_ms'] = 0.
        hard = render(w, frames=2*RATE)
        assert click_report(smooth, RATE, [RATE])[0]['ratio'] <= 1.
        assert click_report(hard, RATE, [RATE])[0]['ratio'] > 1.
        for signal in (smooth, hard):
            np.testing.assert_allclose(signal[:RATE//2], .4)
            assert not np.any(signal[RATE + RATE//50:])
        w.project_path = root / 'Mute.project.json'
        assert w.save_project() and read_project(w.project_path).audio_clips[1].muted

    with check('a3-06'), editor(app) as w:
        a = write(root / 'solo-a.wav', .125)
        b = write(root / 'solo-b.wav', .25)
        w.add_object('Cube')
        assert w.add_audio_clip_files([a, b], 0.)
        clips = (w.project.audio_clips[0], replace(w.project.audio_clips[1], start=0.))
        w.set_project(replace(w.project, audio_clips=clips, notes=(Note(3., .75, 57),)))
        assert not np.allclose(render(w, 1.55, 500), .375)
        w.signal_preferences['switch_sweep_ms'] = 5.
        view = w.composer_panel.timeline
        _, normal = clip_paint(w, 1)
        normal_scene = record_paint(view, view.paint_static)
        with PlaybackCapture(w) as capture:
            w.start_song(count_in=0)
            try:
                assert wait_until(lambda: len(capture.samples()) >= RATE//2, 2500)
                assert w.audio.composer is not None
                switch = time.perf_counter()
                view.build_audio_menu(0).solo.trigger()
                assert view.audio_badge(0) == 'S' and view.audio_silenced(1)
                assert wait_until(lambda: len(capture.samples()) >= RATE, 2500)
                samples = capture.samples()
                frames = [block[0] for block in capture.blocks]
                assert frames[0] == 0 and capture.underruns == 0
                at = capture.frame_at(switch)
                assert click_report(samples, RATE, [at])[0]['ratio'] <= 1.
                np.testing.assert_array_equal(samples[2*RATE//5:9*RATE//20], .375)
                np.testing.assert_array_equal(samples[-RATE//10:], .125)
                np.testing.assert_array_equal(render(w, 1.55, 500), .125)
                _, soloed = clip_paint(w, 1)
                assert soloed.fills[0][1].alpha() < normal.fills[0][1].alpha()
                assert 'S' in clip_paint(w, 0)[1].text
                dim_scene = record_paint(view, view.paint_static)

                def scene_alpha(log):
                    return next(color.alpha() for box, color in log.fills
                                if box.top() == view.metrics.ruler_height + 3
                                and box.left() == view.x_of(0.))

                assert scene_alpha(dim_scene) < scene_alpha(normal_scene)
                w.project_path = root / 'Solo.project.json'
                assert w.save_project()
                saved = read_project(w.project_path)
                assert saved.audio_clips == clips and not any(c.muted for c in saved.clips)
                view.build_audio_menu(0).solo.trigger()
                assert not w.audio_solos
            finally:
                w.stop_song()
finish()
