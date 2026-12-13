"""Appearance controls in the existing full-screen Quick scene, with Qt-free edits."""
import math

from phosphor.display.crt_theme import PALETTES
from phosphor.display.glow_trail import VISUAL_RANGES
from phosphor.display.phosphor import (BEAM_PROFILES, GRAPHICS_QUALITIES, GRID_STYLES,
    PHOSPHOR_CUSTOM, PHOSPHOR_NAMES, PHOSPHOR_OFF, PROFILE_RANGES, phosphor_profile, validated_profile)
from phosphor.display.trace_interpolation import INTERPOLATION_FACTORS

BAR_KEYS = ('trace_thickness', 'beam_profile', 'beam_intensity', 'glow_intensity',
            'glow_decay', 'phosphor', 'show_grid', 'grid_style', 'graphics_quality')
PROFILE_KEYS = ('flash_color', 'afterglow_color', 'flash_time', 'afterglow_time')
MORE_KEYS = ('glow_size', 'beam_brightness', 'phosphor_grain', 'phosphor_shimmer',
             'glass_vignette', 'crt_scanlines', 'trace_interpolation')


def _profile(preferences):
    return dict(phosphor_profile(preferences['phosphor'],
        PALETTES[preferences['palette']]['trace'], preferences['phosphor_custom'])
        or preferences['phosphor_custom'])


def edited_preferences(preferences, key, value, beam_state=None):
    """Copy an Appearance edit, clamping numbers and materializing preset profiles."""
    if key in driven_controls(preferences, beam_state):
        raise ValueError(f'{key} is automated.')
    if key not in BAR_KEYS + PROFILE_KEYS + MORE_KEYS:
        raise ValueError(f'Unknown full-screen preference: {key}')
    ranges = PROFILE_RANGES if key in PROFILE_KEYS else VISUAL_RANGES
    if key in ranges:
        value = float(value)
        if not math.isfinite(value): raise ValueError(f'{key} must be finite.')
        low, high = ranges[key]
        value = max(low, min(high, value))
    result = dict(preferences)
    if key in PROFILE_KEYS:
        profile = _profile(preferences); profile[key] = value
        result.update(phosphor=PHOSPHOR_CUSTOM, phosphor_custom=validated_profile(profile))
    else:
        result[key] = value
    return result


def driven_controls(preferences, beam_state=None):
    """Display values and captions, including the line trace's glow units."""
    from phosphor.display.frame_step import line_trace_values
    driven = {key: (value, 'Set by scene' if source == 'scene' else 'Automated')
              for key, (value, source) in (beam_state or {}).items()
              if key in ('beam_intensity', 'flash_color', 'afterglow_color', 'afterglow_time')}
    if preferences['phosphor'] == PHOSPHOR_OFF:
        values = line_trace_values(preferences, {k: v[0] for k, v in driven.items()})
        for key, source in (('glow_intensity', 'beam_intensity'), ('glow_decay', 'afterglow_time')):
            if key in values: driven[key] = (values[key], driven[source][1])
    return driven


def bar_state(preferences, beam_state=None):
    """Return current Appearance values, resolved profile, ranges and QML choices."""
    profile = _profile(preferences)
    driven = driven_controls(preferences, beam_state)
    return {key: preferences[key] for key in BAR_KEYS + MORE_KEYS} | profile | {key: value[0] for key, value in driven.items()} | dict(
        automated={key: value[1] for key, value in driven.items()},
        profile=profile,
        # Lists, not tuples: a Python tuple does not reach QML as a JavaScript array.
        ranges={key: list(limits) for key, limits in (VISUAL_RANGES | PROFILE_RANGES).items()},
        choices=dict(beam_profile=list(BEAM_PROFILES), phosphor=list(PHOSPHOR_NAMES),
                     grid_style=list(GRID_STYLES), graphics_quality=list(GRAPHICS_QUALITIES),
                     trace_interpolation=list(INTERPOLATION_FACTORS)))


BAR_QML = r'''
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: root
    required property var bar
    objectName: "fullscreen_bar"
    visible: false
    z: 900
    // The three groups and their spacing (904 px); narrower screens wrap them into rows.
    width: parent ? Math.max(0, Math.min(parent.width - 32, 904)) : 0
    height: groups.height + 20
    anchors.bottom: parent.bottom
    anchors.horizontalCenter: parent.horizontalCenter
    anchors.bottomMargin: 24
    radius: 12
    color: "#b8181c22"
    property int drags: 0
    property int popups: 0
    property var choicePopups: []
    function closeInnermost() {
        if (choicePopups.length) {
            choicePopups[choicePopups.length - 1].close()
            return true
        }
        if (colour.visible) { colour.close(); return true }
        if (more.visible) { more.close(); return true }
        return false
    }
    onDragsChanged: bar.pressed = drags > 0 || popups > 0
    onPopupsChanged: bar.pressed = drags > 0 || popups > 0
    onVisibleChanged: if (!visible) { more.close(); colour.close(); bar.hovered = false }
    HoverHandler { id: hover; onHoveredChanged: root.bar.hovered = hovered || shield.containsMouse }
    MouseArea {
        id: shield
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onContainsMouseChanged: root.bar.hovered = containsMouse || hover.hovered
        onWheel: function(wheel) { wheel.accepted = true }
    }

    component Caption: Label {
        color: "#eeeeee"
        elide: Text.ElideRight
        width: Math.max(100, implicitWidth)
        font.pixelSize: 12
    }
    component Setting: RowLayout {
        id: row
        required property string pref
        required property string caption
        width: parent.width
        height: Math.max(30, settingCaption.implicitHeight)
        spacing: 6
        property var choices: root.bar.state.choices[pref]
        property var limits: root.bar.state.ranges[pref]
        property string automation: root.bar.state.automated[pref] || ""
        Caption {
            id: settingCaption
            text: row.caption + (row.automation ? " · " + row.automation : "")
            wrapMode: Text.WordWrap
            elide: Text.ElideNone
            Layout.preferredWidth: 124
            Layout.minimumWidth: Math.min(80, row.width / 2)
            Layout.maximumWidth: Math.max(80, row.width / 2)
        }
        Loader {
            enabled: !row.automation
            Layout.fillWidth: true
            Layout.preferredHeight: 30
            sourceComponent: row.choices ? choiceControl :
                (row.pref === "show_grid" || row.pref === "crt_scanlines") ? checkControl :
                row.pref.indexOf("_color") >= 0 ? colourControl : sliderControl
        }
        Component {
            id: sliderControl
            Slider {
                objectName: row.pref
                property bool logarithmic: row.pref === "beam_intensity"
                from: logarithmic ? Math.log(row.limits[0]) : row.limits[0]
                to: logarithmic ? Math.log(row.limits[1]) : row.limits[1]
                value: logarithmic ? Math.log(root.bar.state[row.pref]) : root.bar.state[row.pref]
                onMoved: root.bar.edit(row.pref, logarithmic ? Math.exp(value) : value)
                onPressedChanged: root.drags += pressed ? 1 : -1
            }
        }
        Component {
            id: choiceControl
            ComboBox {
                id: combo
                objectName: row.pref
                model: row.choices
                currentIndex: model.indexOf(root.bar.state[row.pref])
                onActivated: root.bar.edit(row.pref, currentText)
                popup.onOpened: { root.choicePopups.push(combo.popup); root.popups++ }
                popup.onClosed: {
                    root.choicePopups = root.choicePopups.filter(function(p) { return p !== combo.popup })
                    root.popups--
                }
                Connections {
                    target: root
                    function onVisibleChanged() { if (!root.visible) combo.popup.close() }
                }
            }
        }
        Component {
            id: checkControl
            CheckBox {
                objectName: row.pref
                checked: root.bar.state[row.pref]
                onToggled: root.bar.edit(row.pref, checked)
            }
        }
        Component {
            id: colourControl
            Button {
                objectName: row.pref
                background: Rectangle { radius: 4; color: root.bar.state[row.pref]; border.color: "#dddddd" }
                onClicked: {
                    colour.pref = row.pref
                    colour.tint = root.bar.state[row.pref]
                    colour.open()
                }
            }
        }
    }
    Flow {
        id: groups
        x: 12; y: 10
        width: parent.width - 24
        spacing: 12
        Column {
            width: Math.min(286, groups.width); spacing: 2  // Beam
            Caption { text: "Beam" }
            Setting { pref: "trace_thickness"; caption: "Size" }
            Setting { pref: "beam_profile"; caption: "Profile" }
            Setting { pref: "beam_intensity"; caption: "Intensity" }
            Setting { pref: "glow_intensity"; caption: "Glow" }
            Setting { pref: "glow_decay"; caption: "Glow decay" }
        }
        Column {
            width: Math.min(320, groups.width); spacing: 2
            Caption { text: "Phosphor" }
            Setting { pref: "phosphor"; caption: "Preset" }
            Setting { pref: "flash_color"; caption: "Flash colour" }
            Setting { pref: "afterglow_color"; caption: "Afterglow colour" }
            Setting { pref: "flash_time"; caption: "Flash time" }
            Setting { pref: "afterglow_time"; caption: "Afterglow time" }
        }
        Column {
            width: Math.min(250, groups.width); spacing: 2
            Caption { text: "Display" }
            Setting { pref: "show_grid"; caption: "Grid" }
            Setting { pref: "grid_style"; caption: "Grid style" }
            Setting { pref: "graphics_quality"; caption: "Quality" }
            Row {
                spacing: 8
                Button { objectName: "bar_more"; text: "More…"; onClicked: more.open() }
                Button { objectName: "bar_defaults"; text: "Defaults"; onClicked: root.bar.defaults() }
            }
        }
    }
    Popup {
        id: more
        objectName: "bar_more_popup"
        parent: root
        x: Math.max(0, root.width - width); y: -height - 8
        width: Math.min(360, root.width)
        onOpened: root.popups++
        onClosed: root.popups--
        contentItem: Column {
            spacing: 4
            Setting { pref: "glow_size"; caption: "Glow size" }
            Setting { pref: "beam_brightness"; caption: "Beam brightness" }
            Setting { pref: "phosphor_grain"; caption: "Grain" }
            Setting { pref: "phosphor_shimmer"; caption: "Shimmer" }
            Setting { pref: "glass_vignette"; caption: "Vignette" }
            Setting { pref: "crt_scanlines"; caption: "Scanlines" }
            Setting { pref: "trace_interpolation"; caption: "Interpolation" }
        }
    }
    Popup {
        id: colour
        objectName: "bar_colour_popup"
        parent: root
        x: Math.max(0, (root.width - width) / 2); y: -height - 8
        width: Math.min(320, root.width)
        property string pref: "flash_color"
        property color tint: "#ffffff"
        function change() {
            tint = Qt.hsva(hue.value, saturation.value, brightness.value, 1)
            root.bar.edit(pref, tint.toString())
        }
        onOpened: root.popups++
        onClosed: root.popups--
        contentItem: ColumnLayout {
            Caption { text: colour.tint.toString() }
            RowLayout {
                Caption { text: "H" }
                Slider { id: hue; Layout.fillWidth: true; value: Math.max(0, colour.tint.hsvHue); onMoved: colour.change() }
            }
            RowLayout {
                Caption { text: "S" }
                Slider { id: saturation; Layout.fillWidth: true; value: colour.tint.hsvSaturation; onMoved: colour.change() }
            }
            RowLayout {
                Caption { text: "V" }
                Slider { id: brightness; Layout.fillWidth: true; value: colour.tint.hsvValue; onMoved: colour.change() }
            }
        }
    }
}
'''


def __getattr__(name):
    # Core validation deliberately blocks Qt; importing the pure helpers needs no Qt.
    if name != 'FullScreenBar': raise AttributeError(name)
    from PySide6.QtCore import QObject, Property, Signal, Slot, QUrl, QMetaObject, Q_RETURN_ARG
    from PySide6.QtQml import QQmlEngine, QQmlComponent

    class FullScreenBar(QObject):
        """Own one inline Quick overlay and bridge edits to the Appearance editor."""
        state_changed = Signal()
        holding_changed = Signal()
        edited = Signal(str, object)
        defaults_requested = Signal()

        def __init__(self, view):
            super().__init__(view)
            from phosphor.storage.app_files import DEFAULT_PREFERENCES
            self._state = bar_state(DEFAULT_PREFERENCES)
            self._hovered = self._pressed = False
            self.engine = QQmlEngine(self)
            self.component = QQmlComponent(self.engine)
            self.component.setData(BAR_QML.encode(), QUrl())
            self.item = self.component.createWithInitialProperties({'bar': self})
            if self.item is None:
                raise RuntimeError('; '.join(e.toString() for e in self.component.errors()))
            self.item.setParentItem(view.contentItem())
            self.item.setParent(self)

        @Property('QVariantMap', notify=state_changed)
        def state(self): return self._state

        @Property(bool, notify=holding_changed)
        def hovered(self): return self._hovered

        @hovered.setter
        def hovered(self, value):
            self._hovered = bool(value); self.holding_changed.emit()

        @Property(bool, notify=holding_changed)
        def pressed(self): return self._pressed

        @pressed.setter
        def pressed(self, value):
            self._pressed = bool(value); self.holding_changed.emit()

        @Slot(str, 'QVariant')
        def edit(self, key, value): self.edited.emit(key, value)

        @Slot()
        def defaults(self): self.defaults_requested.emit()

        def set_state(self, state):
            """Refresh bindings after a preference edit in either editor."""
            self._state = dict(state); self.state_changed.emit()

        def set_shown(self, shown):
            """Follow the cursor hider's active, visible state."""
            if self.item is not None: self.item.setVisible(shown)

        def close_popup(self):
            """Close the innermost open menu before Escape leaves the view mode."""
            if self.item is None or not self.item.isVisible(): return False
            return bool(QMetaObject.invokeMethod(self.item, 'closeInnermost', Q_RETURN_ARG('QVariant')))

        def holding(self):
            """Keep the cursor visible during hover, drags and open popups."""
            return self._hovered or self._pressed

        def close(self):
            """Detach the overlay before its Quick view is released; safe twice."""
            if self.item is None: return
            self.item.setVisible(False)
            self.item.setParentItem(None)
            self.item.deleteLater(); self.item = None
            self._hovered = self._pressed = False

    globals()[name] = FullScreenBar
    return FullScreenBar
