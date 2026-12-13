# Editor composition and optional packs

How the Qt editor is assembled: the main window, its panels and workspaces, the views the scope
can be drawn in, the tool windows and dialogs, and the two optional packs. Part of the
[architecture map](README.md). Everything here is in `phosphor/editor` unless a path says
otherwise.

## 1. The main window

`Window` (`qt_app.py`, a `QMainWindow`) owns the documents, the audio and capture objects, the
undo histories and every panel. The panels emit edits back to the Window, which validates them
into a new frozen document, records undo, and hands the result to the audio thread.

```mermaid
flowchart TB
    main["qt_app.main(): QApplication, configure_graphics (D3D11 / Metal),<br/>fonts, theme, Window, settle_garbage, app.exec()"]
    main --> window

    subgraph window["Window (qt_app.py)"]
        state["documents: sandbox_scene (Scene) · project (Project)<br/>history + scene_history (history.History, U1)<br/>audio (AudioPreview) · capture (SystemAudio)<br/>preferences, signal_preferences, shortcut_bindings<br/>recovery_writer (autosave)"]
        appbar["app bar: workspace switch (Composer / Sandbox),<br/>panel buttons, corner view buttons"]
        sidebar["right side panel (QStackedWidget of scroll pages)"]
        stage["SquareStage → main ViewHost<br/>(QQuickWindow: GpuScope + PhosphorLayer)"]
        composer["ComposerPanel (composer_view.py)<br/>transport, ruler, TimelineView:<br/>Scenes track, note roll, audio tracks, lanes"]
        left["LeftPanel (browser_panel.py): LIBRARY<br/>Browser tabs: Files, Scenes, Equations,<br/>Transforms, Models, Objects<br/>· Effects: TrackEffectsPanel"]
    end

    subgraph panels["Side panel pages"]
        p_input["Input: monitor input (generated / system audio / video file),<br/>source, MIDI, VideoPanel, sweep"]
        p_scene["Scene: Objects list + per-type editors<br/>(placement, text, Matrix, trace, solid params,<br/>FunctionPanel, RecurrencePanel, path window)<br/>· Object transform: TransformPanel<br/>· Scene transform: TransformPanel(scene=True)"]
        p_mix["Mix: gains, travel, listening mode"]
        p_app["Appearance: AppearanceEditor (preference_panels.py)<br/>+ Monitor tab, PhosphorEditor"]
        p_signal["Signal output: SignalOutputEditor<br/>(device, rate, route mode, dwell, sweep, redraw)"]
        p_inspect["Inspect cycle: CycleInspectorPanel<br/>(opened from View or the Objects menu)"]
    end
    sidebar --> panels

    composer -->|"edited(Project, clip) · clip_moved · seek ·<br/>audition · bars_requested · track_effects_requested …"| state
    panels -->|"edit(key, value) → Scene.change → sync()"| state
    left -->|"drop_library, browser_open_scene,<br/>start_preview (file preview through the output)"| state
    state -->|"output_settings() / output_project()<br/>→ audio.parameters, audio.composer"| audio[("audio thread")]
    state -->|"display_frame each frame"| stage
```

Notes and simplifications:

- **Two workspaces, one window.** Composer edits the `Project` (its selected clip's scene is
  loaded into `Window.scene` and stored back); Sandbox edits one free scene. `set_workspace`
  swaps what the side panel and the app bar show; `history.History` keeps a separate undo stack
  for each (Project snapshots and scene snapshots).
- **Edits are immutable.** `TimelineView` emits a whole new `Project`; side-panel controls call
  `Window.edit` → `Scene.change` (validated `replace`) → `sync()`, which refreshes the controls
  and the audio parameters. Undo snapshots share every unchanged frozen object.
- Smoke tests drive the window through its instance hooks (`run_dialog`, `ask`, `warn`,
  `pick_audio_file`, `pick_folder`) and `build_*_menu` methods, never by patching Qt.
- Not drawn: the menus (built in `make_ui`, with every shortcut from `shortcuts.py`, the one
  shortcut registry), the status line, the Vintage style (`vintage_style.py`) and the themes
  (`display/theme.py`, Classic and Modern).

## 2. Views, tool windows and dialogs

The scope can be shown in several places. Each is a **view host**: an object with a `view`
(`QQuickWindow`), a `GpuScope` and a `PhosphorLayer`. `Window.host` is the active one and
`switch_host` moves the display between the main stage, the monitor window and the 3D Lab Bench;
a native window container is never moved between top-level windows. The shape builder is
different: while it is open, `_display_frame` feeds its preview scope directly.

```mermaid
flowchart LR
    window["Window"]

    subgraph hosts["View hosts (switch_host; Window.host is the active one)"]
        main_host["main_host: SquareStage's ViewHost"]
        monitor["MonitorWindow (monitor_window.py)<br/>pop-out window with its own ViewHost<br/>and Quick corner buttons"]
        bench["Desk3DHost (desk3d.py, Qt Quick 3D)<br/>3D Lab Bench: desk3d.qml, desk3d_assets,<br/>desk3d_props; crt_host (_CrtHostAdapter):<br/>an offscreen item in the bench's own window,<br/>used as the CRT texture"]
    end
    builder["ShapeBuilder (shape_builder.py)<br/>ConstructionCanvas (a GpuScope) + preview ViewHost;<br/>replaces the panels while building;<br/>its preview is fed by the building branch<br/>of _display_frame, not switch_host"]
    window -->|"pop_out / pop_in"| monitor
    window -->|"set_desk3d"| bench
    window -->|"open_builder → applied(Drawing)"| builder
    window --- main_host

    subgraph tools["Tool windows (non-modal)"]
        tracer["VideoTracerWindow (video_tracer.py)"]
        batch["TraceBatchWindow (trace_batch_window.py):<br/>sequential recipe rebakes"]
        manual["ManualWindow (manual_view.py)<br/>+ manual_search"]
        shortcuts["ShortcutsView (shortcuts_view.py)"]
        hud["PerformanceHud (performance_hud.py)"]
    end
    window --> tools

    subgraph dialogs["Modal dialogs"]
        quick["QuickAddDialog (quick_add.py), Ctrl/Cmd+K<br/>(through Window.run_dialog)"]
        d1["Preferences: Appearance, Export, Controls<br/>(ShortcutEditor)"]
        d2["ExportDialog (audio), VideoExportDialog (video_export.py)"]
        d3["ModelImportDialog (simplify preview on a thread)"]
        d4["MissingAudioDialog, BarsDialog,<br/>MotionDialog, BuilderMotionDialog"]
    end
    window --> dialogs
```

Notes:

- The **3D Lab Bench** is a full Qt Quick 3D scene (Desk3DController exposes properties and slots
  to `desk3d.qml`). Its CRT is a live `GpuScope` + `PhosphorLayer` rendered offscreen and used as
  a texture, so the bench shows exactly what the flat scope shows. `Desk3DController.route_signal`
  routes the displayed signal through the bench's patch cables and gain knobs (X/Y swap,
  unplugged channels, power off); it changes the picture only, never the audio.
- The **video file input** (Input › Video file) plays a file through Qt Multimedia and draws it as
  a raster CRT inside the phosphor layer (`video_player.py`, `phosphor_raster.frag`); it is
  display only, like system audio.
- The **cycle inspector** shows one drawing cycle at a frozen pose from
  `engine/cycle_inspection.py`, which uses `signal_engine.inspect_plan` (never cached).
- Simplified: the builder has its own selection, motion and stroke-style helpers
  (`builder_selection.py`, `drawing_motion_dialog.py`, `engine/drawing_edit.py`,
  `engine/stroke_style.py`, `engine/svg_import.py`).

## 3. The Video Tracer

The Video Tracer turns a video clip into a **video trace** object: a fixed-topology stroke
animation that plays like an animated 3D model.

```mermaid
flowchart LR
    open["Window.open_video_tracer<br/>(Add object, Replace, Edit trace)"]
    win["VideoTracerWindow<br/>FrameView, ScopePreview, RangeScrubber,<br/>ConfidenceStrip; tools: threshold, Brush, Wand,<br/>Refine, Smart select, Smart track"]
    session["TraceSession (engine/trace_session.py)<br/>thread-safe state, temporary frames,<br/>latest-wins worker channels, polled by a QTimer"]
    decode["engine/video_decode.py<br/>ffmpeg probe and grayscale frames"]
    masks["trace_brush, trace_mask (brush keyframes),<br/>trace_track (optical-flow propagation)"]
    ai["trace_ai.Segmenter (optional AI pack)"]
    bake["trace_bake.bake_in_process →<br/>bake child process: trace_geometry,<br/>fixed stroke slots per frame"]
    result["VideoTrace (recipe, bake key, first frame)<br/>+ bake Model with ModelAnimation<br/>→ .phtrace sidecar or per-user store"]
    window["Window.tracer_baked: add or replace the object;<br/>optionally extract the clip's sound<br/>into a Composer audio clip"]

    open --> win --> session
    session --> decode
    session --> masks
    session -.-> ai
    win -->|"Bake"| bake --> result --> window
```

`trace_budget.py` maps presets and automatic detail to the recipe's points and smoothing;
`trace_batch.py` prepares the batch window's rebakes, which run one at a time through the same
bake child process.

## 4. Optional packs and how they are gated

Two features need extra packages that the app runs without. Neither is imported at startup by
anything that would fail without it.

```mermaid
flowchart TB
    subgraph pt["Path tracer (phosphor/raytrace, requirements/requirements-raytrace.txt: wgpu, rendercanvas)"]
        probe["raytrace/__init__: try import wgpu<br/>→ WGPU_AVAILABLE"]
        toggle["3D Lab Bench, press T:<br/>Desk3DController.togglePathTrace<br/>refuses with 'PATH TRACER UNAVAILABLE' when not available"]
        lazy["Desk3DHost._on_path_trace_toggled:<br/>lazy import raytrace.qt_host<br/>(errors are shown, the bench keeps Qt Quick 3D)"]
        viewport["PathTraceViewport (qt_host.py, rendercanvas QRenderWidget)<br/>PathTracerEngine (engine.py): its own wgpu device,<br/>D3D12 / Vulkan / Metal, WGSL compute shaders"]
        scene["scene_builder.py: the bench geometry from editor.desk3d*,<br/>bvh.py: SAH BVH packed for WGSL"]
        live["update_crt_light → push_signal:<br/>LiveCrtPhosphorBuffer (CPU) → the CRT area light"]
        probe --> toggle --> lazy --> viewport
        viewport --> scene
        live --> viewport
    end

    subgraph aipack["AI pack (engine/trace_ai.py, requirements/requirements-ai.txt: onnxruntime / onnxruntime-directml)"]
        runtime["runtime_available(): importlib onnxruntime<br/>(cached; the tools hide or explain when missing)"]
        installed["installed(parts): model files in USER_DIR/ai-models<br/>(or PHOSPHOR_AI_MODELS), SHA-256 verified"]
        download["start_download(parts): after the licence is shown<br/>and accepted (assets/ai/sam2-license.txt),<br/>download from the model release URL on a worker thread"]
        segment["Segmenter: SAM 2.1-tiny ONNX graphs<br/>Smart select (select), Smart track (track-half / track-full)"]
        runtime --> installed
        installed -->|"missing"| download --> installed
        installed -->|"present"| segment
    end
```

Notes:

- The path tracer is a second GPU stack beside Qt's RHI: wgpu picks Direct3D 12 or Vulkan on
  Windows and Metal on macOS, and presents through rendercanvas's own surface. Only the bench's
  path-trace view uses it.
- The AI pack is only reached from the Video Tracer; without it the classic tools (threshold,
  Brush, Wand, Refine, optical-flow tracking) still work, and scenes with smart-tracked traces
  still open and play, because the bake is already stored.
- `opencv-python-headless` is a regular dependency (the tracer's brush, tracking and the AI
  pack's image work), not part of either pack.
- Not drawn: `tools/export_sam2_onnx.py`, which builds the ONNX graphs offline.
