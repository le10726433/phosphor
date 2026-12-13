# phosphor architecture

A map of how the app is put together, drawn from the code at `main` a011550 (0.93.19-dev), updated for EF2 and EF3 (0.93.23-dev), HF2 and HF4 (0.93.26-dev) RX1 (0.93.27-dev), RX2 (0.93.29-dev), AN3
(0.93.33-dev), FQ1 (0.93.34-dev) and HL1a (0.93.35-dev, scene version 36, project version 13). It is for reading, not for rules.

Every diagram is Mermaid, so GitHub draws it. Each one has a short paragraph saying what it
shows and where it simplifies. The import graphs on [imports.md](imports.md) are generated
from the source by `tools/architecture_graph.py`; everything else is written by hand from the
code, and the [phosphor-architecture skill](../../../.claude/skills/phosphor-architecture/SKILL.md)
says how to keep both current.

| Page | Diagrams |
|---|---|
| This page | [Overview](#overview): packages, entry points, tests and tools · [Runtime threads](#runtime-threads): what runs where and what crosses between threads |
| [signal-path.md](signal-path.md) | Scene → scene plan → samples · Composer `render_song` · audio tracks and effects · display path · video export |
| [data-model.md](data-model.md) | `Settings`/`Shape` and their parts · `Project`/`Clip`/tracks · automation lanes · parked data · files and versions |
| [editor.md](editor.md) | The main `Window` and its panels · the view hosts (stage, monitor, 3D Lab Bench, builder) · tool windows and dialogs · optional packs (path tracer, AI pack) |
| [imports.md](imports.md) | Generated: the package graph, one module graph per package, and every cross-package import |

## Overview

phosphor turns a scene (3D objects, equations, drawings, traced video) into a stereo signal
whose left channel is X and right channel is Y, so an oscilloscope in X/Y mode draws the scene
and the same samples are the music. The diagram shows the six code packages under `phosphor/`,
the two entry points, and the folders around them. Arrows point from the importer to what it
imports, and their weight says how much: thick arrows are the main dependencies; dotted ones are
a few imports (often of constants) or lazy imports inside functions. The counts are on
[imports.md](imports.md).

```mermaid
flowchart TB
    subgraph entry["Entry points"]
        app["app.py<br/>source checkout"]
        packaged["tools/packaged_entry.py<br/>PyInstaller app"]
    end

    subgraph phosphor["phosphor/ (the package; __init__ adds .audio-deps and .qt-deps to sys.path)"]
        editor["<b>editor</b><br/>Qt widgets: the main Window, Composer,<br/>panels, builder, Video Tracer, 3D Lab Bench,<br/>scene state, undo history"]
        display["<b>display</b><br/>GpuScope and PhosphorLayer (Qt Quick),<br/>phosphor model, themes, sweep,<br/>offscreen video renderer"]
        audio["<b>audio</b><br/>AudioPreview playback thread,<br/>output devices, Live MIDI, system capture,<br/>score sources"]
        engine["<b>engine</b> (no Qt)<br/>shapes, transforms, scene plan,<br/>Composer songs, audio clips and effects,<br/>models, video trace, exports"]
        storage["<b>storage</b> (no Qt)<br/>scene and project files, preferences,<br/>autosave, paths, presets, WAV writer"]
        raytrace["<b>raytrace</b> (optional)<br/>wgpu path tracer for the 3D Lab Bench"]
        assets[("assets/<br/>shaders (.qsb), fonts, logos,<br/>examples, MIDI scores, textures,<br/>AI licence")]
    end

    app -->|"crash_log.start(), then qt_app.main()"| editor
    packaged -->|"crash_log.start(), then qt_app.main()"| editor
    packaged -.->|"--trace-bake-worker: trace_bake.worker_main"| engine

    editor ==> engine
    editor ==> display
    editor ==> storage
    editor --> audio
    editor -.->|"only when the path tracer is turned on"| raytrace
    audio ==>|"render, render_song"| engine
    engine -.->|"score and synth constants"| audio
    storage ==>|"serializes engine types"| engine
    engine -.->|"WAV writer, clipboard documents"| storage
    storage -.->|"Qt-free layout and shortcut tables"| editor
    storage -.->|"palettes, phosphor presets"| display
    display -.-> engine
    raytrace -.->|"desk geometry"| editor
    display -.-> assets
    audio -.-> assets

    subgraph around["Around the package (all under oscilloscope_music/)"]
        tests_unit["tests/unit<br/>157 test modules;<br/>tools/check_core.py runs the Qt-free ones"]
        tests_smoke["tests/smoke<br/>68 smokes, each in a fresh process<br/>(tools/run_smokes.py)"]
        tools["tools/<br/>21 scripts: checks, benchmarks, builds,<br/>golden audio, screenshots, this graph"]
        native["native/macos_capture<br/>Core Audio tap helper (Objective-C)"]
        docs["docs/ (manual, perf, history, this page)<br/>planning/ (plans, decisions, board)"]
    end
    tests_unit -.-> phosphor
    tests_smoke -.-> phosphor
    tools -.-> phosphor
    audio -.->|"runs as a subprocess on macOS"| native
```

**What the arrows don't say.** The packages are not strict layers. The real rule is narrower:
`engine`, `storage` and `audio` never import Qt, so they run in tests, tools and the bake child
process without PySide6 (`tools/check_core.py` blocks PySide6 to prove it, and
`test_architecture_graph` checks `engine`). The back edges are small and deliberate:

- `engine` reads constants from `audio.score_source` and `audio.midi_synth` (source names,
  note decay, steal fade), and `audio.live_midi` helpers for MIDI import.
- `engine.signal_engine` and `engine.composition` write WAV through `storage.audio_writer`;
  `engine.clipboard` reuses the scene and project document code in `storage`.
- `storage.app_files` validates preferences against Qt-free tables in `editor` (`layout_metrics`,
  `wheel_mapping`, `scroll_mapping`) and `storage.shortcut_bindings` reads `editor.shortcuts`,
  whose Qt import is deferred.
- `raytrace.scene_builder` reads the 3D Lab Bench geometry from `editor.desk3d*`, so the path
  tracer draws the same bench.

**Simplified:** `assets/` is a folder, not a package; modules reach it through
`storage.app_paths.ASSETS_DIR`. Per-user data goes to `USER_DIR` (`.user/` beside `app.py` in a
checkout, the OS application-support folder in a packaged app).

## Runtime threads

The app runs on one GUI thread that also renders the GPU view, one audio thread while sound
plays, and a set of short-lived workers. The diagram shows each thread or process and what
crosses between them. The rule that shapes all of it: the GUI thread and the audio thread share
Python's GIL, so the GUI thread keeps each frame's work bounded and yields to the audio thread
when the device buffer runs low.

```mermaid
flowchart LR
    subgraph gui["GUI thread (Qt event loop)"]
        window["Window<br/>(editor/qt_app.py)"]
        timers["housekeeping timer 16 ms;<br/>display_frame on vsync<br/>or the 60 Hz deadline timer"]
        rhi["Qt Quick scene graph and RHI<br/>QSG_RENDER_LOOP=basic:<br/>renders on this thread<br/>D3D11 on Windows, Metal on macOS"]
        window --- timers
        timers -->|"scope.signal, phosphor deposit,<br/>uniforms"| rhi
    end

    subgraph audiothread["Audio thread (audio/audio_preview.py)"]
        preview["AudioPreview._run<br/>(blocking stream, 10 ms blocks)<br/>or _callback on PortAudio's thread<br/>(Live MIDI only: Core Audio<br/>or exclusive WASAPI)"]
        device[("sounddevice /<br/>PortAudio stream")]
        preview -->|"write(block)"| device
    end

    window -->|"parameters = (Settings, mode)<br/>composer = (Project, start second)<br/>set_cycle(samples), start_preview()<br/>whole frozen objects, swapped by one assignment"| preview
    window -->|"stop_event, _reopen, _cycle_stop<br/>(threading.Event)"| preview
    preview -->|"playback history (PlaybackHistory),<br/>last blocks deque, frames, underruns"| window
    preview -->|"track_peaks under _peak_lock;<br/>output_peak"| window
    window -->|"buffered_seconds() low:<br/>defer_for_audio delays the frame 2 ms"| preview

    subgraph workers["Daemon worker threads"]
        decode["audio-decode<br/>(engine/audio_clips.py)"]
        noise["noise-loops<br/>(engine/noise_loops.py)"]
        jit["recurrence-jit, mesh-simplify-jit<br/>(Numba compiles)"]
        autosave["phosphor-autosave<br/>(storage/autosave.py RecoveryWriter,<br/>paced compact JSON)"]
        misc["one-off workers: WAV export, device lists,<br/>model import preview, browser search,<br/>trace session workers, AI download and Smart track,<br/>video-export preparation and pipe"]
    end

    preview -->|"decoded(..., wait=False):<br/>missing media is silent, decode queued"| decode
    preview -->|"realtime: a missing Wobble loop<br/>is skipped and requested"| noise
    window -->|"submit(frozen Project or Settings snapshot)"| autosave
    autosave -->|"autosave_report Signal<br/>(queued to the GUI thread)"| window
    misc -->|"Window.jobs queue,<br/>polled in housekeeping"| window

    subgraph procs["Child processes"]
        bake["trace bake worker<br/>(engine/trace_bake.py,<br/>low priority, framed pickle pipe)"]
        ffmpeg["ffmpeg: video decode, encode, mux,<br/>trace audio extraction"]
        tap["macOS Core Audio tap helper"]
    end
    misc -->|"BakeJob over stdin"| bake
    bake -->|"progress, then done(VideoTrace) or error"| misc
    misc --> ffmpeg
    capture["system-audio capture thread<br/>(audio/system_audio.py)"]
    tap -->|"captured samples over a pipe<br/>(memory only)"| capture
    capture -->|"capture.samples(40 ms),<br/>display only"| window
```

How to read it, and what it leaves out:

- **GUI → audio.** The Window never mutates what the audio thread reads. It builds a new
  frozen `Settings` (or `(Project, start)` pair) with `dataclasses.replace` and assigns it in one
  statement; the setters publish under `AudioPreview._state_lock`, and the audio thread takes one
  snapshot of `(parameters, composer)` per block (HF2). The audio thread compares it with what the
  previous block played (`switch_sweep.signature` / `project_signature`) and crossfades a mute, solo,
  bypass or effect-power change over the switch sweep.
- **Audio → GUI.** Each block is published to `PlaybackHistory`, and `display_frame` reads the
  newest 40 ms (`playback_snapshot`) for the scope. Track meters go through a lock; everything
  else is a single attribute read.
- **The GIL notes** (AGENTS.md): keep per-frame work bounded and never scan a score per frame
  (cache on the frozen object, as `Project.end_beats` does); keep `defer_for_audio` and the
  1 ms Windows timer (`audio/timer_resolution.py`, while a stream is open); never decode audio or
  build dense models on the GUI or audio thread (`wait=False` / `wait_media=False` there,
  `run_with_progress` for relink and import); `settle_garbage()` runs before audio starts. The
  autosave worker writes in ~1 ms slices with short naps (`app_files.Pacer`, HF4) and encodes notes,
  clips and objects as it builds them, so it neither holds the GIL for long nor fills the garbage
  collector's oldest generation (a full collection stalls every thread). The
  Window also pre-plans dense routes in `output_settings` so the audio thread's first block of a
  big import hits the cache.
- **Live MIDI**: the rtmidi input callback runs on its own thread and only puts messages on
  `LiveMidi.commands`; the synth state belongs to the audio thread. System-audio capture has
  its own input thread (`audio/system_audio.py`) whose samples the display reads; it is never
  played or exported.
- **Rendering**: `editor/qt_platform.configure_graphics` sets `QSG_RENDER_LOOP=basic`, so the
  scene graph renders on the GUI thread on both platforms (Python scene-graph callbacks must
  stay there). The main stage and the monitor window each have their own `QQuickWindow`; the 3D
  Lab Bench's CRT is an offscreen item inside the bench's window; `Window.host` is the active
  one. The shape builder's preview is fed separately while building.
- **Simplified:** the box of one-off workers stands for about ten `threading.Thread` uses that
  each report back through `Window.jobs`, a Qt signal or their own polled queue (the Video
  Tracer and the batch rebake window poll theirs with a `QTimer`). The path tracer's wgpu device
  is drawn on [editor.md](editor.md).
