# 4. Objects and scenes

Each Objects row has **M** (mute) and **S** (solo). Muting removes the object from the
beam path; the other objects take its share of the cycle. Dimmed objects remain
selectable and have a faint outline in the editor. Mute is saved and undoable ([4.13](#413-undo-and-redo)).
Select several rows with Ctrl/Command or Shift to switch them together using the keys.

With the Objects list focused, **M** toggles mute, **S** toggles solo and **Alt+M**
(Option+M on Mac) unmutes all. Alt/Option-click M also unmutes all; Ctrl/Command-click S
solos that object exclusively. Solo lasts until cleared or the edited scene/clip changes.
Solo affects Sandbox, Live MIDI, the edited Composer clip and its exports, and is never
saved. Audio and video export warn while solo is active. Switching while playing is
click-free: the change crossfades over **Switch sweep** in Signal output (0 = immediate).

To switch an object on and off over time, right-click its row › **Automate On/Off**
(Composer only; the Sandbox shows it greyed out as *Automate On/Off (in Composer)*). An
On/Off lane appears in the timeline's transform roll, and the row shows **◆**. Where the
lane is off, the object leaves the beam path exactly as if it were muted, and the editor
shows its faint outline while the playhead is there. **M** still
wins: a muted object stays silent wherever its lane is on. Right-click › **Remove On/Off
automation** deletes the lane. See [On/Off lanes](08-composer.md#onoff-lanes).

A scene combines objects, a source that supplies the drawing cycle, and mix settings that turn the drawing into stereo audio. Add objects in **Scene**, select one to edit its path, and use **Transform** to pose and place it. The same objects can form a Sandbox scene or the scene inside a Composer clip.

## 4.1 What a scene contains

Scene files use `.scene.json`. This build writes version **30** and opens versions **11–30**. Version 30 adds the shape builder's Pen curves; older builds can't open a scene that uses them. Version 11 rotation and spin settings become transform steps when opened, and White noise steps from versions before 20 open as Noise / White. Older parametric variables called `p` are renamed when necessary because `p` now means beats. Earlier scene versions are rejected.

A scene stores its objects, source settings, travel and mix settings, listening mode and MIDI device choice. Display appearance and machine signal preferences are separate; see [Mix, output and export](09-mix-output-and-export.md) and [Display and monitor](10-display-and-monitor.md).

New scenes are empty. You can also **Remove** the last object. The panel then says: “The scene is empty. Add an object to draw it; the source is still heard through MIX › Original blend.” An empty drawing produces a resting centre signal rather than a substitute shape.

## 4.2 Add and select objects

Open **Scene**, choose **Objects**, then click **Add object**. Built-in objects appear immediately. **Custom shape…** opens the builder; import commands open a file chooser.

![Scene object list and selected-object controls](images/panel-scene-objects.png)
*The Objects tab selects the object whose text, equation or path controls you edit.*

| Control | Action |
| --- | --- |
| Object list | Click an entry to select it. Each object retains its own settings. |
| **Duplicate** | Make another instance of the selected object. |
| **Remove** | Remove the selected instance, including the last object. |
| **Edit shape…** | Open a selected custom drawing in the builder. |
| Double-click a custom drawing | Open that drawing in the builder. Double-clicking another object type does not open it there. |
| Right-click a row › **Replace** | Change the object's type and keep its place, transforms and automation ([4.14](#414-replace-an-objects-type)). |

The **Object** list in **Transform** selects the same target. You can also select an object by dragging its centre handle on the scope.

## 4.3 Built-in solids, polygons and curves

The menu groups are **2D shapes** (Polygons; Stars & graphics), **3D solids** (Platonic; Polyhedra & spheres; Surfaces & 4D) and **Curves & knots** (2D & harmonic; 3D paths & knots). Quick Add and the Library browser use the same groups. Most of these objects have no settings of their own: use their **Path**, transform stack, **Position X, Y** and **Size** controls. The stars, the gear, the radar reticle and the clock face have a few settings of their own ([below](#configurable-and-animated-shapes)).

| Menu object | What you draw |
| --- | --- |
| **Cube** | A wireframe box with six square faces. |
| **Tetrahedron** | A four-face triangular wireframe. |
| **Octahedron** | Eight triangular faces, like two square pyramids joined at their bases. |
| **Dodecahedron** | A wireframe with twelve pentagonal faces. |
| **Icosahedron** | A wireframe with twenty triangular faces. |
| **Triangle (2D)** | A flat three-sided outline. |
| **Square (2D)** | A flat four-sided outline. |
| **Pentagon (2D)** | A flat five-sided outline. |
| **Tilting circle** | One circular ring. Rotate it to see a projected ellipse or an edge-on line. |
| **Octant sphere** | Three perpendicular rings meeting at their axis poles, rather than a shaded sphere. |
| **Hexagon (2D)** | A flat six-sided outline. |
| **Star (5-point)**, **Star (8-point)** | A star outline; set its points and inner radius. |
| **Gear (12-tooth)** | A gear outline; set its teeth and tooth depth. |
| **Radar reticle** | Range rings, cross-hairs and a sweeping arm. |
| **Clock face** | A dial with moving hour and minute hands. |
| **Hexagonal prism**, **Square pyramid**, **Geodesic sphere** | Further wireframe solids. |
| **Torus**, **Möbius strip** | Wireframe surfaces. |
| **Hypercube (Tesseract)** | A 4D cube projected into 3D: two nested cubes joined at their corners. |
| **Spiral**, **Lissajous (3:2)**, **Harmonograph** | Flat curves. |
| **Helix**, **Vortex cone**, **Trefoil knot**, **Cinquefoil knot** | Curves with depth; rotate them to see it. |

New 3D solids and imported models rest untilted, with XY facing the screen and Z pointing toward you. A new Cube looks like a square until rotated. Older scenes retain their pose through an explicit **Rotate X** step (about 22.92°) at the top of the transform stack; delete it to square the object. A shape does not animate merely because its name includes “Tilting”: add **Spin** in **Transform** for continuous rotation. Rotating a flat polygon around X or Y also reveals its edge-on projection.

### Configurable and animated shapes

These objects show their settings in the object panel:

| Object | Setting | Range (default) |
|---|---|---|
| Star (5-point), Star (8-point) | **Points**; **Inner radius** | 3–32; 0.15–0.90 (0.42) |
| Gear (12-tooth) | **Teeth**; **Tooth depth** | 4–48 (12); 0.08–0.45 (0.24) |
| Radar reticle | **Sweep speed**, in revolutions per second; positive turns clockwise | −4–4 (0.35) |
| Clock face | **Speed**, a time multiplier (60 means a minute per second); **Start hour**, **Start minute** | −3600–3600 (60); 0–12 (10); 0–60 (10) |

The radar arm and the clock hands follow scene time, so they move only while the scene plays and always show the same position at the same moment of a song.

**Matrix rain** is its own object type: columns of glyphs that fall and change. Choose two scripts (for example Japanese and English) or type your own sample text for each, the number of **columns** and **rows** (up to 10 each), and two speeds: **Swap speed**, how often the glyphs change, and **Fall speed**. Both speeds accept expressions and Composer automation. Larger grids draw more glyphs in each cycle, so each glyph is dimmer.

![A cube drawn on the scope](images/scope-cube.png)
*The scope traces edges, including repeated edges needed to complete a continuous route.*

## 4.4 Text

Choose **Add object** › **Text**, enter **Text to trace**, and press Enter to apply. A newly added Text object reads `HELLO`. The field accepts up to **64 characters**. Lowercase traces as capitals.

Supported characters are A–Z, digits, spaces and this punctuation:

```text
. , : ; ! ? - _ + = / \ ( ) [ ] { } < > " ' # * % & @ $ ^ ` | ~
```

Accented letters, emoji, tabs and newlines are not part of the stroke alphabet. Spaces separate letters without adding a glyph. Letters use the app's own line alphabet, rather than a font selector.

![Text object controls](images/panel-scene-text.png)
*Text remains editable as a string in the Scene panel.*

![The word PHOSPHOR traced on the monitor](images/scope-text.png)
*`PHOSPHOR` at Size 1.6: the dim diagonal lines are the visible travel between letters.*

Travel between separate strokes and letters is visible on a stereo scope. More text means more detail within each cycle, so a high note can make long strings coarse. Use **Size**, placement, transforms and the path window as for other objects. For editable letter geometry and bold or extruded letters, use the builder's [Text tool](05-shape-builder.md#55-place-text-as-strokes).

## 4.5 Equations and custom drawings

**Parametric equation** creates an object from X, Y and Z expressions. Z starts at `0`, keeping the curve flat; enter a depth expression to make a spatial curve. All three fields accept `s`, `t`, `p`, variables and the same maths functions. Press Enter to apply; an invalid edit displays its axis and keeps the last valid curve. Its panel supplies presets and variables; [Parametric equations](06-parametric-equations.md) explains those controls. The equations are evaluated for the audio samples, and the object still shares the scene cycle with other objects. It also has the common path and transform controls. **Rotate**, **Spin** and perspective act on depth before the final stereo X–Y projection. Try **Helix**, **Trefoil knot** or **Toroidal spiral**, then rotate around X or Y to see the depth. Existing presets stay flat.

**Custom shape…** opens the [shape builder](05-shape-builder.md). Draw lines and curves, place text as strokes, or assign followers to motion guides. Apply the completed drawing to add it to the scene. **Edit shape…** returns to its editable construction geometry.

## 4.6 Import a 3D model

Choose **Add object** › **3D model…**, or **File** › **Import 3D model…**. Supported formats are Wavefront OBJ (`.obj`), STL (`.stl`, ASCII or binary), and glTF 2.0 (`.gltf` with external `.bin` buffers or embedded data, and `.glb`). External buffers must sit next to the model file or in a sub-folder.

OBJ imports vertices, polygon faces and explicit polylines; other OBJ statements are ignored. glTF imports the default scene, applies node transforms and merges all meshes into one model. Point primitives are skipped and line primitives are kept as edges. Materials and textures are ignored: this is wireframe geometry without filled surfaces. Draco or meshopt compressed files must be re-exported without compression.

For an animated glTF or GLB, every action with at least two keys is baked into the model, so you can switch between them later without importing again. A file with more than **10** such actions first opens **Choose animations**: tick up to 10 (the 10 longest start ticked; **OK** is unavailable while more are ticked, and ticking none imports a static model). In the import dialog, **Animation** chooses the clip that starts playing, showing name, duration and key count; the longest is selected initially, and **None (static)** starts with the model at rest. **Frame rate** bakes every clip at 30, 15 or 10 fps. Node motion and skeletal skins are baked; morph targets are not supported yet. **In place**, on by default, removes horizontal root travel from every clip. Up axis applies to every frame. The preview summary reports the number of clips and their total embedded size, and warns above 64 MiB. A clip exceeding 16 MB of decoded quantized positions or 18,001 frames is refused: choose fewer animations, a lower frame rate or a stronger simplification.

An animated object's **Transform** tab includes **Animation** controls. For an imported model, the dropdown at the top lists its clips and **None (static)**: choosing another clip switches it in one **Undo** step without importing again. **None (static)** shows the model at rest and keeps its clips. **Speed** multiplies its original rate; **Loop (beats)** sets one pass to that many project beats (0 uses Speed). **Mode** chooses Loop, Ping-pong or Hold. Hold keeps the final pose after one pass. **Trim in** and **Trim out**, in seconds, restrict the played span. Switching clips keeps Speed, Loop and Mode and fits the trims to the new clip's length. These edits support Undo. In Composer, each clip scene keeps its own choice. Composer clips can extend beyond the animation: it keeps looping, bouncing or holding for the clip's full length, using the clip's local time when enabled.

Edges and simplification are chosen once: on the first frame for a file with one animation, and on the rest pose when there are several. Later frames move those same vertices; creases that form only later are not added. Centre and scale are fixed over every clip together, so the model does not pulse in size or rescale when you switch clips.

Reading a large file shows a progress window. The import dialog then shows the source triangle count. **Simplify to N triangles** chooses a target of at least **4** triangles and fewer than the source. For models of up to **10,000** triangles it is off by default. Larger models open with it ticked at **10,000**, so nothing dense reaches the viewport by accident; unticking it asks before importing the full model. The live preview shows the resulting triangle count and feature-edge count, with a progress bar while it computes. **Import** is available once the preview for the current settings is ready. You can cancel at any time.

Simplification removes vertices on flat areas first and keeps the original positions of the vertices that remain. It never turns a closed surface inside out. While it can, it preserves open boundaries, explicit lines and the surface topology. If that stops above the target, it next merges vertices along open edges (outlines lose detail) and then closes holes and handles (for example the openings of a lattice) to reach the target. Holes close a few at a time and the surface always stays clean (no pinched points or torn faces); if no clean way to close more exists, simplification stops at the lowest count it reached. The preview and the summary say when either happened, with the lowest count reachable without it. After import, a summary shows the source and resulting triangle counts and the kept edge count. Import adds one object in one **Undo** step.

**Up axis** chooses Y or Z and updates the preview. It defaults to **Y** for OBJ, glTF and GLB, and **Z** for STL. Choose the file's vertical axis: Z-up rotates `(x, y, z)` to `(x, z, −y)` before welding, simplification and normalization, preserving handedness. Stored models are Y-up and have no automatic resting tilt.

The model is centred and normalized to unit radius. Feature-edge reduction keeps boundary and explicit line edges, plus creases of at least **30°**, removing flat-face triangulation. If there are too few sharp edges, it keeps the mesh edges instead and reports that the model draws as a full wireframe.

| Import limit | Value |
| --- | --- |
| Model file size | 512 MB (a glTF and its buffers together) |
| Polygon faces (and glTF line segments) | 2,000,000 |
| Kept model edges | 32,768 |
| Stored model vertices | 65,536 |

If necessary, only the sharpest 32,768 edges are kept and the app reports the reduction. These are safety limits, not a guarantee of a clean trace at every pitch. Dense imports trace dimly and coarsely because each cycle has finite samples. Try a lower source pitch or show part of the model with **Trace**.

![Imported model traced as a wireframe](images/scope-model.png)
*Imported models use the common path, placement and transform controls.*

## 4.7 Import an SVG drawing

Choose **Add object** › **SVG drawing…**, or **File** › **Import SVG…**. Import creates a normal custom drawing, so you can use **Edit shape…** afterwards.

Supported outlines are SVG `path`, `line`, `polyline`, `polygon`, `rect`, `circle` and `ellipse`. Paths support straight lines, cubic and quadratic Bézier curves, smooth curve commands, elliptical arcs and closed subpaths. Element and group transforms support `matrix`, `translate`, `scale`, `rotate`, `skewX` and `skewY`. Curves become editable line geometry in the imported drawing.

Fills and colours are ignored. Text, images, `use` references and `foreignObject` content are not imported; convert text to outlines first. Definitions, clipping paths, masks, symbols, markers, patterns, gradients and filters do not supply drawn geometry. This imports outlines rather than reproducing a rendered SVG page.

SVG files are limited to **16 MB** and **500,000 source points**. The result must fit the drawing limits in [the builder](05-shape-builder.md#59-files-and-limits). The app reports significant simplification, dropped parts or unsupported elements after import.

## 4.8 Place and pose an object

Select an object, then open **Transform**. Placement applies after the transform stack.

| Control | Range and initial value | Use |
| --- | --- | --- |
| **Position X, Y** | Each −1,000,000 to +1,000,000; initially 0, 0 | Move the final drawing horizontally and vertically. |
| **Size** | 0.05 to 1,000,000; initially 1 | Scale the posed object. |
| **Reset** | Position 0, 0; Size 1 | Restore placement without clearing transform steps. |

The spin boxes show three decimal places. On the scope, drag an object's centre to select and move it; drag the selected corner handle to resize it.

The pose order is **transform stack → final rotation/spin used by motion following → Size/Position**. Stack steps run in order. This matters when a translation should rotate with an object or should happen after its rotation; see [Transforms](07-transforms.md).

The older separate X/Y/Z view-rotation sliders described in earlier documentation are not present in this UI. Use the stack's **Rotate** and **Spin** steps to orient and animate the selected object. X tips it vertically, Y turns it horizontally, and Z rolls it in the drawing plane. These alter the generated trajectory, including audio and exports.

## 4.9 Choose a path window

In **Objects**, **Path** chooses where the selected object begins and how much of its route is drawn.

| Field | Range | Default | Meaning |
| --- | --- | --- | --- |
| **Start** | 0–1 | 0 | Position along the route; 0 is its first point. |
| **Trace** | −1–1 | 1 | Fraction traced from Start. Negative values trace backwards; 0 hides the object. |

For a nonzero partial trace, the route is weighted so the object keeps its share of the cycle rather than simply donating the omitted portion to other objects. **Trace** exactly `0` removes the object from the active route, so its time goes to the remaining scene. The visible piece also needs a return/travel connection; partial tracing does not add CRT blanking.

Right-click either field and choose **Time varying…** to enter an expression. `t` is seconds; `p` is beats (`t × tempo / 60`). Expressions run once per pose frame. Press Enter to apply; choose **Static** to return to the slider. Start expressions wrap around the route; Trace is limited to −1…1. See [Parametric equations](06-parametric-equations.md) for the shared maths functions, and [Composer](08-composer.md) for gain automation.

To reveal a cube over four seconds, set **Start** to `0` and use **Trace** expression `min(1, t/4)`.
<!-- example: {"id": "cube-draw-on", "kind": "path", "object": "Cube", "start": "0", "trace": "min(1, t/4)"} -->

To move a quarter-route window around a cube once every four seconds, use **Start** `t/4` and **Trace** `0.25`.
<!-- example: {"id": "cube-moving-quarter", "kind": "path", "object": "Cube", "start": "t/4", "trace": "0.25"} -->

To trace a quarter of the route backwards from its midpoint, use **Start** `0.5` and **Trace** `-0.25`.
<!-- example: {"id": "cube-backward-quarter", "kind": "path", "object": "Cube", "start": "0.5", "trace": "-0.25"} -->

### Hide lines behind surfaces

Under **Path**, **Hidden lines** chooses whether an object's own surfaces hide the lines behind them, as a solid
object would. **Show** (the default) draws every line. **Hide** skips the parts of lines that lie behind the
object's surfaces after its whole pose: its transforms, Rotation and Spin, Size, placement and the **Scene
transform** tab. The beam still has to cross a hidden part, because stereo X/Y can't switch it off, so it
**jumps**: a hidden part takes no time in the cycle, whatever **Mix › Travel between shapes** says, and the visible
lines get its share. On a scope a hidden part all but disappears; at most a faint line is left, as with instant
travel. The jumps add buzz to the sound, so Hide changes what an object sounds like, by design.

- **Which objects:** the row shows for the solids with faces (Cube, Tetrahedron, Octahedron, Dodecahedron,
  Icosahedron, Hexagonal prism, Square pyramid, Geodesic sphere, Torus and Möbius strip) and for imported 3D
  models. A model keeps its surfaces when it is imported in this version; a model saved by an older version has
  none, and the row says **Import the model again to hide its lines**. Models made of lines only, and video traces,
  have no surfaces.
- **One object at a time:** an object hides only its own lines. Objects don't hide each other. The copies that a
  transform such as **Gridify** makes are still one object: where they overlap on screen, the nearer copy hides
  the lines behind it.
- **Approximate cases:** **Fourier**, a deform after **Subdivide** (Twist, Bend, Wave, Spherize, Attractor) and
  **Wobble** noise move the lines off the surfaces. Hiding still runs against the surfaces' own (posed) points, and
  the row says it is approximate. With **Wobble** noise (in the object's stack or the Scene transform tab), what is
  hidden is decided on the pose without the wobble, so lines lying on a face stay drawn while they wobble; when
  **Fourier** follows a **Wobble** step, the lines are hidden as posed, wobble included. A step whose number reads **s** (the
  place along the route) also makes it approximate: the surfaces take s = 0 there.
- **Path window first:** **Start** and **Trace** choose the same part of the object with Hide on or off; Hide then
  removes the hidden parts of that piece. An object whose every line is hidden at a pose is left out of the cycle,
  like a muted one.
- **Change** (under Hidden lines, available while Hide is on) chooses how a line appears or disappears as the
  object turns. **Instant** (the default, and what a scene saved before this version uses) switches it at the next
  pose update. **Fade** spreads the change over 4 pose updates (about 67 ms at 60 Hz): a part that is going behind a
  surface gets a smaller share of the cycle at each update (three quarters, a half, a quarter of its time, then
  none), and a part that comes into view gets a larger one. The beam crosses a fading part faster, which is how a
  scope dims it; in the sound the part keeps its length and becomes a shorter, sharper blip before it goes. Fade
  works the same for a whole line, part of a line, and a line that breaks into several pieces, and the same in
  playback, export and after a seek. Turning Hide on keeps Change as it was. Hide and Change have no automation lane.
  - **On the screen** Fade shows only with the display's **Beam-speed brightness** above 0 (1 by default; see
    [Display and monitor](10-display-and-monitor.md)). At 0 every part is drawn equally bright, so a fading part
    looks fully drawn until it goes.
  - **Fade dims against the rest of the picture.** A fading part's time goes to the other lines, so in the rare
    case that everything drawn fades at the same moment, nothing looks dimmer and the change happens at the last
    step.
  - **Instant after all:** an object drawn with a partial **Path** window (Start or Trace short of the whole path),
    one whose Trace a switch sweep is shortening, and one whose route changes its lines from pose to pose (a step
    that changes the route, such as a time-varying Fourier or Subdivide) change instantly even with Fade, because the
    earlier poses' hidden parts can't be matched to the lines of this one.
  - **Cost:** Fade looks at the hiding of the last 4 pose updates. While the scene plays they are already worked
    out, so Fade adds little; Play, a seek, a clip's start and a loop's wrap work out up to three earlier pose
    updates once, ahead of the sound like the rest. When the background thread hasn't got there in time, that pose
    update fades with the poses at hand and the Performance HUD counts it under **Hidden-line misses**.
- **Cost:** hiding is worked out once per pose update for an object that moves, and reused while it stays still.
  While a scene with Hide plays, a background thread works it out about 130 ms ahead of the sound, so the audio
  doesn't wait for it; Play prepares the first 130 ms before the sound starts. When the thread hasn't got there in
  time (just after an edit, or on a slow computer), that pose update reuses the object's newest hiding, moved to the
  new pose, and the [Performance HUD](02-interface.md#performance-hud) counts it under **Hidden-line misses**. When
  the lines themselves change (a moving **Start** or **Trace**, or a step that changes the route from pose to pose),
  the hiding is worked out on the spot instead, which costs audio time on a dense model. Exports, the stopped picture
  and **Inspect one cycle** are always exact. Scenes without Hide don't start the thread.

To hide the back edges of a tilted cube, choose **Hide** with a Rotate step of X 25 and Y 40.
<!-- example: {"id": "cube-hidden-lines", "kind": "transform", "object": "Cube", "hidden_lines": true, "steps": [{"transform": "Rotate", "fields": {"x": 25, "y": 40}}]} -->

To let a turning cube's back edges fade as they go behind it, choose **Hide**, then **Change** › **Fade**, with a
Rotate step of X 25 and a Spin of Y 0.25.
<!-- example: {"id": "cube-hidden-fade", "kind": "transform", "object": "Cube", "hidden_lines": true, "hidden_change": "Fade", "steps": [{"transform": "Rotate", "fields": {"x": 25}}, {"transform": "Spin", "fields": {"y": 0.25}}]} -->

## 4.10 Recurrence equation

Choose **Add object › Recurrence equation**. Unlike a parametric curve, this object
builds a sequence: each new x/y/z is calculated from earlier points. The three
equations run together, so `x`, `y` and `z` always mean the previous point, even in
the y and z equations. `x[n-2]` reads x two steps back. Only literal history offsets
from 1 through **Order** are accepted.

**Order** is 1–8. The **Initial values** table supplies exactly that many x/y/z rows,
starting at step 0; those rows are the first points drawn. **Steps** is the total
point count, including initial rows, from 16 to 4096. `n` is the current step and
`N` is Steps. `t` (seconds) and `p` (beats) stay constant throughout one sequence.
There is no `s` in recurrence equations or their variable expressions.

**Draw › Path** joins consecutive points with straight lines. **Points** holds each
point for an equal fraction of the cycle, producing dots; moves between dots can
remain faintly visible on a stereo scope. Pitch comes from the source. Path Start,
Trace, placement and the Transform stack work as for a Parametric equation.

Load **Hénon map**, **Clifford attractor**, **Peter de Jong attractor**, **Lorenz
attractor**, **Second-order oscillator** or **Sunflower** from the preset list.
The oscillator uses Order 2 and `2*cos(w)*x-x[n-2]` (and y likewise) to draw an
ellipse. Lorenz uses Euler steps in three dimensions; rotate it in Transform to
reveal depth. **Save…** keeps the current equations, Order, Steps, Draw, initial values
and variables as your own preset (listed with ★ after the built-ins), and **Delete…**
removes one. They are stored in `recurrence-presets.json`, apart from parametric presets.

**Add variable** supplies the same range and slider controls as Parametric equations.
Right-click for a time expression of `t`/`p`, or **Automate** in Composer. Variables
are evaluated once per pose. Every pose rebuilds the sequence from its initial rows;
there is no audio-rate memory between notes, seeks or playback runs. Static sequences
are reused. Maths functions, comparisons, `and/or/not` and `a if condition else b`
follow the [equation language](06-parametric-equations.md).

If a calculation fails, becomes non-finite or exceeds ±1,000,000, the remaining
points repeat the last finite point. **Sequence stopped at step n** is a warning;
the equations stay editable. Reduce coefficients or change the initial values to
resume a complete sequence.

## 4.11 Share one cycle between objects

Objects are parts of one repeating drawing route, not separate audio channels. By default, routes follow scene-list order and then return to the first object. The cycle is shared according to route lengths, including travel; it is not divided into equal time per object. Size, pose, route planning and path windows can change timing. New scenes use **Faster travel** at **64×**.

**Mix** › **Travel between shapes** offers **No changes**, **Faster travel**, **Nearest-shape ordering** and **Retrace existing edges**. Nearest-shape ordering can reorder visits and move entry points when that reduces travel. Retracing can use existing edges to reach a closer exit. Faster travel shortens the time spent on connecting links, including links between disconnected strokes inside an object. Parts hidden by **Hidden lines** take no time in any mode. See [Mix, output and export](09-mix-output-and-export.md) for the speed controls.

Stereo provides X and Y, with no third blanking channel. Links can remain visible even when fast travel makes them faint; an instant jump does not command CRT intensity.

**Signal output** › **Route minimizing** is a separate machine preference: **Off**, **Shortest jumps**, or **Shortest total path** (the default). It changes routes inside shapes, retaining the original if a proposed route is not shorter. This can change the sound as well as travel lines.

**Shape redraw (experimental)** is another machine signal setting, off by default. Its count is the total number of draws, **1–32**, before travelling to the next shape. It takes effect with multiple drawable shapes; connected builder components count separately, while motion guides do not count. One drawable shape, a count of 1, or redraw off preserves the single-pass behavior. Complex scenes can exceed the redraw expansion limit and fall back to one pass. Source phase and the motion clock continue unchanged.

## 4.12 Inspect one cycle and pin a reference

The cycle inspector shows exactly what the beam draws in one cycle of the note, after
route planning, transforms, path windows, redraw and travel. Use it to find an unwanted
stroke, change one setting and see what changed. It only displays: the audio never changes,
and nothing it shows is saved.

Open it with **View › Inspect one cycle**, or right-click an object in the Objects list ›
**Inspect one cycle**. The **INSPECT CYCLE** side panel opens and the pose freezes: the
inspector keeps showing the scene at that moment while the animation runs on. **Freeze now**
takes the pose showing now (in Composer, the playhead's pose in the edited clip's time).
To stop, choose **✕ Close inspector** at the top of the panel or press Esc while the panel has
the focus: the inspector turns off and the panel that was showing before it opened comes back
(Objects, when the side panel was hidden). Unticking the View menu item does the same; turning
**Inspect** off inside the panel stops inspecting and keeps the panel open.

Over the scope:

- **Solid lines** are drawing strokes and **dashed lines** are travel (between objects, and
  between strokes or letters inside one), so it reads in every palette. A jump made instant by
  **Faster travel** stays visible as a dashed line, though no samples land on it.
- Small **arrows** give the direction, a **square** marks the start of the cycle and a **ring**
  marks the beam at the selected sample. With **Show sample points**, a dot marks every output
  sample of the cycle. With corner dwell on (Signal output), small **diamonds** mark the held
  corners.
- The object under the cursor is drawn brighter, and the segment under it brighter still.

In the panel:

| Control | What it does |
|---|---|
| **Pitch (Hz)** | The note the cycle is drawn at, 5–20,000 Hz. It starts at the source's note at the frozen pose (110 Hz when there is none, such as Live MIDI or a rest); **Source** returns to it. Higher notes have fewer samples per cycle. |
| **Sample** | Follow the beam sample by sample with the slider (arrow keys step one sample) or the number box. The readout gives the time and phase, the object or travel the beam is on, and the visit. |
| **Next visit** | When the beam runs along the same edge more than once in the cycle (a retraced edge, or Shape redraw), jumps to its next pass. |
| **Share of the cycle** | Each drawn object's share of the cycle and its samples in this cycle, then **Travel** and **Corner dwell**. Objects that are muted, switched off by their On/Off lane or have Trace 0 at this pose are listed as not drawn. Click a row to jump to that object's first sample. |

The shares are the cycle's phase budget: travel and dwell come out of the same cycle as the
drawing, so faster travel gives the objects more of it. The sample counts are this cycle's,
from phase 0 at the output sample rate.

**Pin a reference.** **Pin this cycle** keeps the current cycle as a faint outline. Change any
setting (a transform, travel, Map, a path window): the inspector redraws the cycle at the same
frozen pose, and the reference stays where it was pinned, at any window size. When pitch, rate
and sample count match, the panel gives the largest and RMS distance between the two cycles,
sample by sample. **Show reference** hides the outline and **Clear** removes it. The reference
lasts until you clear it or close phosphor. Turning **Inspect** on again with a reference
pinned freezes at the reference's pose.

The inspector shows the generated scene only (not system audio, video or **Original audio**),
and the overlay is hidden in Trace only and the popped-out monitor. Switch sweeps are not
shown: each cycle uses the frozen pose's own path.

## 4.13 Undo and redo

**Edit › Undo** (⌘Z on macOS, Ctrl+Z on Windows) reverses the last Sandbox edit, and
**Edit › Redo** (⇧⌘Z on macOS, Ctrl+Y or Ctrl+Shift+Z on Windows) reapplies it. The menu
names the step, for example **Undo Move object**, **Undo Add transform** or **Redo Change tempo**.

Every part of the scene that a scene file saves is covered, except the MIDI input:

- Adding, duplicating and deleting objects, and **Replace** (one step, **Undo Replace object**,
  however many objects were selected).
- Object settings: shape type, position and size, the path window, text, equations and
  their variables, recurrences, imported models, applied drawings, animation and mute.
- The Transform stack: adding, removing and reordering steps, their values, bypass, Map
  formulas, Noise options and bypassing the whole stack.
- The source, tempo, scale, MIDI file, mix and listening mode.

Solo, the playback position, selecting an object, the MIDI input device and the Signal
output and Appearance preferences are not recorded: they are not part of the scene. Undo
selects the object that was selected before the edit. Solo stays while the scene keeps the
same objects and clears when Undo or Redo adds or removes one.

A drag (a slider, or an object on the scope) is one step, and repeated steps on the same
control within 400 ms (wheel turns, arrow keys) are grouped. A focused text field undoes its
own typing first; once it has nothing left to undo, the keys reach the scene. In the shape
builder the keys undo drawing edits, and each **Apply to scene** (or Live audition update) is
one Sandbox step.

The history holds up to 200 steps, fewer when its steps keep many different imported models
alive (about 128 MB of models and drawings). Making an edit after Undo clears the redo
steps. Saving marks the current step: returning to it with Undo clears the unsaved mark in
the title. Opening a scene or restoring a recovered one starts a fresh history. Composer has
its own history ([8.15](08-composer.md#815-undo-and-redo)), and switching workspaces keeps both.

## 4.14 Replace an object's type

Right-click an object in the Objects list › **Replace**, then pick a type. The submenu has
the same categories and items as **Add object**; the object's current type is ticked. For a
3D model, a custom shape or a video trace the ticked item still works, so you can pick a
different file or drawing of the same type (below); for every other type it is greyed out,
because replacing it with itself would change nothing. With several rows selected (right-click one of them), every selected object is
replaced, and **Edit › Undo** reverses all of them in one step (**Undo Replace object**).
Replace works in the Sandbox and in Composer clip scenes. Motion paths cannot be replaced,
because other objects follow them.

The object keeps:

- its place in the list and its identity (motion bindings to it still work);
- position, size, rotation and spin, the path window (**Start** and **Trace**), mute and
  **Bypass all**;
- the whole transform stack;
- its automation: Position and Size lanes, Path lanes, transform lanes and On/Off lanes.

The settings that only belong to the old type are **parked**: kept with the object, out of
the way. Replacing it with that type again brings them back, so a text keeps its words, an
equation object its equations and variables, a custom shape its drawing and a model its
geometry. Parked settings are saved in the scene file (and in Composer projects), so this
still works after reopening. A type the object has never been starts with the same defaults
as **Add object**.

- **3D model…** opens the file picker. Cancelling it, or the import dialog, leaves the object
  unchanged.
- **Custom shape…** opens the builder on an empty drawing; **Apply to scene** replaces the
  object, and leaving the builder without applying leaves it unchanged. A motion path cannot
  replace an object.
- **SVG drawing…** imports the picked file as the object's drawing.
- **Video trace…** opens the video picker and the Video Tracer ([4.15](#415-trace-a-video)); the
  object changes when you **Bake** there. Replacing a 3D model with a video trace, or a trace with a model, resets the Animation
  controls, so a model's trim never applies to the video.
- If the object already has a parked model, drawing or video trace of another type, **3D
  model…**, **Custom shape…** and **Video trace…** bring it back at once, without the picker,
  the builder or the Video Tracer.

**The same type, a new file.** For an object that already is a 3D model, a custom shape or a
video trace, its own type in the submenu picks a new one, and the object keeps everything
listed above, including its automation and On/Off lanes, in one Undo step:

- **3D model…** always opens the file picker and the import dialog.
- **SVG drawing…** imports the picked file as the new drawing.
- **Custom shape…** opens the builder on the current drawing; **Apply to scene** replaces it.
- **Video trace…** opens the Video Tracer on the current recipe (in and out points, settings
  and brush keyframes); **Bake** replaces the trace.
- A new model or trace keeps the **Animation** controls' **Speed**, **Loop (beats)** and **Mode**. **Trim in** and
  **Trim out** are limited to the new animation's length (a trim that no longer fits is cleared), and a model
  without animation resets the controls.

**Equations and their variables.** When you replace one equation type with the other
(**Parametric equation** and **Recurrence equation**), a variable with the same name keeps
its value (limited to the new variable's range) and its automation. The automation of the
other variables is parked. In Composer, a parked lane stays in the transform roll, dimmed and
labelled, for example *Variable a (parked: Parametric)*, in the object's **Parked variables**
block. You can still edit or remove it; it has no effect until the object is that type again.
Loading a preset in the equation panel is not a Replace: it gives the preset's own values and
removes the variables' automation, as before. A parked lane whose variable no parked equation
declares is dropped, with a notice, when the scene or project is opened.

## 4.15 Trace a video

A **video trace** turns a clip of a video into an animated outline: every frame becomes a line
drawing with the same number of points, so it plays like an animated 3D model. The outline only
supplies the path. Notes drive it as they drive any object: pitch, chords, velocity and glide.
Its animation runs on the scene clock with the **Animation** controls of [4.6](#46-import-a-3d-model)
(Speed, Loop (beats), Mode, Trim in and out).

Tracing needs [ffmpeg](09-mix-output-and-export.md), the same install video export uses, and
OpenCV, which comes with phosphor. Choose **Add object** › **Video trace…** (or **Quick Add**,
"video") and pick a video: the **Video Tracer** window opens. It is a window of its own, so the
editor keeps working (and playing) while you trace; everything heavy runs in the background.

### The Video Tracer window

- **Left:** the video frame with the mask tinted over it (what will be traced) and the brush.
- **Right:** a scope preview of this frame's strokes, as the bake traces them. It shows them before
  smoothing over time and before the point budget; the line under it shows the budget.
- **Under them:** the scrubber over the whole video, with **In** and **Out** handles, the number
  fields beside it, and **Set In** / **Set Out** at the current frame. A trace is at most
  **1 minute**; trace a longer video as several objects. The shaded part is decoded and ready.
- **The strip** under the scrubber has one cell per frame of the trace: keyframes are diamonds,
  tracked frames are plain, frames where tracking lost confidence are red, frames not tracked yet
  are grey. Click a cell to go to that frame.

### Paint the subject

| Tool | Use |
| --- | --- |
| **Brush** (B) | Paint over the subject to add it. Hold **Alt** (**Option** on a Mac), or pick **Subtract**, to remove. **[** and **]** change the **Size**. |
| **Snap to edges** | The brush takes only the pixels like the colour under its centre (within the **Tolerance**) and stops at edges, like a quick-selection brush. |
| **Wand** (W) | Click to select the connected area of a similar colour (Lab colour, within the **Tolerance**). **Edge stop** keeps it from leaking across an edge. Alt-click removes. |
| **Refine** | GrabCut: tightens a rough mask onto the subject's real edge. Paint roughly first, then refine. |
| **Clear frame**, **Undo**, **Redo** | Undo and Redo (Ctrl+Z, Ctrl+Shift+Z; ⌘ on a Mac) step through your mask edits in this window only. |

The frame you paint becomes a **keyframe**. Optical flow carries its mask forward and backward
through the other frames, and between two keyframes the frames blend both. When a frame looks
wrong, correct it: it becomes a keyframe too, and only the frames between it and its neighbouring
keyframes are tracked again. A hard cut in the video stops tracking; paint a keyframe after the
cut. Left and Right step one frame.

### Smart select and Smart track (optional AI pack)

With the optional AI pack installed (`python -m pip install -r requirements/requirements-ai.txt` in a
source checkout; it adds ONNX Runtime, about 15–25 MB), the window gains two tools. Without it the
window is exactly as above.

| Tool | Use |
| --- | --- |
| **Smart** (S) | Click the subject and the model selects it. Alt-click (Option-click) a part to leave it out; each further click on the same frame refines the same selection. The selection replaces the frame's mask, and the Brush and Wand then edit it as usual. |
| **Tracker: Smart track (AI)** | Carries the keyframes through the other frames with the model's video tracking instead of optical flow. It follows the subject through fast motion, turns and short occlusions far better. Edits do not re-track by themselves: press **Track** (Bake also tracks). |
| **Precision: Half or Full** | Smart track's number precision. **Half** (fp16) is the faster choice on a graphics card; **Full** (fp32) is the model exactly as Meta trained it, a larger download, and the faster choice on the processor. On the test clips both traced the same masks to within 0.001; check by eye whether one looks steadier on your video. The trace remembers its precision. |

The first time you use a Smart tool, the window asks to download what it needs, and only that: Smart
select's files (about 63 MB) for the Smart tool, and the Half (about 80 MB) or Full (about 159 MB)
files for Smart track. They are Meta's SAM 2.1 model, exported to ONNX by phosphor from Meta's own
checkpoint, under the Apache License 2.0, which the question shows in full under **Show Details…**.
Nothing is downloaded unless you choose **Download**. The files go to the app's data folder
(`ai-models`); each is checked against a SHA-256 hash built into phosphor as it arrives, and nothing is
installed unless all of them match. On Windows the models run on the graphics card when it supports
Direct3D 12 (about 30 ms a frame at Half on a recent card), else on the processor (about a third of a
second a frame at Full). A trace made with Smart track remembers it; opened where the pack is missing,
it is tracked with optical flow instead.

**Mask: Brightness** instead of **Brush** traces everything at least as bright as the
**Brightness threshold** (or, with **Invert**, at most as bright), as earlier versions did.

### Settings

| Setting | Use |
| --- | --- |
| **Rate** | 15, 24 or 30 frames per second, or the video's own rate (at most 30). |
| **Detail** | Points per frame over all strokes (64–4,000). The status line shows the most this length allows: 16 MB of frames, about 1,550 points for a full minute at 30 fps. |
| **Auto** (beside Detail) | Detail follows the playback rate and the highest note that drives the trace: two points per sample of one cycle of that note, from 128 to 1,500 and never more than the length allows. At 48 kHz that is about 1,470 points for C2 and 183 for C5. In Composer the note is the highest over the trace's clip (else the whole song, else C5); in Sandbox it is the scale's top note, the Frequency, the MIDI file's highest note, or C5 for live MIDI. For a Frequency drive (in either workspace) it is the set Frequency, or for a Time varying one the highest value it reaches across the clip (the first 10 seconds in Sandbox), sampled at 64 times. The budget line says why, for example "48 kHz, highest note C4 (262 Hz): 367 points". New traces start with Auto on; an existing trace opens with Auto on only if its Detail already matches, so opening a trace never changes it. |
| **Mode** | **Outline** traces the edge of the mask; **Inner edges** traces edges inside it; **Both** does both. |
| **Strokes** | How many separate strokes a frame may have (1–32). Each stroke gets at least 8 points. |
| **Minimum length** | Strokes shorter than this share of the picture are dropped (specks and noise). |
| **Smoothing** | Smooths the line over time, against jitter: **Off**, **Light**, **Medium**, **Strong** or **Custom**. The presets blur over 1/30, 2/30 and 4/30 of a second, so they look the same at any Rate; **Custom** enables the **Smoothing %** field. Smoothing never blends across a cut, a stroke appearing or vanishing, or a sudden jump. A trace opens with the preset its value matches, else Custom. |
| **Fill holes**, **Mirror**, **Crop** | Ignore holes inside the subject (off for brush masks, so holes you cut stay); flip left and right; trace only part of the picture. |
| **Working size** | The picture size the trace is made at (240–720 pixels on the long side). Larger finds finer detail and takes longer. |

Changing In, Out, Rate or Working size keeps your keyframes: they are kept by their time in the
video. Keyframes outside the new range are kept while the window is open, but only those inside it
are saved (the status line says how many it leaves out).

**Also add the video's sound at the playhead** (Composer only, off when you update an object) adds
the clip's sound as an audio clip at the playhead when you bake.

**Bake** finishes any tracking, decodes the clip and bakes it, then adds the Video trace object
(one Undo step). The window stays open on the new object: **Update object** bakes it again with
your changes. Close the window when you are done; it asks first if you have brush work that is not
baked. The video is never copied into the scene. Each frame is matched to the one before, so the
line keeps its start point and direction and does not crawl. Where the outline changes quickly, its
points move across it rather than crawling along it, and a stroke that appears mid-trace starts at
its point nearest the beam's previous stroke. A frame with nothing traced holds the
previous one, and a stroke that disappears shrinks onto the point where the beam leaves the stroke
before it, so it costs no visible travel.

### The trace object

The bake is saved beside the scene or project when you save it, in a `<name> traces` folder (keep
it with the file when you move or share it), and in the app's own data folder. With a trace
selected, **Objects** shows its source and two buttons:

- **Edit trace…** (or double-click the trace in the list) opens it in the Video Tracer with its
  settings and keyframes.
- **Locate video…** points the trace at the video after it moved. A different file is accepted
  after a question; **Edit trace…** then traces from it.

If the video is missing, the trace still plays from its bake. If the bake is missing (the
`traces` folder was not copied), the trace draws its first frame, says so, and **Edit trace…**
bakes it again in the Video Tracer once the video is found. If you delete the traced object while
the window is open, **Update object** offers to add the trace as a new object.

### Rebake several traces

Right-click in the **Objects** list › **Rebake video traces…** bakes traces again from their saved
settings: the selected Video trace objects, or every trace in the scene if the row you clicked is not
a selected trace. A window lists them (name, range, rate, points, smoothing, status). **Smoothing**
(*Keep each* or a preset) and **Detail** (*Keep each*, *Auto* or a number) apply to all of them.
**Rebake** bakes them one at a time in the background while you keep editing and playing; the
finished traces land together as one Undo step, *Rebake video traces*. **Cancel** keeps the ones
already finished.

A brush trace is tracked again first, with the tracker it was made with; a trace made with Smart
track uses Smart track at its saved precision. A trace is skipped, with the reason in its row, when
its video is not found or has changed, when OpenCV is missing (brush traces), when it is open in the
Video Tracer, or, for Smart track, when the AI pack is missing or its models are not downloaded. The
batch never downloads: open that trace in the Video Tracer to get them. Opening another scene or
project, switching workspace or quitting while a batch runs asks first; if you go ahead, it stops and
adds the finished traces before the save question. In Composer the batch works on the current clip's
scene. Older traces play exactly as before; rebaking one can look different, and usually steadier,
where its frames matched poorly.

Scene version 29 added the tracker a brush trace uses (optical flow, or Smart track at Half or
Full), and version 28 the brush keyframes; builds older than 0.93.17 cannot open scenes with brush
traces. Scenes from 0.93.15 (version 27) open unchanged.

## 4.16 Script

A **Script** object draws a path you write as small Python-style functions. Choose **Add object ›
Script**: the object starts as a Lissajous figure, and its editor appears in **Scene › Objects**.

```python
petals = var(5, 1, 12)          # a variable: default, minimum, maximum

def r(s):                       # a helper you can call from x, y and z
    return 0.85 * cos(petals * tau * s)

def x(s, t, p):
    return r(s) * cos(tau * s)

def y(s, t, p):
    return r(s) * sin(tau * s)
```

<!-- example: {"id": "script-rose", "kind": "script", "source": "petals = var(5, 1, 12)\n\ndef r(s):\n    return 0.85 * cos(petals * tau * s)\n\ndef x(s, t, p):\n    return r(s) * cos(tau * s)\n\ndef y(s, t, p):\n    return r(s) * sin(tau * s)\n"} -->

- **`x`, `y` and `z`** each take `(s, t, p)` and return the coordinates of the path. `x` and `y` are
  required; without `z` the path is flat. `s` is an array of the positions along the path, from 0 to 1,
  one value per point; `t` is seconds and `p` beats at this pose, as in
  [Parametric equations](06-parametric-equations.md). A function returns one value per point, or one
  number for all of them.
- **Detail** sets how many points the path has (2–4,096, default 256). The points are joined in order,
  as a polyline; the script runs once per pose frame (60 times a second at the default pose rate),
  not for every sample.
- **Maths:** the same functions and constants as the expression language (`sin`, `cos`, `sqrt`,
  `clip`, `min(a, b)`, `max(a, b)`, `abs`, `tri`, `pi`, `tau` and the rest of
  [6.2](06-parametric-equations.md#62-expression-language)), plus `array(list)`, `linspace(start, stop, n)`,
  `zeros(n)`, `where(condition, a, b)`, `cumsum(a)`, `diff(a)`, `sum(a)`, `mean(a)`, `interp(x, xp, fp)`
  and `len(a)`. Call them by their bare names (`sin`, never `np.sin` or `math.sin`).
- **Statements:** assignments (`a = …`, `a += …`), `if`/`elif`/`else`, `for k in range(…)`, `return`,
  and your own helper functions. Lists, tuples and dicts with string keys can hold numbers and arrays
  (not other lists), and you can index and slice them (`a[0]`, `a[1:5]`, `d['k']`).
- **Variables:** `name = var(default, minimum, maximum)` at the top of the script, with plain numbers.
  Each one gets a row under the editor with the slider, right-click **Time varying…** (an expression of
  `t` and `p`, once per pose) and, in Composer, **Automate**, exactly like an equation variable. The
  script owns the name and the range: edit them in the text. Removing a `var` line removes its row and
  its automation lane (**Edit › Undo** brings it back); renaming one is a removal and an addition. A
  Script has at most 8 variables, and they cannot share a name with the object's own
  [Variables](07-transforms.md#78-variables).

### The editor

The editor has line numbers and a fixed height with its own scroll bar. **Tab** inserts four spaces.
The text is checked as you type, and a refused line is marked with its message below the editor; the
check never changes the scene. **Ctrl+Enter** (⌘Return on macOS) or clicking outside the editor
applies the text: one **Edit › Undo** step (*Edit script*) per apply. While you type, other edits such as
moving a variable's slider keep your unapplied text. **Templates…** loads a Lissajous figure, a rose or a
spiral built in a loop, replacing the text and Detail in one Undo step.

<!-- example: {"id": "script-lissajous", "kind": "script", "source": "def x(s, t, p):\n    return 0.8 * sin(3 * tau * s)\n\ndef y(s, t, p):\n    return 0.8 * sin(2 * tau * s)\n"} -->

<!-- example: {"id": "script-loop-sum", "kind": "script", "source": "def x(s, t, p):\n    a = zeros(len(s))\n    for k in range(1, 6):\n        a = a + sin(k * tau * s) / k\n    return 0.5 * a\n\ndef y(s, t, p):\n    return 0.8 * cos(tau * s)\n", "detail": 512} -->

### What a script cannot do

A script is Python syntax, not Python: it can only do arithmetic on numbers and arrays. Before it ever
runs, phosphor checks every line against a strict list of what is allowed and refuses the rest with
the line and the reason: imports, attributes (`a.b`), `while`, `lambda`, classes, `try`, `with`,
`global`, comprehensions, strings outside dict keys, keyword arguments, `*` unpacking, default
arguments, nested functions, recursion, and every name starting with `_`. `frame` and `state` are
reserved for state between frames, which comes in a later version. This is what makes it safe to open
a scene from someone else: a script in a scene file runs without asking, and a file whose script is
refused does not open.

Work is **counted, not timed**, so a script gives the same path on every machine and in an export. In
one pose frame a script may run at most 800 operations (each loop pass and each function call costs
the statements it runs, and each calculation costs one) and 200,000 units of array work: each number an
array calculation produces costs one unit, eight for the trigonometric, hyperbolic, `exp` and `log`
functions, `%`, `//`, `square`, `saw` and `tri`, and sixteen for `**`. One array holds at most 65,536 numbers, and a list, tuple or dict literal
at most 256 items. The text is at most 16,000 characters and 400 lines.

### Errors

A script that fails while running (an index out of range, a missing dict key, a result of the wrong
length, a limit reached) is not drawn while the error lasts: its share of the cycle goes to the other
objects, as for a muted object, in playback and in exports alike. The editor shows the line and the
message, and [Inspect one cycle](#412-inspect-one-cycle-and-pin-a-reference) lists the object as not
drawn because of a script error. Numbers that are not finite (`1/0`, `log(-1)`) are drawn at 0, with a
note under the editor; coordinates are limited to ±10. If a script takes more than 4 ms per frame on
average, the editor says so; it still plays, but leaves less time for the rest of the scene.

Script objects work with **Replace** (the text is parked like an equation's), the path window, the
transform stack, the scene stack, mute and solo. They have no surfaces, so **Hide lines behind surfaces**
is unavailable for them. Scene version 38 added Script objects; older builds cannot open scenes that
contain one, even one parked by Replace.
