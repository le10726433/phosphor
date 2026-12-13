"""Native 3D Lab Bench profile, case by case.

Opens the real editor window with the app's native graphics setup (D3D11 on Windows, Metal
on macOS, 4x MSAA), shows the 3D Lab Bench, and records the bench's own profile -- one JSON
line per second -- for each case below. Every case runs in its own child process, so a
crash, a hang or a lost window cannot take the whole run down.

Cases (see build_cases()):
- all_on: every rendering switch on, Dark Ambient lighting, Desk camera, music playing;
- off:<switch>, one for every name in phosphor.editor.desk3d.BENCH_SWITCH_NAMES: a single
  rendering switch off (off:dof uses the Scope camera, because depth of field only runs
  outside the Desk camera; its comparison is scope_camera);
- lights_on (Bright Fluorescent) and lights_off (Completely Dark);
- no_music: nothing playing;
- scope_camera and controls_camera.
- scale1_lights_on, scale15_lights_on, scale15_all_on: Ultra effects at a forced render scale
  (PHOSPHOR_BENCH_SCALE; the BS2 Mac cases);
- high, medium, low (Dark Ambient), their _lights_on variants and high_scope: the tiers as
  shipped (BS2). Every other case runs at Ultra, where every effect is on.

The app's existing measuring feature is switched on per child through the environment:
- PHOSPHOR_BENCH_PROFILE=1 turns profiling on;
- PHOSPHOR_BENCH_PROFILE_FILE=<path> is where the JSON lines are appended;
- PHOSPHOR_BENCH_OFF=name,name turns rendering switches off.

Results are native evidence only when run natively: keep the window visible, unminimized
and on one screen, and the machine otherwise idle. Never run with
QT_QPA_PLATFORM=offscreen -- that measures a software rasterizer, not the GPU path.

    python tools/bench_profile.py                       # every case, 20 s each
    python tools/bench_profile.py --only all_on,off:ssao --seconds 10
    python tools/bench_profile.py --list
    python tools/bench_profile.py --json docs/perf/bs1-windows.json
"""
import atexit
import os
import tempfile

# Must precede _path, which imports phosphor and resolves storage paths.
_user = tempfile.TemporaryDirectory(prefix='phosphor-bench-user-')
os.environ['PHOSPHOR_USER_DIR'] = _user.name
atexit.register(_user.cleanup)
import _path  # noqa: E402,F401

import argparse
from dataclasses import replace
import json
from pathlib import Path
import platform
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
from phosphor.engine.transforms import Param

ROOT = Path(__file__).resolve().parents[1]


def build_cases():
    """The ordered cases: everything on, one switch off each, then lighting, audio, camera, then
    the quality tiers and forced render scales (BS2).

    The BS1 cases run at Ultra, where every effect is on, so each off: case still isolates one
    feature; since BS2 the default tier (High) cuts effects on the Mac."""
    from phosphor.editor.desk3d import BENCH_SWITCH_NAMES
    ultra = 'Ultra'
    cases = [dict(name='all_on', off=(), lighting=1, camera=0, music=True, quality=ultra,
                  note='Ultra, every rendering switch on, Dark Ambient, Desk camera, music playing')]
    for name in BENCH_SWITCH_NAMES:
        scope = name == 'dof'
        overhead = name in ('csm', 'minor_shadows')  # Measured under the overhead light.
        if scope:
            note = ('dof off; the Scope camera, because depth of field only runs outside Desk '
                    '(compare with scope_camera)')
        elif overhead:
            note = f'{name} off, Bright Fluorescent (compare with lights_on)'
        else:
            note = f'{name} off'
        cases.append(dict(name=f'off:{name}', off=(name,), lighting=0 if overhead else 1,
                          camera=1 if scope else 0, music=True, quality=ultra, note=note))
    cases.append(dict(name='lights_on', off=(), lighting=0, camera=0, music=True, quality=ultra,
                      note='Bright Fluorescent lighting'))
    cases.append(dict(name='lights_off', off=(), lighting=2, camera=0, music=True, quality=ultra,
                      note='Completely Dark lighting'))
    cases.append(dict(name='no_music', off=(), lighting=1, camera=0, music=False, quality=ultra,
                      note='music stopped'))
    cases.append(dict(name='scope_camera', off=(), lighting=1, camera=1, music=True, quality=ultra,
                      note='Scope camera'))
    cases.append(dict(name='controls_camera', off=(), lighting=1, camera=2, music=True, quality=ultra,
                      note='Controls camera'))
    for name, scale, lighting, note in (
            ('scale1_lights_on', 1.0, 0, 'Bright Fluorescent'),
            ('scale15_lights_on', 1.5, 0, 'Bright Fluorescent'),
            ('scale15_all_on', 1.5, 1, 'Dark Ambient')):
        cases.append(dict(name=name, off=(), lighting=lighting, camera=0, music=True, quality=ultra,
                          scale=scale, note=f'Ultra effects at render scale {scale:g}x, {note} (BS2 Mac case)'))
    for quality in ('High', 'Medium', 'Low'):
        key = quality.lower()
        cases.append(dict(name=key, off=(), lighting=1, camera=0, music=True, quality=quality,
                          note=f'{quality}, Dark Ambient, Desk camera'))
        cases.append(dict(name=f'{key}_lights_on', off=(), lighting=0, camera=0, music=True,
                          quality=quality, note=f'{quality}, Bright Fluorescent'))
    cases.append(dict(name='high_scope', off=(), lighting=1, camera=1, music=True, quality='High',
                      note='High, Scope camera'))
    return cases


def _parse(line):
    """A profile line as a dict; raw JSON strings are parsed, malformed lines are skipped."""
    if isinstance(line, dict):
        return line
    try:
        value = json.loads(line)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def summarize(lines, warm, seconds):
    """One case's numbers from its profile lines (see the module docstring for the keys)."""
    timed = []
    for line in lines:
        row = _parse(line)
        if row is None:
            continue
        t = row.get('t')
        if isinstance(t, (int, float)):
            timed.append((float(t), row))
    # Lines written before the child restarted the profiler (t drops back) are setup, not data.
    for k in range(len(timed) - 1, 0, -1):
        if timed[k][0] < timed[k - 1][0]:
            timed = timed[k:]
            break
    # A line at t covers the second before it: keep the lines that cover time after the warm-up.
    kept = [row for t, row in timed if warm + .5 < t <= warm + seconds + .5]
    if not kept:
        return {'error': 'no profile lines'}
    intervals = np.array([value for row in kept for value in (row.get('intervals_ms') or ())], dtype=float)
    if intervals.size:
        mean = float(intervals.mean())
        fps = 1000. / mean if mean > 0 else None
        median_ms = float(np.median(intervals))
        p99_ms = float(np.percentile(intervals, 99))
        max_ms = float(intervals.max())
    else:
        fps = median_ms = p99_ms = max_ms = None

    def median_of(key):
        values = [float(row[key]) for row in kept if row.get(key) is not None]
        return float(np.median(values)) if values else None

    def max_of(key):
        values = [row[key] for row in kept if row.get(key) is not None]
        return int(max(values)) if values else None

    def per_call(key):
        total = sum(float((row.get(key) or {}).get('total', 0.)) for row in kept)
        count = sum(int((row.get(key) or {}).get('count', 0)) for row in kept)
        return total / count if count else 0.

    before = [row for t, row in timed if t <= warm + .5]
    last_underruns = kept[-1].get('underruns')
    base_underruns = (before[-1] if before else kept[0]).get('underruns')
    underruns = None
    if isinstance(last_underruns, (int, float)) and isinstance(base_underruns, (int, float)):
        underruns = int(last_underruns - base_underruns)

    last = kept[-1]
    return dict(
        frames=int(intervals.size), fps=fps, median_ms=median_ms, p99_ms=p99_ms, max_ms=max_ms,
        render_ms=median_of('render_ms'), prepare_ms=median_of('prepare_ms'), sync_ms=median_of('sync_ms'),
        draw_calls=max_of('draw_calls'), render_passes=max_of('render_passes'),
        physics_ms_per_tick=per_call('physics_ms'), crt_light_ms_per_call=per_call('crt_light_ms'),
        underruns=underruns, window=last.get('window'), dpr=last.get('dpr'),
        render_scale=last.get('render_scale'), texture_tier=last.get('texture_tier'),
        camera=last.get('camera'), lighting=last.get('lighting'), playing=last.get('playing'),
        quality=last.get('quality'), off=last.get('off'))


def _fmt(value, spec):
    return '' if value is None else format(value, spec)


COLUMNS = (
    ('case', 20, '<'), ('fps', 7, '>'), ('median', 8, '>'), ('p99', 8, '>'), ('max', 8, '>'),
    ('render', 8, '>'), ('draws', 6, '>'), ('passes', 7, '>'), ('phys ms', 9, '>'),
    ('light ms', 9, '>'), ('underruns', 10, '>'), ('vs base', 8, '>'),
)


def _row(cells):
    return '  '.join(f'{text:{align}{width}}' for text, (_, width, align) in zip(cells, COLUMNS))


def baseline_name(name, results):
    """The case to compare against: all_on, or the matching no-switch case for an off: case."""
    if name == 'all_on':
        return None
    summary = results.get(name) or {}
    if not name.startswith('off:'):
        return 'all_on'
    # off:retina changes the render scale itself: its baseline is the case at the native scale.
    native = name == 'off:retina'
    key = (summary.get('lighting'), summary.get('camera'), summary.get('playing'),
           summary.get('quality'), summary.get('dpr') if native else summary.get('render_scale'))
    for other, value in results.items():
        value = value or {}
        if other == name or value.get('error') or value.get('off'):
            continue
        if (value.get('lighting'), value.get('camera'), value.get('playing'),
                value.get('quality'), value.get('render_scale')) == key:
            return other
    return None


def format_table(results):
    """The fixed-width table, one row per case, with the median change against its baseline."""
    lines = [_row([name for name, _, _ in COLUMNS])]
    for name, summary in results.items():
        summary = summary or {}
        if summary.get('error'):
            lines.append(_row([name, 'error'] + [''] * (len(COLUMNS) - 2)))
            continue
        base = baseline_name(name, results)
        delta = ''
        if base is not None and base != name:
            other = results.get(base) or {}
            if not other.get('error') and other.get('median_ms') is not None and summary.get('median_ms') is not None:
                delta = f'{summary["median_ms"] - other["median_ms"]:+.1f}'
        lines.append(_row([
            name,
            _fmt(summary.get('fps'), '.1f'),
            _fmt(summary.get('median_ms'), '.1f'),
            _fmt(summary.get('p99_ms'), '.1f'),
            _fmt(summary.get('max_ms'), '.1f'),
            _fmt(summary.get('render_ms'), '.2f'),
            _fmt(summary.get('draw_calls'), 'd'),
            _fmt(summary.get('render_passes'), 'd'),
            _fmt(summary.get('physics_ms_per_tick'), '.3f'),
            _fmt(summary.get('crt_light_ms_per_call'), '.3f'),
            _fmt(summary.get('underruns'), 'd'),
            delta]))
    return '\n'.join(lines)


def run_child(args, case):
    """Runs one case in this process; returns a process exit code."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication
    from phosphor.editor import qt_app as q
    from tests.unit.golden_scenes import scene

    def loop(seconds):
        """A local QEventLoop, never app.exec(): quitting would release the editor's views."""
        loop = QEventLoop(); timer = QTimer(); timer.setSingleShot(True)
        timer.timeout.connect(loop.quit); timer.start(round(seconds * 1000))
        try: loop.exec()
        finally: timer.stop()

    q.configure_graphics()  # The order main() uses.
    surface = QSurfaceFormat(); surface.setSamples(4); QSurfaceFormat.setDefaultFormat(surface)
    app = QApplication.instance() or QApplication(sys.argv[:1]); app.setQuitOnLastWindowClosed(False)
    q.prepare_app_fonts()
    w = q.Window(SimpleNamespace(scene=None, ready_file=None, workspace=q.SANDBOX))
    try:
        if args.maximized: w.showMaximized()
        else:
            w.resize(*args.size); w.show()
        w.raise_(); w.activateWindow()
        loop(1.)
        w.backend_info()
        print(f'backend={w.backend}', flush=True)
        w.scene.settings = replace(w.scene.settings, shapes=scene('cube').shapes,
                                   drive='frequency', frequency=Param(55.))
        w.sync()
        if case.get('quality'):
            w.apply_preferences(dict(w.preferences, graphics_quality=case['quality']))
        w.set_desk3d(True)
        if not w.desk3d or w.desk3d_host is None:
            print('the 3D Lab Bench did not open', file=sys.stderr)
            return 2
        ctrl = w.desk3d_host.controller
        ctrl.setLightingMode(case['lighting'])
        ctrl.setCameraPreset(case['camera'])
        if case['music']:
            w.play(); loop(.5)
            if not w.audio.running:
                print(f'audio did not start: {w.audio.error}', file=sys.stderr)
                return 3
        q.settle_garbage()
        # The bench's first frames load shaders and textures and can block the GUI thread for
        # seconds. Wait until frames flow (the last second has 3+ frames and no gap over 250 ms,
        # so a slow bench still counts; at most 60 s), then restart the profiler so its clock,
        # and the warm-up, start from a running bench.
        import time
        host = w.desk3d_host
        swaps = []
        def swapped(): swaps.append(time.perf_counter())
        host.view.frameSwapped.connect(swapped)
        try:
            deadline = time.perf_counter() + 60.
            while time.perf_counter() < deadline:
                loop(.25)
                now = time.perf_counter()
                recent = [stamp for stamp in swaps if stamp > now - 1.]
                gaps = np.diff([now - 1.] + recent + [now]) if recent else [1.]
                if len(recent) >= 3 and max(gaps) < .25: break
            else:
                print('the bench never rendered steadily (3 frames a second, no 250 ms gap)', file=sys.stderr)
                return 5
        finally:
            host.view.frameSwapped.disconnect(swapped)
        if host.profiler is None:
            print('profiling is off: PHOSPHOR_BENCH_PROFILE=1 is required', file=sys.stderr)
            return 6
        host.profiler.stop(); host.profiler.start()
        loop(args.warm + args.seconds + 1.2)
    finally:
        w.shutdown_audio(); w.timer.stop(); w.release_views(); w.force_close = True
        w.close(); app.processEvents()
    return 0


def _tail(text):
    return (text or '')[-2000:]


def run_case(command, env, profile, args):
    """Runs one child and summarizes its profile; a failure becomes an error summary."""
    timeout = args.seconds + args.warm + 90
    try:
        proc = subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired as error:
        return {'error': f'timeout after {timeout:.0f}s', 'stderr': _tail(getattr(error, 'stderr', None))}
    if proc.returncode:
        return {'error': f'exit {proc.returncode}', 'stderr': _tail(proc.stderr)}
    try:
        text = profile.read_text(encoding='utf-8')
    except OSError as error:
        return {'error': f'no profile file ({error})', 'stderr': _tail(proc.stderr)}
    return summarize(text.splitlines(), args.warm, args.seconds)


def result_line(name, summary):
    if summary.get('error'):
        tail = (summary.get('stderr') or '').strip().splitlines()
        detail = f' ({tail[-1][:160]})' if tail else ''
        return f'{name}: error: {summary["error"]}{detail}'
    parts = [f'fps={_fmt(summary.get("fps"), ".1f")}',
             f'median={_fmt(summary.get("median_ms"), ".1f")}ms',
             f'p99={_fmt(summary.get("p99_ms"), ".1f")}ms',
             f'max={_fmt(summary.get("max_ms"), ".1f")}ms',
             f'render={_fmt(summary.get("render_ms"), ".2f")}ms',
             f'draws={_fmt(summary.get("draw_calls"), "d")}',
             f'underruns={_fmt(summary.get("underruns"), "d")}',
             f'window={"x".join(str(v) for v in summary.get("window") or ())}',
             f'dpr={summary.get("dpr")}', f'scale={summary.get("render_scale")}',
             f'tier={summary.get("texture_tier")}',
             f'quality={summary.get("quality")}']
    return f'{name}: ' + '  '.join(parts)


def header(app, seconds):
    from PySide6.QtGui import QGuiApplication
    from phosphor.storage.build_info import VERSION
    import PySide6
    try: commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], capture_output=True, text=True,
                                 cwd=Path(__file__).parent).stdout.strip()
    except OSError: commit = None
    screen = QGuiApplication.primaryScreen()
    return dict(version=VERSION, commit=commit, platform=platform.platform(), machine=platform.machine(),
                processor=platform.processor(), cpu_count=os.cpu_count(), python=platform.python_version(),
                numpy=np.__version__, pyside6=PySide6.__version__, seconds=seconds,
                screen=dict(size=[screen.size().width(), screen.size().height()], dpr=screen.devicePixelRatio(),
                            refresh_hz=screen.refreshRate(), count=len(QGuiApplication.screens())))


def context_line(info):
    screen = info.get('screen') or {}
    size = screen.get('size') or [None, None]
    return '  '.join([f'version={info.get("version")}', f'platform={info.get("platform")}',
                      f'screen={size[0]}x{size[1]}', f'dpr={screen.get("dpr")}',
                      f'refresh_hz={screen.get("refresh_hz")}', f'python={info.get("python")}',
                      f'pyside6={info.get("pyside6")}', f'commit={info.get("commit")}',
                      f'seconds={info.get("seconds")}'])


def run_parent(args, cases, names):
    by_name = {case['name']: case for case in cases}
    results = {}
    with tempfile.TemporaryDirectory(prefix='phosphor-bench-profile-') as folder:
        if not args.no_warmup:
            # The first process to open the bench compiles shaders and loads textures from cold
            # caches; one short unmeasured run keeps that cost out of the first measured case.
            env = dict(os.environ, PHOSPHOR_BENCH_PROFILE='1',
                       PHOSPHOR_BENCH_PROFILE_FILE=str(Path(folder) / 'warmup.jsonl'))
            env.pop('PHOSPHOR_BENCH_OFF', None)
            env.pop('PHOSPHOR_BENCH_SCALE', None)
            command = [sys.executable, str(Path(__file__).resolve()), '--child', '--case', 'all_on',
                       '--seconds', '2', '--warm', '1', '--size', str(args.size[0]), str(args.size[1])]
            warm = run_case(command, env, Path(folder) / 'warmup.jsonl', SimpleNamespace(seconds=2., warm=1.))
            print('warm-up: ' + ('done' if not warm.get('error') else 'error: ' + warm['error']), flush=True)
        for name in names:
            case = by_name[name]
            profile = Path(folder) / (name.replace(':', '_') + '.jsonl')
            env = dict(os.environ)
            env.pop('PHOSPHOR_BENCH_OFF', None)  # Never inherit a previous switch set.
            env.pop('PHOSPHOR_BENCH_SCALE', None)
            env['PHOSPHOR_BENCH_PROFILE'] = '1'
            env['PHOSPHOR_BENCH_PROFILE_FILE'] = str(profile)
            if case['off']:
                env['PHOSPHOR_BENCH_OFF'] = ','.join(case['off'])
            if case.get('scale') is not None:
                env['PHOSPHOR_BENCH_SCALE'] = str(case['scale'])
            command = [sys.executable, str(Path(__file__).resolve()), '--child', '--case', name,
                       '--seconds', str(args.seconds), '--warm', str(args.warm),
                       '--size', str(args.size[0]), str(args.size[1])]
            if args.maximized:
                command.append('--maximized')
            results[name] = run_case(command, env, profile, args)
            print(result_line(name, results[name]), flush=True)
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    info = header(app, args.seconds)
    print(context_line(info), flush=True)
    print(format_table(results), flush=True)
    if args.json:
        payload = {'header': info,
                   'cases': {name: dict(by_name[name], **results[name]) for name in names}}
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(payload, indent=1) + '\n', encoding='utf-8')
    return 1 if any((summary or {}).get('error') for summary in results.values()) else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--only', help='comma list of case names (default: every case)')
    parser.add_argument('--list', action='store_true', help='print the cases and exit')
    parser.add_argument('--seconds', type=float, default=20., help='seconds measured per case')
    parser.add_argument('--warm', type=float, default=3., help='seconds before each case is measured')
    parser.add_argument('--size', type=int, nargs=2, default=(1400, 900), metavar=('W', 'H'))
    parser.add_argument('--maximized', action='store_true', help='show the window maximized')
    parser.add_argument('--no-warmup', action='store_true', help='skip the unmeasured warm-up run')
    parser.add_argument('--json', type=Path, help='write the header and summaries here')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--case', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try: sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except AttributeError: pass
    cases = build_cases()
    by_name = {case['name']: case for case in cases}
    if args.list:
        for case in cases:
            print(f'{case["name"]:<20} {case["note"]}', flush=True)
        return 0
    if args.child:
        case = by_name.get(args.case)
        if case is None:
            print(f'unknown case: {args.case}', file=sys.stderr)
            return 4
        return run_child(args, case)
    names = args.only.split(',') if args.only else [case['name'] for case in cases]
    unknown = [name for name in names if name not in by_name]
    if unknown:
        parser.error('Unknown cases: ' + ', '.join(unknown))
    return run_parent(args, cases, names)


if __name__ == '__main__':
    sys.exit(main())
