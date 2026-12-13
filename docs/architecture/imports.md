# Import graphs (generated)

The blocks between the `architecture-graph` markers on this page are written by
`tools/architecture_graph.py`, which reads every module under `phosphor/` with Python's `ast`
module (nothing is imported, so it needs no Qt or other dependencies). Don't edit inside the
markers; rerun the tool instead:

```
python tools/architecture_graph.py            # rewrite the generated blocks
python tools/architecture_graph.py --check    # exit 1 when a block is stale or missing
python tools/architecture_graph.py --print --package engine   # print one package's blocks
```

How to read them:

- An arrow points from the importing module to the imported one. A **solid** arrow means at
  least one import runs when the module loads; a **dotted** arrow means every import of that
  target is inside a function (a lazy import, usually to keep Qt or a heavy package off the
  import path).
- Green nodes import PySide6. `engine`, `storage` and `audio` have none, and
  `test_architecture_graph` fails if an `engine` module ever does.
- Package `__init__` files that hold only a docstring are left out. `raytrace/__init__` is drawn,
  because it probes wgpu when imported.
- Packages with more than 40 modules (`editor`, `engine`) are drawn with modules that share a
  name prefix collapsed into one node (`trace_* (9)`); the list under the diagram names them.
  Imports between modules of one group are not drawn.
- Each package's diagram shows only imports inside the package. Its imports from other
  packages are in the table under it, and the overview counts them.

The hand-drawn [overview](README.md#overview) explains why the back edges (engine → audio,
engine → storage, storage → editor, raytrace → editor) exist.

## Packages

Each arrow's number is the count of distinct module-to-module imports between the two packages.

<!-- architecture-graph:begin overview -->
```mermaid
flowchart LR
    n_audio["audio<br/>12 modules"]
    class n_audio noqt
    n_display["display<br/>13 modules<br/>Qt in 4"]
    class n_display qt
    n_editor["editor<br/>58 modules<br/>Qt in 44"]
    class n_editor qt
    n_engine["engine<br/>67 modules"]
    class n_engine noqt
    n_raytrace["raytrace<br/>5 modules<br/>Qt in 3"]
    class n_raytrace qt
    n_storage["storage<br/>18 modules"]
    class n_storage noqt
    n_audio -->|"9"| n_engine
    n_audio -->|"3"| n_storage
    n_display -->|"1"| n_engine
    n_display -->|"3"| n_storage
    n_editor -->|"7"| n_audio
    n_editor -->|"40"| n_display
    n_editor -->|"136"| n_engine
    n_editor -->|"2"| n_raytrace
    n_editor -->|"33"| n_storage
    n_engine -->|"10"| n_audio
    n_engine -->|"6"| n_storage
    n_raytrace -->|"3"| n_editor
    n_storage -->|"1"| n_audio
    n_storage -->|"5"| n_display
    n_storage -->|"4"| n_editor
    n_storage -->|"31"| n_engine
    n_entry_app_py(["app.py"])
    n_entry_app_py --> n_editor
    n_entry_app_py --> n_storage
    n_entry_tools_packaged_entry_py(["tools/packaged_entry.py"])
    n_entry_tools_packaged_entry_py --> n_editor
    n_entry_tools_packaged_entry_py --> n_engine
    n_entry_tools_packaged_entry_py --> n_storage
    classDef qt fill:#e8f5e9,stroke:#388e3c
    classDef noqt fill:#eceff1,stroke:#607d8b
```
<!-- architecture-graph:end overview -->

## engine

Geometry, transforms, the scene plan, Composer songs, audio clips and effects, models, video
tracing and exports. No Qt.

<!-- architecture-graph:begin package:engine -->
```mermaid
flowchart LR
    n_engine_group_group_audio["audio_* (5)"]
    n_engine_group_group_drawing["drawing_* (2)"]
    n_engine_group_group_lane["lane_* (2)"]
    n_engine_group_group_mesh["mesh_* (3)"]
    n_engine_group_group_midi["midi_* (2)"]
    n_engine_group_group_model["model_* (2)"]
    n_engine_group_group_note["note_* (2)"]
    n_engine_group_group_recurrence["recurrence* (2)"]
    n_engine_group_group_switch["switch_* (2)"]
    n_engine_group_group_trace["trace_* (9)"]
    n_engine_group_group_track["track_* (3)"]
    n_engine_group_group_video["video_* (3)"]
    n_engine_module_phosphor_engine_automation["automation"]
    n_engine_module_phosphor_engine_beam_lanes["beam_lanes"]
    n_engine_module_phosphor_engine_chord_names["chord_names"]
    n_engine_module_phosphor_engine_clipboard["clipboard"]
    n_engine_module_phosphor_engine_composition["composition"]
    n_engine_module_phosphor_engine_corner_dwell["corner_dwell"]
    n_engine_module_phosphor_engine_curve_geometry["curve_geometry"]
    n_engine_module_phosphor_engine_custom_shape["custom_shape"]
    n_engine_module_phosphor_engine_cycle_inspection["cycle_inspection"]
    n_engine_module_phosphor_engine_frequency_drive["frequency_drive"]
    n_engine_module_phosphor_engine_function_plot["function_plot"]
    n_engine_module_phosphor_engine_hidden_lines["hidden_lines"]
    n_engine_module_phosphor_engine_identity_cache["identity_cache"]
    n_engine_module_phosphor_engine_matrix_rain["matrix_rain"]
    n_engine_module_phosphor_engine_metronome["metronome"]
    n_engine_module_phosphor_engine_motion_path["motion_path"]
    n_engine_module_phosphor_engine_noise_loops["noise_loops"]
    n_engine_module_phosphor_engine_object_replace["object_replace"]
    n_engine_module_phosphor_engine_occlusion["occlusion"]
    n_engine_module_phosphor_engine_route_plan["route_plan"]
    n_engine_module_phosphor_engine_scene_path["scene_path"]
    n_engine_module_phosphor_engine_signal_engine["signal_engine"]
    n_engine_module_phosphor_engine_solids["solids"]
    n_engine_module_phosphor_engine_song_edit["song_edit"]
    n_engine_module_phosphor_engine_stroke_style["stroke_style"]
    n_engine_module_phosphor_engine_svg_import["svg_import"]
    n_engine_module_phosphor_engine_tempo_map["tempo_map"]
    n_engine_module_phosphor_engine_transform_presets["transform_presets"]
    n_engine_module_phosphor_engine_transforms["transforms"]
    n_engine_module_phosphor_engine_vector_text["vector_text"]
    n_engine_group_group_audio --> n_engine_group_group_track
    n_engine_group_group_audio --> n_engine_module_phosphor_engine_automation
    n_engine_group_group_audio --> n_engine_module_phosphor_engine_composition
    n_engine_group_group_drawing --> n_engine_module_phosphor_engine_custom_shape
    n_engine_group_group_drawing -.-> n_engine_module_phosphor_engine_motion_path
    n_engine_group_group_drawing -.-> n_engine_module_phosphor_engine_signal_engine
    n_engine_group_group_drawing -.-> n_engine_module_phosphor_engine_stroke_style
    n_engine_group_group_lane --> n_engine_group_group_recurrence
    n_engine_group_group_lane --> n_engine_group_group_switch
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_automation
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_beam_lanes
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_matrix_rain
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_object_replace
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_signal_engine
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_transforms
    n_engine_group_group_lane --> n_engine_module_phosphor_engine_vector_text
    n_engine_group_group_mesh --> n_engine_group_group_model
    n_engine_group_group_midi --> n_engine_group_group_note
    n_engine_group_group_midi --> n_engine_module_phosphor_engine_composition
    n_engine_group_group_midi --> n_engine_module_phosphor_engine_tempo_map
    n_engine_group_group_model -.-> n_engine_group_group_mesh
    n_engine_group_group_note --> n_engine_module_phosphor_engine_composition
    n_engine_group_group_recurrence --> n_engine_module_phosphor_engine_automation
    n_engine_group_group_recurrence --> n_engine_module_phosphor_engine_function_plot
    n_engine_group_group_switch --> n_engine_module_phosphor_engine_automation
    n_engine_group_group_trace -.-> n_engine_group_group_audio
    n_engine_group_group_trace -.-> n_engine_group_group_model
    n_engine_group_group_trace --> n_engine_group_group_video
    n_engine_group_group_trace -.-> n_engine_module_phosphor_engine_composition
    n_engine_group_group_trace --> n_engine_module_phosphor_engine_frequency_drive
    n_engine_group_group_track -.-> n_engine_group_group_audio
    n_engine_group_group_track --> n_engine_module_phosphor_engine_automation
    n_engine_group_group_video --> n_engine_group_group_model
    n_engine_group_group_video --> n_engine_group_group_trace
    n_engine_module_phosphor_engine_beam_lanes --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_beam_lanes -.-> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_beam_lanes --> n_engine_module_phosphor_engine_function_plot
    n_engine_module_phosphor_engine_beam_lanes --> n_engine_module_phosphor_engine_identity_cache
    n_engine_module_phosphor_engine_beam_lanes --> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_chord_names --> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_clipboard --> n_engine_group_group_audio
    n_engine_module_phosphor_engine_clipboard --> n_engine_group_group_switch
    n_engine_module_phosphor_engine_clipboard --> n_engine_group_group_track
    n_engine_module_phosphor_engine_clipboard --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_clipboard --> n_engine_module_phosphor_engine_beam_lanes
    n_engine_module_phosphor_engine_clipboard --> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_composition --> n_engine_group_group_audio
    n_engine_module_phosphor_engine_composition -.-> n_engine_group_group_lane
    n_engine_module_phosphor_engine_composition --> n_engine_group_group_track
    n_engine_module_phosphor_engine_composition --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_composition -.-> n_engine_module_phosphor_engine_beam_lanes
    n_engine_module_phosphor_engine_composition -.-> n_engine_module_phosphor_engine_cycle_inspection
    n_engine_module_phosphor_engine_composition --> n_engine_module_phosphor_engine_frequency_drive
    n_engine_module_phosphor_engine_composition --> n_engine_module_phosphor_engine_identity_cache
    n_engine_module_phosphor_engine_composition --> n_engine_module_phosphor_engine_signal_engine
    n_engine_module_phosphor_engine_composition --> n_engine_module_phosphor_engine_tempo_map
    n_engine_module_phosphor_engine_custom_shape --> n_engine_group_group_drawing
    n_engine_module_phosphor_engine_custom_shape --> n_engine_module_phosphor_engine_curve_geometry
    n_engine_module_phosphor_engine_custom_shape --> n_engine_module_phosphor_engine_stroke_style
    n_engine_module_phosphor_engine_custom_shape --> n_engine_module_phosphor_engine_vector_text
    n_engine_module_phosphor_engine_cycle_inspection --> n_engine_module_phosphor_engine_corner_dwell
    n_engine_module_phosphor_engine_cycle_inspection --> n_engine_module_phosphor_engine_signal_engine
    n_engine_module_phosphor_engine_frequency_drive --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_frequency_drive --> n_engine_module_phosphor_engine_function_plot
    n_engine_module_phosphor_engine_frequency_drive --> n_engine_module_phosphor_engine_identity_cache
    n_engine_module_phosphor_engine_frequency_drive --> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_function_plot --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_hidden_lines --> n_engine_group_group_model
    n_engine_module_phosphor_engine_hidden_lines --> n_engine_module_phosphor_engine_solids
    n_engine_module_phosphor_engine_hidden_lines -.-> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_matrix_rain --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_matrix_rain --> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_matrix_rain --> n_engine_module_phosphor_engine_vector_text
    n_engine_module_phosphor_engine_metronome --> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_motion_path --> n_engine_module_phosphor_engine_custom_shape
    n_engine_module_phosphor_engine_object_replace --> n_engine_group_group_model
    n_engine_module_phosphor_engine_object_replace --> n_engine_group_group_recurrence
    n_engine_module_phosphor_engine_object_replace --> n_engine_group_group_video
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_custom_shape
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_function_plot
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_matrix_rain
    n_engine_module_phosphor_engine_object_replace -.-> n_engine_module_phosphor_engine_signal_engine
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_solids
    n_engine_module_phosphor_engine_object_replace -.-> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_object_replace --> n_engine_module_phosphor_engine_vector_text
    n_engine_module_phosphor_engine_scene_path -.-> n_engine_module_phosphor_engine_occlusion
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_drawing
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_model
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_recurrence
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_switch
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_trace
    n_engine_module_phosphor_engine_signal_engine --> n_engine_group_group_video
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_signal_engine -.-> n_engine_module_phosphor_engine_beam_lanes
    n_engine_module_phosphor_engine_signal_engine -.-> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_corner_dwell
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_custom_shape
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_frequency_drive
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_function_plot
    n_engine_module_phosphor_engine_signal_engine -.-> n_engine_module_phosphor_engine_hidden_lines
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_identity_cache
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_matrix_rain
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_motion_path
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_noise_loops
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_object_replace
    n_engine_module_phosphor_engine_signal_engine -.-> n_engine_module_phosphor_engine_occlusion
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_route_plan
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_scene_path
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_solids
    n_engine_module_phosphor_engine_signal_engine -.-> n_engine_module_phosphor_engine_tempo_map
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_signal_engine --> n_engine_module_phosphor_engine_vector_text
    n_engine_module_phosphor_engine_song_edit --> n_engine_group_group_audio
    n_engine_module_phosphor_engine_song_edit -.-> n_engine_group_group_lane
    n_engine_module_phosphor_engine_song_edit --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_song_edit --> n_engine_module_phosphor_engine_beam_lanes
    n_engine_module_phosphor_engine_song_edit --> n_engine_module_phosphor_engine_composition
    n_engine_module_phosphor_engine_song_edit --> n_engine_module_phosphor_engine_tempo_map
    n_engine_module_phosphor_engine_svg_import --> n_engine_module_phosphor_engine_custom_shape
    n_engine_module_phosphor_engine_transform_presets --> n_engine_module_phosphor_engine_transforms
    n_engine_module_phosphor_engine_transforms -.-> n_engine_group_group_model
    n_engine_module_phosphor_engine_transforms --> n_engine_group_group_switch
    n_engine_module_phosphor_engine_transforms --> n_engine_module_phosphor_engine_automation
    n_engine_module_phosphor_engine_transforms --> n_engine_module_phosphor_engine_function_plot
    n_engine_module_phosphor_engine_transforms --> n_engine_module_phosphor_engine_noise_loops
    n_engine_module_phosphor_engine_transforms -.-> n_engine_module_phosphor_engine_solids
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

67 modules, 181 internal imports (43 lazy), grouped by prefix: yes.

- `audio_* (5)`: `audio_browse`, `audio_clips`, `audio_edit`, `audio_media`, `audio_tracks`

- `drawing_* (2)`: `drawing_edit`, `drawing_motion`

- `lane_* (2)`: `lane_access`, `lane_edit`

- `mesh_* (3)`: `mesh_formats`, `mesh_readers`, `mesh_simplify`

- `midi_* (2)`: `midi_notes`, `midi_recorder`

- `model_* (2)`: `model_animation`, `model_object`

- `note_* (2)`: `note_edit`, `note_tools`

- `recurrence* (2)`: `recurrence`, `recurrence_jit`

- `switch_* (2)`: `switch_lane`, `switch_sweep`

- `trace_* (9)`: `trace_ai`, `trace_bake`, `trace_batch`, `trace_brush`, `trace_budget`, `trace_geometry`, `trace_mask`, `trace_session`, `trace_track`

- `track_* (3)`: `track_chain`, `track_effects`, `track_mix`

- `video_* (3)`: `video_decode`, `video_export`, `video_trace`
<!-- architecture-graph:end package:engine -->

Imports from other packages:

<!-- architecture-graph:begin edges:engine -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `chord_names` | audio | `score_source` |
| `clipboard` | storage | `app_files`, `project_files` |
| `composition` | audio | `midi_synth` |
| `composition` | storage | `audio_writer` |
| `frequency_drive` | audio | `score_source` |
| `midi_notes` | audio | `live_midi`, `score_source` |
| `midi_recorder` | audio | `live_midi` |
| `note_tools` | audio | `score_source` |
| `signal_engine` | audio | `midi_synth`, `score_source` |
| `signal_engine` | storage | `audio_writer` |
| `trace_ai` | storage | `app_paths` |
| `trace_budget` | audio | `score_source` |
| `video_trace` | storage | `app_paths` (lazy) |
<!-- architecture-graph:end edges:engine -->

## editor

The Qt editor: the main window, Composer, panels, builder, Video Tracer, 3D Lab Bench, dialogs,
and a few Qt-free helpers (history, layout metrics, scroll and wheel mapping).

<!-- architecture-graph:begin package:editor -->
```mermaid
flowchart LR
    n_editor_group_group_desk3d["desk3d* (3)"]
    n_editor_group_group_lane["lane_* (2)"]
    n_editor_group_group_manual["manual_* (2)"]
    n_editor_group_group_performance["performance_* (2)"]
    n_editor_group_group_qt["qt_* (3)"]
    n_editor_group_group_shortcuts["shortcuts* (2)"]
    n_editor_group_group_video["video_* (3)"]
    n_editor_module_phosphor_editor_audio_help["audio_help"]
    n_editor_module_phosphor_editor_bars_dialog["bars_dialog"]
    n_editor_module_phosphor_editor_beam_function_dialog["beam_function_dialog"]
    n_editor_module_phosphor_editor_browser_panel["browser_panel"]
    n_editor_module_phosphor_editor_builder_selection["builder_selection"]
    n_editor_module_phosphor_editor_composer_view["composer_view"]
    n_editor_module_phosphor_editor_control_values["control_values"]
    n_editor_module_phosphor_editor_cursor_autohide["cursor_autohide"]
    n_editor_module_phosphor_editor_cycle_inspector["cycle_inspector"]
    n_editor_module_phosphor_editor_drawing_motion_dialog["drawing_motion_dialog"]
    n_editor_module_phosphor_editor_export_dialog["export_dialog"]
    n_editor_module_phosphor_editor_fullscreen_bar["fullscreen_bar"]
    n_editor_module_phosphor_editor_function_panel["function_panel"]
    n_editor_module_phosphor_editor_history["history"]
    n_editor_module_phosphor_editor_item_keys["item_keys"]
    n_editor_module_phosphor_editor_layout_metrics["layout_metrics"]
    n_editor_module_phosphor_editor_mac_window["mac_window"]
    n_editor_module_phosphor_editor_missing_audio_dialog["missing_audio_dialog"]
    n_editor_module_phosphor_editor_model_import_dialog["model_import_dialog"]
    n_editor_module_phosphor_editor_monitor_window["monitor_window"]
    n_editor_module_phosphor_editor_motion_dialog["motion_dialog"]
    n_editor_module_phosphor_editor_noise_editor["noise_editor"]
    n_editor_module_phosphor_editor_paint_guard["paint_guard"]
    n_editor_module_phosphor_editor_panel_widgets["panel_widgets"]
    n_editor_module_phosphor_editor_phosphor_editor["phosphor_editor"]
    n_editor_module_phosphor_editor_preference_panels["preference_panels"]
    n_editor_module_phosphor_editor_quick_add["quick_add"]
    n_editor_module_phosphor_editor_recurrence_panel["recurrence_panel"]
    n_editor_module_phosphor_editor_render_cache["render_cache"]
    n_editor_module_phosphor_editor_scene_colour_panel["scene_colour_panel"]
    n_editor_module_phosphor_editor_scroll_mapping["scroll_mapping"]
    n_editor_module_phosphor_editor_shape_builder["shape_builder"]
    n_editor_module_phosphor_editor_shortcut_editor["shortcut_editor"]
    n_editor_module_phosphor_editor_text_undo["text_undo"]
    n_editor_module_phosphor_editor_trace_batch_window["trace_batch_window"]
    n_editor_module_phosphor_editor_track_effects_window["track_effects_window"]
    n_editor_module_phosphor_editor_transform_panel["transform_panel"]
    n_editor_module_phosphor_editor_update_dialog["update_dialog"]
    n_editor_module_phosphor_editor_vintage_style["vintage_style"]
    n_editor_module_phosphor_editor_wheel_mapping["wheel_mapping"]
    n_editor_module_phosphor_editor_zoom_fit["zoom_fit"]
    class n_editor_group_group_desk3d qt
    class n_editor_group_group_lane qt
    class n_editor_group_group_manual qt
    class n_editor_group_group_performance qt
    class n_editor_group_group_qt qt
    class n_editor_group_group_shortcuts qt
    class n_editor_group_group_video qt
    class n_editor_module_phosphor_editor_bars_dialog qt
    class n_editor_module_phosphor_editor_beam_function_dialog qt
    class n_editor_module_phosphor_editor_browser_panel qt
    class n_editor_module_phosphor_editor_composer_view qt
    class n_editor_module_phosphor_editor_cursor_autohide qt
    class n_editor_module_phosphor_editor_cycle_inspector qt
    class n_editor_module_phosphor_editor_drawing_motion_dialog qt
    class n_editor_module_phosphor_editor_export_dialog qt
    class n_editor_module_phosphor_editor_fullscreen_bar qt
    class n_editor_module_phosphor_editor_function_panel qt
    class n_editor_module_phosphor_editor_item_keys qt
    class n_editor_module_phosphor_editor_missing_audio_dialog qt
    class n_editor_module_phosphor_editor_model_import_dialog qt
    class n_editor_module_phosphor_editor_monitor_window qt
    class n_editor_module_phosphor_editor_motion_dialog qt
    class n_editor_module_phosphor_editor_noise_editor qt
    class n_editor_module_phosphor_editor_panel_widgets qt
    class n_editor_module_phosphor_editor_phosphor_editor qt
    class n_editor_module_phosphor_editor_preference_panels qt
    class n_editor_module_phosphor_editor_quick_add qt
    class n_editor_module_phosphor_editor_recurrence_panel qt
    class n_editor_module_phosphor_editor_scene_colour_panel qt
    class n_editor_module_phosphor_editor_shape_builder qt
    class n_editor_module_phosphor_editor_shortcut_editor qt
    class n_editor_module_phosphor_editor_text_undo qt
    class n_editor_module_phosphor_editor_trace_batch_window qt
    class n_editor_module_phosphor_editor_track_effects_window qt
    class n_editor_module_phosphor_editor_transform_panel qt
    class n_editor_module_phosphor_editor_update_dialog qt
    class n_editor_module_phosphor_editor_vintage_style qt
    class n_editor_module_phosphor_editor_wheel_mapping qt
    n_editor_group_group_manual --> n_editor_module_phosphor_editor_item_keys
    n_editor_group_group_qt -.-> n_editor_group_group_desk3d
    n_editor_group_group_qt --> n_editor_group_group_lane
    n_editor_group_group_qt --> n_editor_group_group_manual
    n_editor_group_group_qt --> n_editor_group_group_performance
    n_editor_group_group_qt --> n_editor_group_group_shortcuts
    n_editor_group_group_qt --> n_editor_group_group_video
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_audio_help
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_bars_dialog
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_browser_panel
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_builder_selection
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_composer_view
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_control_values
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_cursor_autohide
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_cycle_inspector
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_export_dialog
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_fullscreen_bar
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_function_panel
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_history
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_layout_metrics
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_missing_audio_dialog
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_model_import_dialog
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_monitor_window
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_motion_dialog
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_paint_guard
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_preference_panels
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_quick_add
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_recurrence_panel
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_render_cache
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_scene_colour_panel
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_shape_builder
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_shortcut_editor
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_text_undo
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_trace_batch_window
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_track_effects_window
    n_editor_group_group_qt --> n_editor_module_phosphor_editor_transform_panel
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_update_dialog
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_vintage_style
    n_editor_group_group_qt -.-> n_editor_module_phosphor_editor_wheel_mapping
    n_editor_group_group_shortcuts -.-> n_editor_module_phosphor_editor_wheel_mapping
    n_editor_group_group_video --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_browser_panel --> n_editor_module_phosphor_editor_item_keys
    n_editor_module_phosphor_editor_browser_panel --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_composer_view --> n_editor_group_group_lane
    n_editor_module_phosphor_editor_composer_view --> n_editor_group_group_shortcuts
    n_editor_module_phosphor_editor_composer_view -.-> n_editor_module_phosphor_editor_beam_function_dialog
    n_editor_module_phosphor_editor_composer_view -.-> n_editor_module_phosphor_editor_browser_panel
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_layout_metrics
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_paint_guard
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_scroll_mapping
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_track_effects_window
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_wheel_mapping
    n_editor_module_phosphor_editor_composer_view --> n_editor_module_phosphor_editor_zoom_fit
    n_editor_module_phosphor_editor_cycle_inspector -.-> n_editor_module_phosphor_editor_monitor_window
    n_editor_module_phosphor_editor_cycle_inspector --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_function_panel --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_function_panel --> n_editor_module_phosphor_editor_transform_panel
    n_editor_module_phosphor_editor_monitor_window -.-> n_editor_group_group_shortcuts
    n_editor_module_phosphor_editor_monitor_window -.-> n_editor_module_phosphor_editor_cursor_autohide
    n_editor_module_phosphor_editor_monitor_window -.-> n_editor_module_phosphor_editor_mac_window
    n_editor_module_phosphor_editor_noise_editor --> n_editor_module_phosphor_editor_paint_guard
    n_editor_module_phosphor_editor_panel_widgets --> n_editor_module_phosphor_editor_layout_metrics
    n_editor_module_phosphor_editor_panel_widgets --> n_editor_module_phosphor_editor_paint_guard
    n_editor_module_phosphor_editor_phosphor_editor --> n_editor_module_phosphor_editor_layout_metrics
    n_editor_module_phosphor_editor_phosphor_editor --> n_editor_module_phosphor_editor_paint_guard
    n_editor_module_phosphor_editor_phosphor_editor --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_preference_panels --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_preference_panels --> n_editor_module_phosphor_editor_phosphor_editor
    n_editor_module_phosphor_editor_preference_panels --> n_editor_module_phosphor_editor_scroll_mapping
    n_editor_module_phosphor_editor_preference_panels -.-> n_editor_module_phosphor_editor_shortcut_editor
    n_editor_module_phosphor_editor_preference_panels --> n_editor_module_phosphor_editor_wheel_mapping
    n_editor_module_phosphor_editor_recurrence_panel --> n_editor_module_phosphor_editor_function_panel
    n_editor_module_phosphor_editor_scene_colour_panel --> n_editor_module_phosphor_editor_phosphor_editor
    n_editor_module_phosphor_editor_scene_colour_panel --> n_editor_module_phosphor_editor_transform_panel
    n_editor_module_phosphor_editor_shape_builder --> n_editor_group_group_shortcuts
    n_editor_module_phosphor_editor_shape_builder --> n_editor_module_phosphor_editor_builder_selection
    n_editor_module_phosphor_editor_shape_builder -.-> n_editor_module_phosphor_editor_composer_view
    n_editor_module_phosphor_editor_shape_builder -.-> n_editor_module_phosphor_editor_drawing_motion_dialog
    n_editor_module_phosphor_editor_shape_builder --> n_editor_module_phosphor_editor_scroll_mapping
    n_editor_module_phosphor_editor_shape_builder --> n_editor_module_phosphor_editor_wheel_mapping
    n_editor_module_phosphor_editor_shortcut_editor --> n_editor_group_group_shortcuts
    n_editor_module_phosphor_editor_shortcut_editor --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_track_effects_window --> n_editor_module_phosphor_editor_panel_widgets
    n_editor_module_phosphor_editor_transform_panel --> n_editor_module_phosphor_editor_noise_editor
    n_editor_module_phosphor_editor_transform_panel --> n_editor_module_phosphor_editor_panel_widgets
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

58 modules, 99 internal imports (26 lazy), grouped by prefix: yes.

- `desk3d* (3)`: `desk3d`, `desk3d_assets`, `desk3d_props`

- `lane_* (2)`: `lane_nodes`, `lane_strip`

- `manual_* (2)`: `manual_search`, `manual_view`

- `performance_* (2)`: `performance_hud`, `performance_stats`

- `qt_* (3)`: `qt_app`, `qt_platform`, `qt_scene`

- `shortcuts* (2)`: `shortcuts`, `shortcuts_view`

- `video_* (3)`: `video_export`, `video_player`, `video_tracer`
<!-- architecture-graph:end package:editor -->

Imports from other packages:

<!-- architecture-graph:begin edges:editor -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `bars_dialog` | engine | `song_edit` |
| `beam_function_dialog` | engine | `beam_lanes` |
| `browser_panel` | engine | `audio_browse` |
| `browser_panel` | storage | `browser_places`, `recent_files` |
| `composer_view` | audio | `score_source` |
| `composer_view` | display | `theme` |
| `composer_view` | engine | `audio_clips`, `audio_edit`, `audio_tracks`, `automation`, `beam_lanes`, `chord_names`, `clipboard`, `composition`, `lane_access`, `lane_edit`, `note_edit`, `note_tools`, `switch_lane`, `tempo_map`, `track_effects`, `track_mix` |
| `composer_view` | storage | `app_files` |
| `cycle_inspector` | display | `qt_geometry` |
| `cycle_inspector` | engine | `composition`, `cycle_inspection`, `frequency_drive`, `signal_engine` |
| `desk3d` | display | `glow_trail`, `phosphor`, `qt_phosphor`, `qt_scope`, `time_sweep` |
| `desk3d` | engine | `solids` |
| `desk3d` | raytrace | `__init__`, `qt_host` (lazy) |
| `desk3d_assets` | display | `phosphor` |
| `drawing_motion_dialog` | engine | `drawing_motion`, `motion_path` |
| `export_dialog` | storage | `audio_writer` |
| `fullscreen_bar` | display | `crt_theme`, `frame_step` (lazy), `glow_trail`, `phosphor`, `trace_interpolation` |
| `fullscreen_bar` | storage | `app_files` (lazy) |
| `function_panel` | engine | `function_plot`, `object_replace`, `transforms` |
| `function_panel` | storage | `function_presets` |
| `history` | engine | `audio_clips` (lazy), `audio_edit` (lazy), `audio_tracks` (lazy), `composition`, `lane_access` (lazy), `signal_engine` |
| `history` | storage | `app_files` |
| `lane_nodes` | engine | `automation` |
| `lane_strip` | display | `theme` |
| `manual_view` | display | `theme` |
| `manual_view` | storage | `app_paths` |
| `missing_audio_dialog` | engine | `audio_media` |
| `model_import_dialog` | engine | `mesh_formats`, `mesh_simplify`, `model_object` |
| `monitor_window` | display | `theme` |
| `motion_dialog` | engine | `motion_path`, `signal_engine` |
| `noise_editor` | display | `theme` |
| `noise_editor` | engine | `noise_loops` |
| `phosphor_editor` | display | `phosphor`, `theme` |
| `preference_panels` | display | `crt_theme`, `glow_trail`, `phosphor`, `theme`, `trace_interpolation` |
| `preference_panels` | engine | `corner_dwell`, `route_plan`, `switch_sweep`, `video_export` (lazy) |
| `preference_panels` | storage | `signal_preferences` |
| `qt_app` | audio | `audio_preview`, `midi_synth`, `output_devices`, `playback_diagnostics` (lazy), `score_source`, `system_audio` |
| `qt_app` | display | `branding`, `crt_theme`, `frame_step` (lazy), `glow_trail`, `phosphor`, `qt_geometry`, `qt_phosphor`, `qt_scope`, `theme`, `time_sweep`, `trace_interpolation` |
| `qt_app` | engine | `audio_clips`, `audio_edit`, `audio_media`, `audio_tracks`, `automation`, `beam_lanes`, `composition`, `corner_dwell`, `custom_shape`, `drawing_motion` (lazy), `frequency_drive`, `function_plot`, `hidden_lines` (lazy), `lane_access`, `matrix_rain`, `mesh_formats`, `metronome` (lazy), `midi_notes`, `midi_recorder` (lazy), `model_object`, `motion_path` (lazy), `object_replace`, `occlusion` (lazy), `recurrence`, `route_plan`, `scene_path`, `signal_engine`, `solids`, `song_edit`, `svg_import`, `switch_lane`, `tempo_map`, `trace_batch` (lazy), `track_chain`, `transform_presets`, `transforms`, `vector_text`, `video_trace` |
| `qt_app` | storage | `app_files`, `app_paths`, `audio_writer` (lazy), `autosave`, `browser_places` (lazy), `build_info`, `crash_log`, `examples` (lazy), `project_files`, `recent_files`, `shortcut_bindings`, `signal_preferences`, `transform_presets` |
| `qt_scene` | engine | `object_replace`, `signal_engine`, `video_trace` |
| `qt_scene` | storage | `app_files` |
| `quick_add` | engine | `custom_shape`, `function_plot`, `matrix_rain`, `model_object`, `recurrence`, `solids`, `transform_presets`, `transforms`, `vector_text`, `video_trace` |
| `recurrence_panel` | engine | `recurrence` |
| `recurrence_panel` | storage | `recurrence_presets` |
| `render_cache` | engine | `identity_cache` |
| `scene_colour_panel` | engine | `beam_lanes`, `composition` (lazy), `transforms` |
| `shape_builder` | display | `qt_geometry`, `qt_scope` |
| `shape_builder` | engine | `curve_geometry`, `custom_shape`, `drawing_edit`, `drawing_motion`, `motion_path`, `route_plan`, `signal_engine` (lazy), `stroke_style` |
| `shape_builder` | storage | `app_files` |
| `shortcut_editor` | storage | `shortcut_bindings` |
| `trace_batch_window` | engine | `trace_bake`, `trace_batch`, `trace_budget`, `video_decode`, `video_trace` |
| `track_effects_window` | engine | `audio_tracks`, `composition`, `track_effects` |
| `transform_panel` | engine | `matrix_rain`, `model_animation` (lazy), `model_object` (lazy), `signal_engine`, `solids`, `transform_presets`, `transforms` |
| `transform_panel` | storage | `noise_presets`, `transform_presets` |
| `update_dialog` | storage | `app_update`, `app_update_helper`, `build_info` |
| `video_export` | display | `crt_theme`, `export_nv12`, `video_renderer` |
| `video_export` | engine | `video_export` |
| `video_export` | storage | `audio_writer` |
| `video_tracer` | engine | `trace_ai` (lazy), `trace_bake` (lazy), `trace_brush` (lazy), `trace_budget` (lazy), `trace_geometry` (lazy), `trace_mask` (lazy), `trace_session` (lazy), `video_decode` (lazy), `video_trace` (lazy) |
| `video_tracer` | storage | `app_paths` (lazy) |
<!-- architecture-graph:end edges:editor -->

## audio

Playback, output devices, Live MIDI, system-audio capture and score sources. No Qt.

<!-- architecture-graph:begin package:audio -->
```mermaid
flowchart LR
    n_audio_module_phosphor_audio_audio_preview["audio_preview"]
    n_audio_module_phosphor_audio_build_macos_capture["build_macos_capture"]
    n_audio_module_phosphor_audio_live_midi["live_midi"]
    n_audio_module_phosphor_audio_macos_system_audio["macos_system_audio"]
    n_audio_module_phosphor_audio_midi_synth["midi_synth"]
    n_audio_module_phosphor_audio_output_devices["output_devices"]
    n_audio_module_phosphor_audio_playback_diagnostics["playback_diagnostics"]
    n_audio_module_phosphor_audio_playback_history["playback_history"]
    n_audio_module_phosphor_audio_score_source["score_source"]
    n_audio_module_phosphor_audio_simulated_output["simulated_output"]
    n_audio_module_phosphor_audio_system_audio["system_audio"]
    n_audio_module_phosphor_audio_timer_resolution["timer_resolution"]
    n_audio_module_phosphor_audio_audio_preview --> n_audio_module_phosphor_audio_live_midi
    n_audio_module_phosphor_audio_audio_preview --> n_audio_module_phosphor_audio_output_devices
    n_audio_module_phosphor_audio_audio_preview --> n_audio_module_phosphor_audio_playback_history
    n_audio_module_phosphor_audio_audio_preview --> n_audio_module_phosphor_audio_timer_resolution
    n_audio_module_phosphor_audio_live_midi --> n_audio_module_phosphor_audio_midi_synth
    n_audio_module_phosphor_audio_macos_system_audio -.-> n_audio_module_phosphor_audio_build_macos_capture
    n_audio_module_phosphor_audio_score_source -.-> n_audio_module_phosphor_audio_live_midi
    n_audio_module_phosphor_audio_system_audio -.-> n_audio_module_phosphor_audio_macos_system_audio
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

12 modules, 8 internal imports (3 lazy), grouped by prefix: no.
<!-- architecture-graph:end package:audio -->

Imports from other packages:

<!-- architecture-graph:begin edges:audio -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `audio_preview` | engine | `audio_clips`, `composition`, `metronome`, `noise_loops`, `signal_engine`, `switch_sweep`, `tempo_map`, `track_chain` |
| `audio_preview` | storage | `signal_preferences` |
| `build_macos_capture` | storage | `app_paths` |
| `midi_synth` | engine | `signal_engine` (lazy) |
| `score_source` | storage | `app_paths` |
<!-- architecture-graph:end edges:audio -->

## display

The Qt Quick scope and phosphor layer, the Qt-free phosphor model, themes, the time sweep and the
offscreen video renderer.

<!-- architecture-graph:begin package:display -->
```mermaid
flowchart LR
    n_display_module_phosphor_display_branding["branding"]
    n_display_module_phosphor_display_crt_theme["crt_theme"]
    n_display_module_phosphor_display_export_nv12["export_nv12"]
    n_display_module_phosphor_display_frame_step["frame_step"]
    n_display_module_phosphor_display_glow_trail["glow_trail"]
    n_display_module_phosphor_display_phosphor["phosphor"]
    n_display_module_phosphor_display_qt_geometry["qt_geometry"]
    n_display_module_phosphor_display_qt_phosphor["qt_phosphor"]
    n_display_module_phosphor_display_qt_scope["qt_scope"]
    n_display_module_phosphor_display_theme["theme"]
    n_display_module_phosphor_display_time_sweep["time_sweep"]
    n_display_module_phosphor_display_trace_interpolation["trace_interpolation"]
    n_display_module_phosphor_display_video_renderer["video_renderer"]
    class n_display_module_phosphor_display_export_nv12 qt
    class n_display_module_phosphor_display_qt_phosphor qt
    class n_display_module_phosphor_display_qt_scope qt
    class n_display_module_phosphor_display_video_renderer qt
    n_display_module_phosphor_display_branding --> n_display_module_phosphor_display_crt_theme
    n_display_module_phosphor_display_frame_step --> n_display_module_phosphor_display_crt_theme
    n_display_module_phosphor_display_frame_step --> n_display_module_phosphor_display_glow_trail
    n_display_module_phosphor_display_frame_step --> n_display_module_phosphor_display_phosphor
    n_display_module_phosphor_display_frame_step --> n_display_module_phosphor_display_qt_geometry
    n_display_module_phosphor_display_frame_step --> n_display_module_phosphor_display_trace_interpolation
    n_display_module_phosphor_display_phosphor --> n_display_module_phosphor_display_qt_geometry
    n_display_module_phosphor_display_qt_phosphor --> n_display_module_phosphor_display_phosphor
    n_display_module_phosphor_display_qt_phosphor --> n_display_module_phosphor_display_qt_geometry
    n_display_module_phosphor_display_qt_scope --> n_display_module_phosphor_display_crt_theme
    n_display_module_phosphor_display_qt_scope --> n_display_module_phosphor_display_glow_trail
    n_display_module_phosphor_display_qt_scope --> n_display_module_phosphor_display_phosphor
    n_display_module_phosphor_display_qt_scope --> n_display_module_phosphor_display_qt_geometry
    n_display_module_phosphor_display_theme --> n_display_module_phosphor_display_crt_theme
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_crt_theme
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_export_nv12
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_frame_step
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_qt_phosphor
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_qt_scope
    n_display_module_phosphor_display_video_renderer --> n_display_module_phosphor_display_trace_interpolation
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

13 modules, 20 internal imports (0 lazy), grouped by prefix: no.
<!-- architecture-graph:end package:display -->

Imports from other packages:

<!-- architecture-graph:begin edges:display -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `branding` | storage | `app_paths` |
| `export_nv12` | storage | `app_paths` |
| `qt_phosphor` | storage | `app_paths` |
| `video_renderer` | engine | `video_export` |
<!-- architecture-graph:end edges:display -->

## storage

Scene and project files, preferences, autosave, paths and presets. No Qt.

<!-- architecture-graph:begin package:storage -->
```mermaid
flowchart LR
    n_storage_module_phosphor_storage_app_files["app_files"]
    n_storage_module_phosphor_storage_app_paths["app_paths"]
    n_storage_module_phosphor_storage_app_update["app_update"]
    n_storage_module_phosphor_storage_app_update_helper["app_update_helper"]
    n_storage_module_phosphor_storage_audio_writer["audio_writer"]
    n_storage_module_phosphor_storage_autosave["autosave"]
    n_storage_module_phosphor_storage_browser_places["browser_places"]
    n_storage_module_phosphor_storage_build_info["build_info"]
    n_storage_module_phosphor_storage_crash_log["crash_log"]
    n_storage_module_phosphor_storage_examples["examples"]
    n_storage_module_phosphor_storage_function_presets["function_presets"]
    n_storage_module_phosphor_storage_noise_presets["noise_presets"]
    n_storage_module_phosphor_storage_project_files["project_files"]
    n_storage_module_phosphor_storage_recent_files["recent_files"]
    n_storage_module_phosphor_storage_recurrence_presets["recurrence_presets"]
    n_storage_module_phosphor_storage_shortcut_bindings["shortcut_bindings"]
    n_storage_module_phosphor_storage_signal_preferences["signal_preferences"]
    n_storage_module_phosphor_storage_transform_presets["transform_presets"]
    n_storage_module_phosphor_storage_app_files --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_app_files -.-> n_storage_module_phosphor_storage_audio_writer
    n_storage_module_phosphor_storage_app_update --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_app_update --> n_storage_module_phosphor_storage_build_info
    n_storage_module_phosphor_storage_autosave --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_autosave --> n_storage_module_phosphor_storage_project_files
    n_storage_module_phosphor_storage_browser_places --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_browser_places --> n_storage_module_phosphor_storage_recent_files
    n_storage_module_phosphor_storage_crash_log --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_crash_log -.-> n_storage_module_phosphor_storage_build_info
    n_storage_module_phosphor_storage_examples --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_function_presets --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_function_presets --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_noise_presets --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_noise_presets --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_noise_presets --> n_storage_module_phosphor_storage_function_presets
    n_storage_module_phosphor_storage_project_files --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_project_files --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_recent_files --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_recurrence_presets --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_recurrence_presets --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_recurrence_presets --> n_storage_module_phosphor_storage_function_presets
    n_storage_module_phosphor_storage_shortcut_bindings -.-> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_shortcut_bindings --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_signal_preferences --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_transform_presets --> n_storage_module_phosphor_storage_app_files
    n_storage_module_phosphor_storage_transform_presets --> n_storage_module_phosphor_storage_app_paths
    n_storage_module_phosphor_storage_transform_presets --> n_storage_module_phosphor_storage_function_presets
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

18 modules, 28 internal imports (3 lazy), grouped by prefix: no.
<!-- architecture-graph:end package:storage -->

Imports from other packages:

<!-- architecture-graph:begin edges:storage -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `app_files` | audio | `score_source` |
| `app_files` | display | `crt_theme`, `glow_trail`, `phosphor`, `theme` (lazy), `trace_interpolation` |
| `app_files` | editor | `layout_metrics`, `scroll_mapping`, `wheel_mapping` |
| `app_files` | engine | `automation`, `beam_lanes`, `custom_shape`, `frequency_drive` (lazy), `function_plot`, `matrix_rain`, `model_animation` (lazy), `model_object`, `motion_path`, `note_tools` (lazy), `object_replace`, `recurrence`, `scene_path`, `signal_engine`, `solids`, `trace_geometry`, `transforms`, `video_trace` |
| `function_presets` | engine | `function_plot` |
| `noise_presets` | engine | `transforms` |
| `project_files` | engine | `audio_clips`, `automation`, `beam_lanes`, `composition`, `track_effects`, `video_trace` |
| `recurrence_presets` | engine | `recurrence` |
| `shortcut_bindings` | editor | `shortcuts` |
| `signal_preferences` | engine | `corner_dwell`, `route_plan`, `switch_sweep` |
| `transform_presets` | engine | `transform_presets` |
<!-- architecture-graph:end edges:storage -->

## raytrace

The optional wgpu path tracer for the 3D Lab Bench.

<!-- architecture-graph:begin package:raytrace -->
```mermaid
flowchart LR
    n_raytrace_module_phosphor_raytrace["__init__"]
    n_raytrace_module_phosphor_raytrace_bvh["bvh"]
    n_raytrace_module_phosphor_raytrace_engine["engine"]
    n_raytrace_module_phosphor_raytrace_qt_host["qt_host"]
    n_raytrace_module_phosphor_raytrace_scene_builder["scene_builder"]
    class n_raytrace_module_phosphor_raytrace_engine qt
    class n_raytrace_module_phosphor_raytrace_qt_host qt
    class n_raytrace_module_phosphor_raytrace_scene_builder qt
    n_raytrace_module_phosphor_raytrace_engine --> n_raytrace_module_phosphor_raytrace_scene_builder
    n_raytrace_module_phosphor_raytrace_qt_host --> n_raytrace_module_phosphor_raytrace_engine
    n_raytrace_module_phosphor_raytrace_scene_builder --> n_raytrace_module_phosphor_raytrace_bvh
    classDef qt fill:#e8f5e9,stroke:#388e3c
```

5 modules, 3 internal imports (0 lazy), grouped by prefix: no.
<!-- architecture-graph:end package:raytrace -->

Imports from other packages:

<!-- architecture-graph:begin edges:raytrace -->
| From module | To package | Imported modules |
| --- | --- | --- |
| `scene_builder` | editor | `desk3d`, `desk3d_assets`, `desk3d_props` |
<!-- architecture-graph:end edges:raytrace -->
