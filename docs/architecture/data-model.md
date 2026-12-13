# Data model and files

The documents the app edits, how they nest, and where they are saved. Part of the
[architecture map](README.md). Every document type below is a frozen dataclass: an edit builds a
new object with `dataclasses.replace` and never changes the old one, which is what lets the audio
thread, the undo history and the autosave worker hold snapshots without locks.

## 1. The scene: `Settings` and `Shape`

A Sandbox scene is one `Settings` (`engine/signal_engine.py`). Its `shapes` tuple holds the
objects; each `Shape` carries the data for its type plus its transform stack, path window,
lanes and runtime-only fields. `editor/qt_scene.Scene` wraps the current `Settings` for the
editor (selection, file path, dirty state).

```mermaid
classDiagram
    direction LR
    class Scene {
        editor/qt_scene.py, mutable editor state
        settings: Settings
        mode: drawing | mixed | music
        device: MIDI device name
        selected: int
        path
        dirty() via mark_saved()
    }
    class Settings {
        frozen scene snapshot
        sample_rate, drawing_hz, bpm
        drive: notes / frequency (FQ1)
        source (Notes: scale, MIDI file, Live MIDI), scale, midi_file
        frequency: Param (Static, Time varying, gain lane)
        drawing_gain, music_gain
        travel_mode, travel_speed
        shapes: tuple~Shape~
        scene_stack: tuple~Transform~ (saved as stack)
        colour: tuple~SceneColourRow~ (saved as colour, AN3)
        machine only: route_mode, corner_dwell_us,
        shape_redraw_count, switch_sweep_ms
        runtime only: tempo, motion_time_offset, switch_fades
    }
    class Shape {
        frozen, cached hash
        solid: the object type
        uid, position, size, rotation, spin
        rotation_axes: object or view (placement)
        muted, stack_bypassed
        hidden_lines: Show / Hide (scene 36)
        transforms: tuple~Transform~
        path_start, path_trace: Param
        transform_variables: tuple~Variable~
        lanes: tuple of (key, points)
        motion: Motion
        animation: Playback
        lane_clock, follow_turn: runtime only
    }
    class TypeData {
        one is active, the others are parked
        text: str
        custom: Drawing
        model: Model
        plot: FunctionPlot
        recurrence: RecurrencePlot
        matrix: MatrixConfig
        shape_params: ShapeParams
        trace: VideoTrace
    }
    class Transform {
        kind, enabled
        params: tuple~Param~
        noise: NoiseOptions
        on: Param (On/Off lane)
        axes: object or view (Rotate, Spin)
    }
    class Param {
        value
        expression: per pose frame
        points: automation lane
        clock: runtime only
    }
    class Drawing {
        custom_shape.py, the shape builder
        nodes, edges, curves (Bezier)
        guides, attachments, styles
    }
    class Model {
        model_object.py
        vertices, edges
        animation: ModelAnimation (active, or None)
        clips: up to 10 named ModelAnimation
        occluder_vertices, occluder_triangles: surfaces (scene 36)
    }
    class VideoTrace {
        video_trace.py
        source path, size, fingerprint
        start, end, fps
        settings: TraceSettings
        key: bake key
        model: Model (first frame)
    }
    class FunctionPlot {
        x, y, z expressions
        variables: tuple~Variable~
    }
    Scene --> Settings
    Settings "1" *-- "many" Shape
    Shape *-- TypeData
    Shape "1" *-- "many" Transform
    Transform "1" *-- "many" Param
    TypeData --> Drawing
    TypeData --> Model
    TypeData --> VideoTrace
    TypeData --> FunctionPlot
    VideoTrace --> Model
```

Notes and simplifications:

- **`TypeData` is not a class.** It groups the eight optional type fields that sit directly on
  `Shape`. The active one is chosen by `Shape.solid` (`object_replace.type_field`); the rest are
  **parked**: kept on the shape so Object Replace can switch back, saved under `parked`, never
  drawn (`object_replace.parked_fields`). Parked variable lanes are `'variable:<name>'` entries in
  `Shape.lanes`; everything that turns lanes into values reads `automation.live_lanes`.
- **Machine and runtime fields.** `route_mode`, `corner_dwell_us`, `shape_redraw_count` and
  `switch_sweep_ms` come from the signal preferences (`Window.output_settings`), not the scene
  file; `tempo`, `motion_time_offset`, `switch_fades`, `Param.clock` and `Shape.lane_clock` are
  filled in at render time (Composer bakes them in `clip_settings`).
- Solo (`solo_ids`, `transform_solos`) is window state applied to a render copy
  (`signal_engine.audition_shapes`), never a document field.
- Not drawn: `RecurrencePlot`, `MatrixConfig`, `ShapeParams`, `NoiseOptions`, `Motion`,
  `Playback`, `TraceSettings` (with its brush mask keyframes) and `ModelAnimation` (the baked
  frames, bytes in a `.phtrace` sidecar for traces; from scene 36 a model with surfaces carries a
  nested `ModelAnimation` of its occluder positions in each clip, never in a trace bake).

## 2. The Composer project

A Composer song is one `Project` (`engine/composition.py`). Its scene clips each embed a whole
`Settings`; its audio clips link to media files by path and fingerprint.

```mermaid
classDiagram
    direction LR
    class Project {
        frozen; cached end_beats, audio_layout
        bpm, tempo_changes, meter_changes
        notes: tuple~Note~
        clips: tuple~Clip~
        chords, velocity
        loop, loop_start, loop_end
        markers
        audio_clips: tuple~AudioClip~
        audio_tracks: tuple~AudioTrack~
        beam: tuple (name, BeamLane), song beats (AN3)
    }
    class Note {
        start, length (beats)
        pitch, velocity, glide
    }
    class Clip {
        a scene clip
        start, length (beats)
        settings: Settings
        mode, name, color
        local_time, time_offset
        lanes: drawing_gain, music_gain
        muted
    }
    class AudioClip {
        start (beat), path, fingerprint
        offset, duration, source_duration
        gain, fade_in, fade_out
        gain_points: gain lane (seconds)
        routing, muted, track
        missing: runtime only
    }
    class AudioTrack {
        name, gain, muted, collapsed
        pan, pan_points
        phase_mode, phase, delay_ms, phase_points
        effects: tuple~AudioEffect~
        effects_bypass
    }
    class AudioEffect {
        kind, values
        lanes, bypass
    }
    class Settings {
        the clip's whole scene (diagram 1)
    }
    Project "1" *-- "many" Note
    Project "1" *-- "many" Clip
    Project "1" *-- "many" AudioClip
    Project "1" *-- "many" AudioTrack
    Clip *-- Settings
    AudioTrack "1" *-- "many" AudioEffect
    AudioClip ..> AudioTrack : track index
```

Notes:

- `Project.end_beats` and `audio_layout` are computed once per project object and cached on it,
  because the editor reads them every frame and the project can't change.
- An audio clip refers to its track by index; `engine/audio_tracks.py` keeps the indices right
  when tracks move. On load, `audio_clips.resolve_audio_clip` tries the relative path, the last
  absolute path, the media folder and the project folder, accepting a file whose size and
  fingerprint match; the Missing audio files dialog's folder search and relinking are in
  `engine/audio_media.py`. `missing` is never saved.
- The Window keeps one `Project` and the Sandbox `Scene` side by side (`Window.project`,
  `Window.sandbox_scene`); in Composer, `Window.scene` is a scene loaded from the selected clip and
  stored back with `store_clip_scene`.

## 3. Automation lanes

Lanes are tuples of points, stored on the object they automate. One format, several owners:

```mermaid
flowchart LR
    subgraph beat["beat-based, relative to the clip start"]
        shape_lanes["Shape.lanes<br/>('shape', i, field), ('on', i),<br/>parked 'variable:name'"]
        param_points["Param.points<br/>transform params, Path Start/Trace,<br/>Matrix speeds"]
        step_on["Transform.on.points<br/>(a step's On/Off lane)"]
        var_points["Variable.points<br/>equation and object variables"]
        clip_lanes["Clip.lanes<br/>('mix', drawing_gain / music_gain)"]
    end
    subgraph secs["second-based"]
        gain_points["AudioClip.gain_points<br/>(from the clip start)"]
        track_points["AudioTrack.pan_points, phase_points<br/>(song seconds)"]
        effect_lanes["AudioEffect.lanes<br/>(song seconds, 1 ms steps)"]
    end
    access["engine/lane_access.py: lane keys and display groups<br/>engine/lane_edit.py, automation.py, switch_lane.py: edit and evaluate"]
    roll["Composer roll lanes (editor/composer_view.py, lane_strip.py)"]
    roll --> access
    access --> beat
    access --> secs
    beat -->|"baked with the clip clock:<br/>composition.clip_settings"| render["render time:<br/>gain_at, switch_on"]
    secs --> render
```

Simplified: the exact key tuples are in `engine/lane_access.py`'s docstring. On/Off lanes are
hold-only switch lanes in the same point format (`engine/switch_lane.py`). Song edits that move
time (`engine/song_edit.py`, Insert and Delete bars) shift every owner, beats by beats and the
second-based lanes by seconds.

## 4. Files and versions

```mermaid
flowchart TB
    subgraph docs["Documents (saved by the user)"]
        scene_file["scene file (.scene.json)<br/>format oscilloscope-music-scene<br/>SCENE_VERSION 36, reads 11–36<br/>storage/app_files.py"]
        project_file["project file (.project.json)<br/>format phosphor-project<br/>PROJECT_VERSION 13, reads 1–13<br/>storage/project_files.py"]
        shape_file["builder shape file<br/>format phosphor-line-shape, versions 1–6<br/>editor/shape_builder.py"]
    end
    subgraph side["Beside a document"]
        traces["'&lt;name&gt; traces/' folder:<br/>&lt;key&gt;.phtrace bake sidecars<br/>(phosphor-trace-bake v1)"]
        media["audio media, linked by path<br/>and fingerprint; Collect media copies them<br/>into a media folder"]
    end
    subgraph user["USER_DIR (per user, per machine)"]
        prefs["preferences.json (appearance, panels, export)<br/>signal-preferences.json (machine output calibration)<br/>shortcuts.json · workspace.json · recent-files.json · browser.json"]
        presets["function-, recurrence-, noise-, transform-presets.json"]
        recovery["autosave recovery files and lock<br/>(storage/autosave.py)"]
        store["trace-bakes/ (per-user bake store) ·<br/>ai-models/ (AI pack) · trace-audio/ · logs/"]
    end

    project_file -->|"each clip embeds a whole<br/>scene document"| scene_file
    project_file --> media
    project_file --> traces
    scene_file --> traces
    scene_file -.->|"no trace bake beside it:<br/>falls back to"| store
```

Notes:

- **Versions.** A file newer than the build is refused; older readable versions load and the
  reader lists what changed in `notices`. A feature newer than the file's version is refused
  (for example Bézier curves in a scene older than 30). The version history is the comment
  block above `SCENE_VERSION` in `storage/app_files.py` and above `PROJECT_VERSION` in
  `storage/project_files.py`. Tests assert these constants, never literals.
- **Writes are atomic** (`app_files.atomic_json`). A damaged or newer preference or preset file
  is reported and kept, never overwritten (except an explicit Reset).
- A scene keeps only a trace's recipe, bake key and first frame; the full bake is a `Model` with
  a `ModelAnimation`, content-addressed by key, in a `.phtrace` sidecar beside the document or in
  the per-user store.
- The Composer clipboard (`engine/clipboard.py`, format `phosphor-composer-clipboard` v1) reuses
  the scene and project document code.
- Simplified: `.user/` replaces the OS folder in a source checkout (`storage/app_paths.py`).
