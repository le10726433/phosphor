# Signal path and display path

How a scene becomes samples, how a Composer song becomes samples, and how samples become the
picture on screen or in an exported video. Part of the [architecture map](README.md). All of the
signal path is in `phosphor/engine` and runs without Qt; the display path is `phosphor/display`
driven from `editor/qt_app.py`.

## 1. A scene becomes samples (Sandbox)

`signal_engine.render(times, settings)` is the one entry point the audio thread, the stopped
display and WAV export share. A **source** (a scale, a MIDI file melody, the Composer's notes, or a Frequency drive's
`frequency_drive.FrequencySource`) gives every sample a phase; the **scene plan** for the sample's pose frame says
where along the scene's closed path that phase lands. One phase cycle is one trip around every
object, including the visible travel between them, because stereo X/Y has no blanking.

```mermaid
flowchart TB
    settings["Settings (frozen scene snapshot)<br/>+ machine preferences from Window.output_settings:<br/>output rate, route mode, corner dwell,<br/>shape redraw, switch sweep, tempo"]
    validate["validate_once(settings)<br/>(cached by identity)"]
    source["source_components(times)<br/>Notes: scale / MIDI file score<br/>Frequency: FrequencySource (closed-form phase<br/>from cached per-frame prefix sums)<br/>→ music, phase, envelope"]
    frames["shape_audio: samples grouped by pose frame<br/>frame = floor(t × drawing_hz), 60 Hz by default"]

    subgraph plan["scene_plan(frame, ...) — @plan_cache: 256 entries, 32 MiB of arrays"]
        posed["posed_shapes: live automation lanes,<br/>On/Off lanes, motion guides<br/>(guides are not drawn)"]
        per["per object, skipped when muted, Off or Trace 0:<br/>variable_values (T5) → pointify_params →<br/>path_window (Start, Trace)"]
        geometry["geometry by type: shape_geometry / shape_connectors<br/>solids, text, custom drawing, 3D model, video trace,<br/>equations, recurrence, Matrix rain, animated solids"]
        route["route minimizing (route mode ≠ Off):<br/>planned_route → route_plan.plan_route"]
        stack["transform stack (object_stack):<br/>topology steps → apply_topology_stack<br/>(Subdivide, Gridify, Radial array, Kaleidoscope, Echo, Fourier)<br/>others → apply_stack (then the final pose);<br/>both track the object frame (origin, axes)<br/>for Axes › Object steps and placement"]
        hide["hidden lines (HL1a, objects with Hide and surfaces):<br/>occluder posed through the same steps → occlusion.visibility<br/>(Numba depth buffer, cached) → split points per edge;<br/>all-hidden objects drop out"]
        travel["scene_path.plan_scene: join the parts<br/>with travel (No changes / Faster travel);<br/>splits expanded, hidden steps flagged"]
        out["plan = (local points, centres, cumulative length,<br/>exact equation data, noise data, Pointify spans,<br/>hidden steps: zero time, or None)"]
        posed --> per --> geometry
        geometry -.-> route
        scenestack["scene stack (Settings.scene_stack, RX2):<br/>one batched apply_scene_stack per pose frame<br/>on world points with depth and the part centres"]
        geometry --> stack --> scenestack --> hide --> travel --> out
    end

    beam["_beam: phase × total length → segment and fraction<br/>corner dwell, Pointify, exact equations per sample,<br/>noise loops (noise_loops.sample_noise)"]
    sweep["_swept_beam: inside a switch sweep, blend the<br/>two key plans (switch_sweep.key_state)"]
    mix["drawing × envelope + centre;<br/>output = drawing_gain × ((1 − music_gain) × drawing + music_gain × music)"]
    select["select_signal(mode): mixed / drawing / music"]

    settings --> validate --> source --> frames
    frames -->|"scene_plan(frame, ...)"| plan
    out --> beam
    out --> sweep
    beam --> mix
    sweep --> mix
    source -->|"music, envelope"| mix
    mix --> select
    select --> sinks["audio thread · stopped display (40 ms) ·<br/>export_wav (1 s chunks) · cycle audition"]
```

Notes and simplifications:

- **Hidden lines (HL1a).** For an object with Hide (`hidden_lines.hides`: a solid with faces or a
  model with an occluder), `_scene_plan` keeps z, poses the occluder with the route (s = 0;
  `apply_topology_stack(extra=…)` threads and copies it), runs it through the scene stack, and calls
  `occlusion.visibility` (a CPU depth buffer: Numba `njit(nogil=True)` with an identical NumPy
  fallback, compiled before audio starts, with its own 64-entry cache). Hidden steps keep their
  place on the route but take no time, so the beam jumps them; corner dwell and noise skip them.
  With Hide off nothing of this runs and the plan's last element is None.
- **The plan cache.** `scene_plan` is keyed by the pose frame and the frozen shapes, so every
  audio block in the same 1/60 s, every chord voice and every repeat of the scrubbed frame reuse
  one plan. The bound is entries *and* bytes (audit P5). The cycle inspector calls
  `inspect_plan`, which runs the same body (`_scene_plan`) but is never cached, so inspecting
  cannot change what plays (audit D13, I1).
- **Topology steps** change the vertex and edge count (Subdivide, Gridify, Radial array,
  Kaleidoscope, Echo, Fourier). They run in `transforms.apply_topology_stack`, which also does the
  other steps in order; Fourier fits are cached separately (`FOURIER_CACHE_*`). A stack without
  topology steps goes through `posed_object` → `apply_stack`. Both track the object's rigid frame
  (origin and orthonormal axes, `frame_out`): linear steps move the origin, Rotate and Spin turn the
  axes, and non-linear steps or per-point values leave it. Axes › Object steps turn about it, and
  `_final_pose` uses it for Object placement (RX1). With an active scene stack (RX2) the parts keep
  their depth, and one `transforms.apply_scene_stack` call per pose frame turns every part's world
  points and centre (its leading linear steps folded into one affine map); each part's local trace is
  then measured from its moved centre, so envelopes still shrink toward it. `exact_parametric` reruns
  the scene stack per sample. Without scene steps this is today's 2D path. Pointify does not move points: it
  holds the beam on N points of the object's span inside `_beam`.
- **Custom drawings with guides or attachments** (and redraw of several components) take the
  builder path, `builder_motion_parts`, before the stack; equations and recurrences keep their
  formulas, and `exact_parametric` evaluates them at each sample's exact `s`.
- **Off is the exact old path.** Every optional stage above (route mode, corner dwell,
  redraw, sweep, noise, Pointify, lanes) is skipped when it is off, which keeps old scenes
  bit-identical; `tools/golden_audio.py --check` guards it. A static Frequency with no lane takes
  phase = f·t, the former Single tone path.
- **Frequency drive (FQ1):** f is evaluated at pose-frame boundaries (expression × gain lane, clamped
  to 0.01–20,000 Hz) and ramps linearly within a frame; the phase is the exact integral, read from
  per-frame prefix sums built in fixed 1,024-frame chunks (`frequency_drive`, 16 MiB LRU of chunks,
  64 keys), so any block size, seek or rate gives the same phase. The GUI thread prefills the sums
  before playback; the plan cache never keys on the frequency.
- Not drawn: `validate` (runs once per settings object), Live MIDI (`audio/live_midi.py` and
  `midi_synth.py` drive `shape_audio` per voice), and the Numba recurrence kernels.

## 2. A Composer song becomes samples

`composition.render_song(times, project, machine)` renders any set of song seconds as Sandbox
would play each clip, then adds the audio tracks. The audio thread, the stopped Composer display,
the cycle audition and `export_song` all call it.

```mermaid
flowchart TB
    project["Project (frozen): notes, scene clips,<br/>tempo and meter changes, chords, velocity,<br/>audio clips, audio tracks"]
    machine["machine Settings: output rate and<br/>signal preferences"]
    clipat["clip_at(project, beats): which scene clip owns<br/>each sample (−1 in a gap or a muted clip)"]

    subgraph perclip["for each scene clip that owns samples"]
        bake["clip_settings → _baked_settings (lru 32):<br/>bake lane clocks into every Param, Variable and lane,<br/>tempo or BeatClock; machine preferences"]
        fades["muted_edges: sweep out/in next to a muted clip"]
        notes["Notes clip: NoteSource (one line, last note wins)<br/>or ChordSource (up to 8 voices)<br/>prepared scores cached by identity<br/>Frequency clip: FrequencySource (never chords)"]
        render1["render(pose_times, settings, source)"]
        chords["render_chords: shape_parts per voice,<br/>envelope-weighted centres"]
        clipmix["clip lanes: drawing_gain and music_gain lanes,<br/>else select_signal(clip.mode)"]
        bake --> fades --> notes
        notes -->|"chords off, or a Frequency clip"| render1
        notes -->|"chords on"| chords
        render1 --> clipmix
        chords --> clipmix
    end

    subgraph audiotracks["audio tracks: audio_clips.mix_audio_clips"]
        decoded["decoded(path, fingerprint, rate, wait):<br/>decode worker and cache;<br/>wait=False → silent until ready"]
        plain["tracks without processing: clip gain, fades,<br/>gain lane, track gain, summed in place"]
        chain["tracks with processing: track_mix.track_chain_for<br/>windowed: Pan, True phase or Time delay<br/>causal: track effects (filter, saturate, bitcrush,<br/>delay, compressor) → track_chain.process_track<br/>with ChainState across blocks"]
        decoded --> plain
        decoded --> chain
    end

    project --> clipat --> perclip
    machine --> perclip
    clipmix --> sum["output (stereo)"]
    project --> audiotracks
    plain --> sum
    chain --> sum
    sum --> limit["playback: clip to ±1, metronome and count-in clicks,<br/>track and output peaks · export: AudioWriter"]
```

Notes and simplifications:

- **Time.** Scene clips run on the clip's own time (`local_time`, from `time_offset`) or the
  song clock; notes always keep song time and phase. Before a clip's `t = 0` the scene holds its
  first pose (`_HeldPoseSource`). Tempo changes turn every beat clock into a `BeatClock`.
- **Velocity and glide** live in `NoteSource`/`ChordSource`; with chords off and velocity off
  nothing is multiplied by ones (the exact old path).
- **Audio tracks never decode on the realtime path.** Playback passes `wait_media=False`; a clip
  whose media isn't decoded yet is silent for that block and its decode is queued.
  `AudioPreview.start` calls `audio_clips.prime` for the clips at the playhead and
  `warm_chains` for the track effects' state before the stream starts.
  Export waits for every decode.
- **Mute, solo and audition** are applied before `render_song` by `Window.output_project` on a
  copy (`audition_shapes`, `audio_edit.soloed`); documents never hold them.
- Not drawn: `song_cycle`/`cycle_span` (the one-cycle audition), the metronome's tempo map, and
  `export_song`'s range and tail handling (effects ring out past the end).

## 3. Samples become the picture

The scope shows the newest 40 ms of signal at the output rate. `Window.display_frame` runs once
per display frame on the GUI thread, picks the signal for the current input, and hands it to the
active view host's `GpuScope` (a Qt Quick item that draws the line trace) and `PhosphorLayer` (a
chain of Qt Quick shader effects that accumulates and decays beam energy).

```mermaid
flowchart TB
    pacing["swapped() on vsync ('Match monitor')<br/>or paced_frame() at 1/60 s deadlines ('60 Hz');<br/>defer_for_audio may wait 2 ms at a time"]
    pick{"input"}
    playing["playing: audio.playback_snapshot(40 ms)<br/>(the audio thread's own blocks)"]
    stopped["stopped Sandbox: render(times) here<br/>stopped Composer: stopped_signal (cached render_song)"]
    cycle["cycle audition: audio.cycle_samples"]
    system["system audio: capture.samples(40 ms)"]
    video["video file: zeros; Qt Multimedia raster<br/>(editor/video_player.py)"]

    pacing --> frame["Window._display_frame"] --> pick
    pick --> playing
    pick --> stopped
    pick --> cycle
    pick --> system
    pick --> video

    prep["display gain, 3D bench routing (desk_route),<br/>trace interpolation (display only),<br/>time sweep (display/time_sweep.py) when on"]
    playing --> prep
    stopped --> prep
    cycle --> prep
    system --> prep

    subgraph host["active view host (Window.host)"]
        scope["GpuScope (display/qt_scope.py)<br/>grid, overlays and handles, line trace:<br/>qt_geometry triangle strokes → QSGGeometryNode"]
        step["frame_step.step_display:<br/>new samples → deposit_vertices (beam profile),<br/>phosphor_uniforms (decay over elapsed), bloom, halo;<br/>beam lane overrides (Window.beam_values → beam_lanes.resolve)"]
        layer["PhosphorLayer (display/qt_phosphor.py + QML)<br/>DepositItem → blur X/Y → accumulate with feedback copy<br/>(live: false, 8-bit, 16-bit fixed-point packing)<br/>→ bloom and halo → phosphor_display.frag"]
        scope --> step --> layer
    end
    prep -->|"scope.signal"| scope
    video -->|"raster replaces the deposit"| layer
    layer --> screen[("screen: Qt RHI<br/>Direct3D 11 / Metal")]
    scope --> screen
```

Notes and simplifications:

- **Appearance never changes audio.** Everything in this diagram (gain, interpolation, phosphor,
  glow, sweep) is preview-only; it reads samples and never writes them.
- With the phosphor on, only the newest tail is deposited each frame (`new_sample_count`);
  with it off, `GpuScope` draws the whole 40 ms as a line. The phosphor model's constants and
  `decay_preview` live in Qt-free `display/phosphor.py`, which mirrors the display shader.
- The **view hosts** are the main stage, the pop-out monitor window and the 3D Lab Bench's CRT
  (its scope and phosphor render into an offscreen item of the bench's window, used as the CRT's
  texture); `Window.switch_host` moves the display between them. While the shape builder is open,
  `_display_frame` takes an early branch that feeds the builder preview's scope (line trace only)
  instead. See [editor.md](editor.md).
- The overlay (object outlines, handles, muted outlines) is drawn by `Window.overlay` into
  `GpuScope.overlays`; it is not part of the signal.

## 4. Video export

Video export renders the same picture offline at a fixed frame rate, on the GUI thread, without
showing a window.

```mermaid
flowchart LR
    dialog["VideoExportDialog<br/>resolution, 30/60 fps, MP4/AAC or MKV/FLAC, encoder"]
    job["VideoExportJob (editor/video_export.py)"]
    prep["preparation thread:<br/>choose_encoder; render audio<br/>(render_song or render, 48 kHz)<br/>→ AudioWriter WAV/FLAC; fills job.samples"]
    renderer["VideoRenderer (display/video_renderer.py)<br/>QQuickRenderControl + offscreen QQuickWindow<br/>GpuScope + PhosphorLayer + step_display<br/>one fixed step per frame (frame_ranges)"]
    nv12["Nv12Pass (display/export_nv12.py):<br/>GPU packs BT.601 NV12; readback one frame late"]
    queue["bounded queue (3 frames)"]
    pipe["pipe thread: Nv12Canvas.place pads the square<br/>→ ffmpeg stdin (video only)"]
    mux["after audio and video: second ffmpeg<br/>copies video + encodes audio → target<br/>(hardware encoder failure: retry with x264)"]

    dialog --> job --> prep
    job -->|"QTimer tick on the GUI thread"| renderer
    prep -->|"samples available so far"| renderer
    renderer --> nv12 --> queue --> pipe --> mux
```

Simplified: the RGBA fallback (when NV12 is unavailable), progress and cancel, and the
engine-side helpers (`engine/video_export.py`: ffmpeg discovery, commands, `frame_ranges`).
WAV export is simpler: a worker thread calls `export_song` or `export_wav` into a temporary file,
then replaces the target and reports through `Window.jobs`.
